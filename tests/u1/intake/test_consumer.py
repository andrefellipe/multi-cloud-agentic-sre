"""Tests of the intake consumer and the recovery sweep (plan Steps 24 and 25).

The pipeline runs on the in-memory Cosmos DB container and Service Bus queues of
``tests/u1/fakes``; :meth:`FakeQueue.run` settles messages as the Functions host
does. Notifications are the synthetic common-schema fixtures (assumption A-01).
"""

import json
from collections import Counter
from datetime import datetime, timedelta
from typing import Any

import pytest
from azure.cosmos.exceptions import CosmosHttpResponseError

from agents.contracts.dead_letter import DeadLetterKind, DeadLetterReason
from agents.contracts.incident import EscalationReason, IncidentPatch, IncidentStatus
from agents.intake.consumer import ConsumerSettings, IntakeConsumer, MessageNotProcessedError
from agents.ledger.errors import StoreUnavailable
from agents.sweep.sweep import RecoverySweep
from tests.u1.fakes import notifications
from tests.u1.fakes.service_bus import MAX_DELIVERY_COUNT_EXCEEDED

ANNOTATION = "Synthetic annotation"


def fired(pipeline: Any, service: str = "payment", **changes: Any) -> dict[str, Any]:
    """A notification for an alert that started 25 seconds before the fake clock's present."""
    seconds_ago = changes.pop("seconds_ago", 25)
    return notifications.notification(
        service=service, fired_at=pipeline.clock() - timedelta(seconds=seconds_ago), **changes
    )


def test_req_030_fired_alert_opens_an_incident_and_hands_off_one_session_start(
    azure_pipeline: Any, fake_clock: Any, telemetry: Any
) -> None:
    """REQ-030, REQ-121.1, REQ-120.6, REQ-120.3, REQ-103.2: scenario S1, up to the hand-off.

    One message is one ledger write; the session start is put on the queue and
    the message completes without waiting for any session (PD-1). The logs carry
    the key's prefix and the incident ID, and nothing of the alert.
    """
    results = azure_pipeline.deliver(fired(azure_pipeline))

    assert results == [None]
    assert len(azure_pipeline.alerts.completed) == 1
    assert azure_pipeline.alerts.messages == []
    (incident,) = azure_pipeline.incidents()
    assert (incident.service, incident.status, incident.severity) == (
        "payment",
        IncidentStatus.OPEN,
        "critical",
    )
    assert incident.timestamps.record_created == azure_pipeline.clock()
    assert incident.timestamps.session_requested == azure_pipeline.clock()
    assert len(azure_pipeline.container.batches) == 1
    (request,) = azure_pipeline.requests()
    assert (request["incident_id"], request["service"], request["kind"], request["attempt"]) == (
        incident.incident_id,
        "payment",
        "incident",
        1,
    )
    assert telemetry.metrics("AlertsReceived", component="intake") == [1.0]
    assert telemetry.metrics("IncidentsCreated", component="intake") == [1.0]
    assert telemetry.metrics("AlertToRecordSeconds", component="intake") == [25.0]
    assert telemetry.metrics("LedgerWrites", component="ledger") == [1.0]
    applied = [line for line in telemetry.logs() if line["message"] == "alert applied"]
    assert [(line["outcome"], line["incident_id"]) for line in applied] == [
        ("created", incident.incident_id)
    ]
    assert len(applied[0]["key_prefix"]) == 12
    for alert_text in ("PaymentErrorRatioHigh", "payment", "aks-sre-lab", ANNOTATION, "otel-demo"):
        assert alert_text not in telemetry.raw


def test_req_032_duplicate_service_bus_message_records_one_alert(
    azure_pipeline: Any, fake_clock: Any, telemetry: Any
) -> None:
    """REQ-032, REQ-141.1: a redelivered or repeated notification changes nothing (BR2.2).

    The function applies the alert and dies before the host completes the
    message, so its lock expires and Service Bus delivers it again; the webhook
    also enqueues the same notification a second time.
    """
    body = json.dumps(fired(azure_pipeline))
    azure_pipeline.alerts.send(body)
    first = azure_pipeline.alerts.receive()
    azure_pipeline.consume(first)
    assert azure_pipeline.alerts.receive() is None, "locked: not delivered to anyone else"

    fake_clock.advance(seconds=31)
    azure_pipeline.alerts.send(body)
    results = azure_pipeline.alerts.run(azure_pipeline.consume)

    assert results == [None, None]
    assert first.delivery_count == 2
    (incident,) = azure_pipeline.incidents()
    assert (incident.alert_count, len(incident.alerts), incident.session_request_count) == (1, 1, 1)
    assert len(azure_pipeline.requests()) == 1
    assert len(azure_pipeline.container.documents("inbound_event")) == 1
    assert telemetry.metrics("AlertsDuplicate", component="intake") == [1.0, 1.0]
    assert telemetry.metrics("AlertsReceived", component="intake") == [1.0, 1.0]
    assert azure_pipeline.alerts.dead_letters == []


def test_req_140_unusable_messages_are_discarded_or_dead_lettered_whole_never_dropped(
    azure_pipeline: Any, fake_clock: Any, telemetry: Any
) -> None:
    """REQ-030.1, REQ-140.1, REQ-033: what happens to messages the intake cannot use (S7).

    A message from another queue is discarded and counted (BR1.1). Text that is
    not JSON, a notification outside the common schema (BR1.2) and an alert
    without its labels (BR1.3) are each abandoned three times and then moved
    by the queue, unchanged, to its dead-letter sub-queue; the reason is in the
    log and in the metric of the last delivery only.
    """
    rejected = azure_pipeline.consumer.handle(
        json.dumps(fired(azure_pipeline)), queue="session-starts"
    )
    other_schema = {**fired(azure_pipeline), "schemaId": "Microsoft.Insights/activityLogs"}
    bodies = [
        "not json {",
        json.dumps(other_schema),
        json.dumps(notifications.load("alert-malformed.json")),
    ]

    results = azure_pipeline.deliver(*bodies)

    assert rejected == {"rejected": 1}
    assert telemetry.metrics("NotificationsRejected", component="intake") == [1.0]
    assert len(results) == 9
    assert all(isinstance(result, MessageNotProcessedError) for result in results)
    kinds = Counter(
        result.kind for result in results if isinstance(result, MessageNotProcessedError)
    )
    assert kinds == {DeadLetterKind.ALERT_NOTIFICATION: 6, DeadLetterKind.ALERT: 3}
    assert [(m.body, reason) for m, reason in azure_pipeline.alerts.dead_letters] == [
        (body, MAX_DELIVERY_COUNT_EXCEEDED) for body in bodies
    ]
    assert azure_pipeline.alerts.messages == []
    assert azure_pipeline.incidents() == []
    assert azure_pipeline.requests() == []
    assert telemetry.metrics(
        "AlertsDeadLettered", component="intake", reason="invalid_payload"
    ) == [1.0, 1.0, 1.0]
    failures = [line for line in telemetry.logs() if line.get("reason") == "invalid_payload"]
    assert Counter(line["outcome"] for line in failures) == {"retry": 6, "dead_lettered": 3}
    assert "not json" not in telemetry.raw
    assert "activityLogs" not in telemetry.raw


def test_req_033_store_refusing_writes_dead_letters_the_alert_and_a_replay_applies_it(
    azure_pipeline: Any, fake_clock: Any, telemetry: Any
) -> None:
    """REQ-033, REQ-140.1, REQ-141: an alert the store never takes is kept, then replayed (S6).

    Each delivery makes the ledger's three attempts (BR6.1); after the third
    delivery the queue dead-letters the message with ``store_unavailable`` in
    the last log line. Once the store is back, the same message put on the queue
    again creates the incident, once (BR6.6).
    """
    azure_pipeline.container.failures.extend(
        CosmosHttpResponseError(status_code=503, message="unavailable") for _ in range(9)
    )
    body = fired(azure_pipeline)

    results = azure_pipeline.deliver(body)

    assert len(results) == 3
    assert all(isinstance(result, MessageNotProcessedError) for result in results)
    assert {
        result.reason for result in results if isinstance(result, MessageNotProcessedError)
    } == {DeadLetterReason.STORE_UNAVAILABLE}
    assert isinstance(results[0].__cause__, StoreUnavailable)
    assert len(azure_pipeline.sleeps) == 6, "two jittered pauses in each delivery"
    assert azure_pipeline.incidents() == []
    ((kept, _),) = azure_pipeline.alerts.dead_letters
    assert json.loads(kept.body) == body
    assert telemetry.metrics(
        "AlertsDeadLettered", component="intake", reason="store_unavailable"
    ) == [1.0]
    assert telemetry.metrics("LedgerWriteFailures", component="ledger") == [1.0, 1.0, 1.0]
    last = [line for line in telemetry.logs() if line.get("outcome") == "dead_lettered"]
    assert [(line["reason"], line["error_class"], line["attempt"]) for line in last] == [
        ("store_unavailable", "Cosmos503", 3)
    ]

    replayed = azure_pipeline.deliver(kept.body, kept.body)

    assert replayed == [None, None]
    (incident,) = azure_pipeline.incidents()
    assert incident.alert_count == 1
    assert len(azure_pipeline.requests()) == 1


def test_req_140_unexpected_error_keeps_the_alert_and_logs_only_the_error_class(
    azure_pipeline: Any, fake_clock: Any, telemetry: Any
) -> None:
    """REQ-140, REQ-103.2: any other error keeps the alert too, and logs no content (BR6.2)."""

    class BrokenLedger:
        def apply_alert(self, alert: Any, received_at: datetime) -> Any:
            raise RuntimeError(f"failed while handling {alert.service}")

    consumer = IntakeConsumer(
        ConsumerSettings(),
        BrokenLedger(),
        azure_pipeline.session_starts,
        clock=azure_pipeline.clock,
    )
    azure_pipeline.alerts.send(json.dumps(fired(azure_pipeline)))

    results = azure_pipeline.alerts.run(
        lambda m: consumer.handle(m.get_body(), queue="alerts", delivery_count=m.delivery_count)
    )

    assert [type(result) for result in results] == [MessageNotProcessedError] * 3
    assert len(azure_pipeline.alerts.dead_letters) == 1
    assert telemetry.metrics("IntakeErrors", component="intake") == [1.0, 1.0, 1.0]
    assert telemetry.metrics(
        "AlertsDeadLettered", component="intake", reason="unexpected_error"
    ) == [1.0]
    errors = [line for line in telemetry.logs() if line["level"] == "ERROR"]
    assert {line["error_class"] for line in errors} == {"RuntimeError"}
    assert "failed while handling" not in telemetry.raw


def test_req_035_info_alert_starts_no_session_and_a_later_warning_starts_one(
    azure_pipeline: Any, fake_clock: Any, telemetry: Any
) -> None:
    """REQ-035, REQ-121.1, REQ-031: below the session severities, an alert is only recorded (S4).

    The later warning attaches to the same incident, raises its severity, becomes
    the alert the latency is measured from, and asks for the one session (BR4.6).
    """
    azure_pipeline.deliver(fired(azure_pipeline, severity="info", alertname="PaymentQueueDepth"))
    assert azure_pipeline.requests() == []
    created = azure_pipeline.incidents()[0].timestamps.record_created

    fake_clock.advance(seconds=40)
    azure_pipeline.deliver(
        fired(azure_pipeline, severity="warning", alertname="PaymentLatencyHigh", seconds_ago=10)
    )

    (incident,) = azure_pipeline.incidents()
    assert (incident.severity, incident.alert_count) == ("warning", 2)
    assert incident.created_at == created
    assert incident.timestamps.record_created == azure_pipeline.clock()
    assert incident.timestamps.alert_fired == azure_pipeline.clock() - timedelta(seconds=10)
    assert [request["incident_id"] for request in azure_pipeline.requests()] == [
        incident.incident_id
    ]
    assert telemetry.metrics("AlertToRecordSeconds", component="intake") == [25.0, 10.0]


def test_req_140_failed_session_hand_off_is_counted_and_the_sweep_asks_again(
    azure_pipeline: Any, fake_clock: Any, telemetry: Any
) -> None:
    """REQ-140, REQ-034: a session start the queue refuses is not lost (BR4.5, BR2.5).

    The alert is recorded and its message completes; the failure is logged and
    counted. Inside the 120-second window the sweep leaves the incident alone,
    and a second sweep in the same minute asks only once; after it, the sweep
    records a new request and hands it off.
    """
    azure_pipeline.session_starts.send_failures.append("ServiceBusConnectionError")

    results = azure_pipeline.deliver(fired(azure_pipeline))

    assert results == [None]
    (incident,) = azure_pipeline.incidents()
    assert incident.session_request_count == 1
    assert azure_pipeline.requests() == []
    assert telemetry.metrics("SessionStartFailures", component="intake") == [1.0]
    refused = [line for line in telemetry.logs() if line.get("reason") == "session_start_failed"]
    assert [(line["incident_id"], line["error_class"]) for line in refused] == [
        (incident.incident_id, "ServiceBusConnectionError")
    ]

    assert azure_pipeline.sweep.run() == {"checked": 1, "unchanged": 1}
    fake_clock.advance(seconds=121)
    assert azure_pipeline.sweep.run() == {"checked": 1, "session_requested": 1}
    assert azure_pipeline.sweep.run() == {"checked": 1, "unchanged": 1}

    (request,) = azure_pipeline.requests()
    assert (request["incident_id"], request["service"]) == (incident.incident_id, "payment")
    (stored,) = azure_pipeline.incidents()
    assert stored.session_request_count == 2
    assert stored.timestamps.session_requested == incident.timestamps.session_requested


def test_req_140_sweep_releases_stale_sessions_and_leaves_the_rest(
    azure_pipeline: Any, fake_clock: Any, telemetry: Any
) -> None:
    """REQ-140, REQ-031: the sweep frees a service whose session died (BR2.5, BR3.10).

    Azure Monitor does not repeat a firing alert, so only the sweep reaches the
    stale incident: it is escalated ``session_lost`` and the next alert for the
    service opens a new incident. An escalated incident and an info-only one are
    left alone.
    """
    azure_pipeline.deliver(
        fired(azure_pipeline, "payment"),
        fired(azure_pipeline, "checkout"),
        fired(azure_pipeline, "email", severity="info"),
    )
    by_service = {incident.service: incident.incident_id for incident in azure_pipeline.incidents()}
    for service in ("payment", "checkout"):
        azure_pipeline.ledger.advance(
            by_service[service],
            IncidentStatus.INVESTIGATING,
            IncidentPatch(session_started=azure_pipeline.clock()),
            service=service,
        )
    azure_pipeline.ledger.advance(
        by_service["checkout"],
        IncidentStatus.ESCALATED,
        IncidentPatch(escalation_reason=EscalationReason.SKELETON_READ_DONE),
        service="checkout",
    )
    fake_clock.advance(minutes=15, seconds=1)

    done = azure_pipeline.sweep.run()

    assert done == {"checked": 2, "released": 1, "unchanged": 1}
    stored = {incident.service: incident for incident in azure_pipeline.incidents()}
    assert stored["payment"].escalation_reason is EscalationReason.SESSION_LOST
    assert stored["payment"].timestamps.escalated == azure_pipeline.clock()
    assert stored["checkout"].escalation_reason is EscalationReason.SKELETON_READ_DONE
    assert stored["email"].status is IncidentStatus.OPEN
    assert telemetry.metrics("StaleSessionsReleased", component="sweep") == [1.0]
    released = [line for line in telemetry.logs() if line.get("reason") == "session_lost"]
    assert [line["incident_id"] for line in released] == [by_service["payment"]]

    azure_pipeline.deliver(fired(azure_pipeline, "payment", alertname="PaymentLatencyHigh"))

    assert len([i for i in azure_pipeline.incidents() if i.service == "payment"]) == 2


def test_req_140_sweep_goes_on_past_a_failing_incident_and_reports_a_store_outage(
    azure_pipeline: Any, fake_clock: Any, telemetry: Any
) -> None:
    """REQ-140, REQ-103.2: one incident that fails does not stop the sweep (BR2.5).

    A sweep that cannot list the incidents raises, so the failed run is visible.
    """
    azure_pipeline.deliver(fired(azure_pipeline, "payment"), fired(azure_pipeline, "checkout"))
    fake_clock.advance(seconds=121)
    real_recover = azure_pipeline.ledger.recover

    def recover(incident_id: str, service: str | None = None) -> Any:
        if service == "checkout":
            raise RuntimeError("failed on checkout")
        return real_recover(incident_id, service)

    azure_pipeline.ledger.recover = recover
    sweep = RecoverySweep(azure_pipeline.ledger, azure_pipeline.session_starts)

    assert sweep.run() == {"checked": 2, "failed": 1, "session_requested": 1}
    assert telemetry.metrics("SweepErrors", component="sweep") == [1.0]
    assert "failed on checkout" not in telemetry.raw

    azure_pipeline.container.failures.append(
        CosmosHttpResponseError(status_code=503, message="unavailable")
    )
    with pytest.raises(StoreUnavailable):
        sweep.run()
    assert telemetry.metrics("SweepErrors", component="sweep") == [1.0, 1.0]


def test_req_120_burst_of_200_alerts_is_all_recorded_with_no_alert_lost(
    azure_pipeline: Any, fake_clock: Any, telemetry: Any
) -> None:
    """REQ-120.5, REQ-140.1, REQ-031, REQ-141.1: a burst of 200 alerts loses no alert.

    200 notifications across 15 services, one per alert as Azure Monitor sends
    them, 20 of them enqueued twice, and one late joiner six minutes on for a
    service whose session never started. Every alert ends on its service's one
    incident; nothing is dead-lettered; each service at a session severity gets
    one session start, and the late joiner asks again (BR4.2).
    """
    plan = notifications.load("burst.json")
    burst = notifications.burst()
    start = datetime.fromisoformat(plan["started_at"])
    fake_clock.current = start + timedelta(seconds=30)

    results = azure_pipeline.deliver(*burst[:-1], *burst[:20])
    fake_clock.current = start + timedelta(minutes=plan["late_joiner"]["minutes_after_start"])
    fake_clock.advance(seconds=10)
    results += azure_pipeline.deliver(burst[-1])

    assert len(burst) == 200
    assert results == [None] * 220
    assert azure_pipeline.alerts.dead_letters == []
    assert azure_pipeline.alerts.messages == []
    incidents = {incident.service: incident for incident in azure_pipeline.incidents()}
    expected = {group["service"]: group["alerts"] for group in plan["services"]}
    expected[plan["late_joiner"]["service"]] += 1
    assert {service: i.alert_count for service, i in incidents.items()} == expected
    assert sum(expected.values()) == 200
    assert len(azure_pipeline.container.documents("inbound_event")) == 200
    assert all(len(i.alerts) == i.alert_count for i in incidents.values())
    assert not any(i.timestamps.alert_fired_suspect for i in incidents.values())
    requested = Counter(request["service"] for request in azure_pipeline.requests())
    session_services = {g["service"] for g in plan["services"] if g["severity"] != "info"}
    assert set(requested) == session_services
    assert requested.pop("flagd") == 2
    assert set(requested.values()) == {1}
    assert incidents["flagd"].severity == "critical"
    assert telemetry.metrics("AlertsDuplicate", component="intake") == [1.0] * 20
    assert len(telemetry.metrics("AlertsReceived", component="intake")) == 220
    assert ANNOTATION not in telemetry.raw
