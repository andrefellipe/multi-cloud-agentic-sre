"""Tests of the incident ledger on Cosmos DB (plan Steps 22 and 23).

The store is the in-memory container of ``tests/u1/fakes/cosmos.py``, which
enforces partitions, ETags, all-or-nothing batches and item time to live.
"""

from collections.abc import Callable
from datetime import timedelta
from typing import Any

import pytest
from azure.cosmos.exceptions import CosmosHttpResponseError

from agents.contracts.common import format_instant
from agents.contracts.incident import EscalationReason, IncidentPatch, IncidentStatus
from agents.contracts.session import SessionKind
from agents.ledger.errors import IncidentNotFoundError, StoreUnavailable, TransitionNotAllowed
from agents.ledger.ledger import ApplyOutcome, RecoveryOutcome, SessionStartVerdict

MakeLedger = Callable[..., Any]


def test_req_030_firing_alert_creates_an_open_incident_with_marker_event_and_request(
    make_ledger: MakeLedger,
) -> None:
    """REQ-030, REQ-121.1, REQ-141.1: a firing alert for a service with no incident (BR3.1, BR3.2).

    The incident, its marker and the inbound event are written in one batch in
    the service's partition; the event carries its time to live (BR2.3); the
    request to hand off carries the partition key (PD-1).
    """
    under = make_ledger()
    alert = under.alert()

    applied = under.apply(alert)

    assert applied.outcome is ApplyOutcome.CREATED
    assert under.container.batches == [("payment", ["create", "create", "create"])]
    (incident,) = under.container.documents("incident")
    assert incident["id"] == applied.incident_id
    assert (incident["service"], incident["status"], incident["severity"]) == (
        "payment",
        "open",
        "critical",
    )
    assert incident["version"] == 1
    assert incident["timestamps"]["alert_fired"] == format_instant(alert.starts_at)
    assert incident["timestamps"]["record_created"] == format_instant(under.clock.now())
    assert incident["timestamps"]["session_requested"] == format_instant(under.clock.now())
    assert applied.alert_to_record_seconds == pytest.approx(25.0)
    assert under.markers() == {"payment": applied.incident_id}
    (event,) = under.container.documents("inbound_event")
    assert (event["id"], event["service"], event["outcome"], event["incident_id"]) == (
        alert.idempotency_key,
        "payment",
        "created",
        applied.incident_id,
    )
    assert event["ttl"] == 14 * 24 * 60 * 60
    request = applied.session_start
    assert request is not None
    assert (request.incident_id, request.service, request.kind) == (
        applied.incident_id,
        "payment",
        SessionKind.INCIDENT,
    )
    assert under.metrics.counts == {"LedgerWrites": 1}


def test_req_031_second_alert_attaches_without_a_second_session(make_ledger: MakeLedger) -> None:
    """REQ-031, REQ-035: a further alert for the service attaches to its open incident (BR3.3).

    Another service's alert opens its own incident in its own partition.
    """
    under = make_ledger()
    first = under.apply(under.alert())
    under.clock.advance(seconds=5)

    second = under.apply(under.alert(alertname="PaymentLatencyHigh", severity="warning"))
    other = under.apply(under.alert("checkout"))

    assert second.outcome is ApplyOutcome.ATTACHED
    assert second.incident_id == first.incident_id
    assert second.session_start is None, "attaching never asks for a second session (BR4.4)"
    assert other.outcome is ApplyOutcome.CREATED
    assert other.incident_id != first.incident_id
    stored = under.ledger.get_incident(first.incident_id, "payment")
    assert stored is not None
    assert (stored.alert_count, len(stored.alerts), stored.severity, stored.version) == (
        2,
        2,
        "critical",
        2,
    )
    assert stored.session_request_count == 1
    assert under.markers() == {"payment": first.incident_id, "checkout": other.incident_id}
    assert [partition for partition, _ in under.container.batches] == [
        "payment",
        "payment",
        "checkout",
    ]


def test_req_032_duplicate_adds_nothing_but_retries_a_stuck_session_request(
    make_ledger: MakeLedger,
) -> None:
    """REQ-032, REQ-141.1: a key already stored adds nothing to the incident (BR2.2).

    Inside the 120-second window nothing is written; after it, the repeat asks
    again for the session that never started (BR2.5).
    """
    under = make_ledger()
    alert = under.alert()
    first = under.apply(alert)
    writes = len(under.container.batches)

    under.clock.advance(seconds=30)
    repeat = under.apply(alert)

    assert repeat.outcome is ApplyOutcome.DUPLICATE
    assert repeat.incident_id == first.incident_id
    assert repeat.session_start is None
    assert len(under.container.batches) == writes

    under.clock.advance(seconds=120)
    late_repeat = under.apply(alert)

    assert late_repeat.outcome is ApplyOutcome.DUPLICATE
    assert late_repeat.session_start is not None
    stored = under.ledger.get_incident(first.incident_id, "payment")
    assert stored is not None
    assert (stored.alert_count, stored.session_request_count) == (1, 2)
    assert stored.timestamps.session_requested == first.session_start.requested_at
    assert len(under.container.documents("inbound_event")) == 1


def test_req_032_inbound_event_expires_through_the_item_time_to_live(
    make_ledger: MakeLedger,
) -> None:
    """REQ-032: the stored key is kept 14 days by the item's time to live (BR2.3).

    Just before the 14 days a repeat is a duplicate; after them Cosmos DB has
    removed the event, so the same notification is applied as a new alert.
    """
    under = make_ledger()
    alert = under.alert()
    first = under.apply(alert)

    under.clock.advance(days=14, seconds=-1)
    assert under.apply(alert).outcome is ApplyOutcome.DUPLICATE

    under.clock.advance(seconds=2)
    assert under.container.documents("inbound_event") == []
    again = under.apply(alert)

    assert again.outcome is ApplyOutcome.ATTACHED
    assert again.incident_id == first.incident_id
    assert len(under.container.documents("inbound_event")) == 1


def test_req_030_resolved_alert_is_recorded_on_its_incident_or_as_unmatched(
    make_ledger: MakeLedger,
) -> None:
    """REQ-030, REQ-141.1: a resolved alert finds its incident through the firing record (BR3.5).

    ``resolved_at`` is set even when the incident is terminal. A resolved
    notification with no firing record creates nothing and is kept as unmatched.
    """
    under = make_ledger()
    fired = under.apply(under.alert())
    under.ledger.advance(
        fired.incident_id, IncidentStatus.INVESTIGATING, IncidentPatch(), service="payment"
    )
    under.ledger.advance(
        fired.incident_id,
        IncidentStatus.ESCALATED,
        IncidentPatch(escalation_reason=EscalationReason.SKELETON_READ_DONE),
        service="payment",
    )
    under.clock.advance(minutes=9)

    resolved = under.apply(under.alert(resolved=True, seconds_ago=25 + 9 * 60))
    unmatched = under.apply(under.alert("checkout", resolved=True))

    assert resolved.outcome is ApplyOutcome.RESOLVED_RECORDED
    assert resolved.incident_id == fired.incident_id
    stored = under.ledger.get_incident(fired.incident_id, "payment")
    assert stored is not None
    assert stored.status is IncidentStatus.ESCALATED
    assert stored.alerts[0].resolved_at == under.clock.now()
    assert unmatched.outcome is ApplyOutcome.RESOLVED_UNMATCHED
    assert unmatched.incident_id is None
    assert len(under.container.documents("incident")) == 1
    outcomes = {e["service"]: e["outcome"] for e in under.container.documents("inbound_event")}
    assert outcomes["checkout"] == "resolved_unmatched"


def test_req_140_new_alert_releases_a_stale_session_and_opens_a_new_incident(
    make_ledger: MakeLedger,
) -> None:
    """REQ-140, REQ-031: a session that died more than 15 minutes ago is released (BR3.10).

    The stale incident is escalated with ``session_lost``, and the new incident,
    the moved marker and the event are written in the same four-item batch.
    """
    under = make_ledger()
    first = under.apply(under.alert())
    under.ledger.advance(
        first.incident_id,
        IncidentStatus.INVESTIGATING,
        IncidentPatch(session_started=under.clock.now()),
        service="payment",
    )
    under.clock.advance(minutes=15, seconds=1)

    second = under.apply(under.alert(alertname="PaymentLatencyHigh"))

    assert second.outcome is ApplyOutcome.CREATED
    assert second.released_incident_id == first.incident_id
    assert second.session_start is not None
    assert under.container.batches[-1] == ("payment", ["create", "replace", "replace", "create"])
    released = under.ledger.get_incident(first.incident_id, "payment")
    assert released is not None
    assert (released.status, released.escalation_reason) == (
        IncidentStatus.ESCALATED,
        EscalationReason.SESSION_LOST,
    )
    assert released.timestamps.escalated == under.clock.now()
    assert under.markers() == {"payment": second.incident_id}


def test_req_140_recovery_releases_a_stale_incident_or_asks_again_for_its_session(
    make_ledger: MakeLedger,
) -> None:
    """REQ-140, REQ-034: the recovery checks free a stuck incident or retry its start (BR2.5).

    The sweep's list holds only open and investigating incidents. An open
    incident with no session after the 120-second window gets a new request; a
    stale one is escalated ``session_lost`` and its marker freed; one inside
    the window, or below a session severity, is left alone.
    """
    under = make_ledger()
    waiting = under.apply(under.alert("payment"))
    stale = under.apply(under.alert("checkout"))
    quiet = under.apply(under.alert("email", severity="info"))
    done = under.apply(under.alert("cart"))
    under.ledger.advance(
        stale.incident_id,
        IncidentStatus.INVESTIGATING,
        IncidentPatch(session_started=under.clock.now()),
        service="checkout",
    )
    under.ledger.advance(done.incident_id, IncidentStatus.INVESTIGATING, service="cart")
    under.ledger.advance(
        done.incident_id,
        IncidentStatus.ESCALATED,
        IncidentPatch(escalation_reason=EscalationReason.SKELETON_READ_DONE),
        service="cart",
    )

    assert under.ledger.recover(waiting.incident_id, "payment").outcome is RecoveryOutcome.UNCHANGED
    under.clock.advance(minutes=15, seconds=1)
    active = {incident.service for incident in under.ledger.active_incidents()}
    asked = under.ledger.recover(waiting.incident_id, "payment")
    freed = under.ledger.recover(stale.incident_id, "checkout")
    left = under.ledger.recover(quiet.incident_id, "email")

    assert active == {"payment", "checkout", "email"}
    assert asked.outcome is RecoveryOutcome.SESSION_REQUESTED
    assert asked.session_start is not None
    assert (asked.session_start.incident_id, asked.session_start.service) == (
        waiting.incident_id,
        "payment",
    )
    assert freed.outcome is RecoveryOutcome.RELEASED
    released = under.ledger.get_incident(stale.incident_id, "checkout")
    assert released is not None
    assert released.escalation_reason is EscalationReason.SESSION_LOST
    assert left.outcome is RecoveryOutcome.UNCHANGED
    assert under.markers() == {"payment": waiting.incident_id, "email": quiet.incident_id}
    assert under.ledger.recover("01JUNKNOWNINCIDENT000000000", "payment").outcome is (
        RecoveryOutcome.UNCHANGED
    )


def test_req_031_advance_follows_the_state_machine_and_refuses_the_rest(
    make_ledger: MakeLedger,
) -> None:
    """REQ-031: status changes follow the state machine; anything else is refused (BR3.6, BR3.7).

    A terminal status removes the service's marker in the same batch (BR3.1). A
    caller without the service still finds the incident, through a query.
    """
    under = make_ledger()
    applied = under.apply(under.alert())
    incident_id = applied.incident_id

    assert under.ledger.session_start_check(incident_id, "payment") is SessionStartVerdict.ALLOWED
    with pytest.raises(TransitionNotAllowed):
        under.ledger.advance(incident_id, IncidentStatus.RECOVERED, service="payment")
    with pytest.raises(IncidentNotFoundError):
        under.ledger.advance("01JUNKNOWNINCIDENT000000000", IncidentStatus.INVESTIGATING)

    started = under.ledger.advance(
        incident_id,
        IncidentStatus.INVESTIGATING,
        IncidentPatch(session_started=under.clock.now()),
    )
    assert under.container.queries == 2, "no service given: the incident was searched for"
    assert started.timestamps.session_started == under.clock.now()
    assert under.ledger.session_start_check(incident_id) is (
        SessionStartVerdict.SESSION_ALREADY_STARTED
    )
    ended = under.ledger.advance(
        incident_id,
        IncidentStatus.ESCALATED,
        IncidentPatch(escalation_reason=EscalationReason.MODEL_UNAVAILABLE),
        service="payment",
    )

    assert (ended.status, ended.escalation_reason, ended.version) == (
        IncidentStatus.ESCALATED,
        EscalationReason.MODEL_UNAVAILABLE,
        3,
    )
    assert under.container.batches[-1] == ("payment", ["replace", "delete"])
    assert under.markers() == {}
    assert under.ledger.session_start_check(incident_id, "payment") is (
        SessionStartVerdict.INCIDENT_TERMINAL
    )
    assert under.ledger.session_start_check("01JUNKNOWNINCIDENT000000000", "payment") is (
        SessionStartVerdict.INCIDENT_NOT_FOUND
    )
    with pytest.raises(TransitionNotAllowed):
        under.ledger.advance(incident_id, IncidentStatus.INVESTIGATING, service="payment")


def test_req_031_conflicting_write_is_read_again_and_retried_then_gives_up(
    make_ledger: MakeLedger,
) -> None:
    """REQ-031, REQ-033: a write that loses a race is re-read and re-applied (BR3.8, BR6.1).

    Another writer changes the incident between the read and the batch, so its
    ETag no longer matches: nothing of the batch is written, and the second
    attempt attaches to what the other writer left. A store that fails three
    times ends in StoreUnavailable, after two jittered pauses.
    """
    under = make_ledger()
    first = under.apply(under.alert())

    def another_writer() -> None:
        (current,) = under.container.documents("incident")
        current["alert_count"] += 1
        under.container.put(current)

    under.container.before_batch.append(another_writer)
    attached = under.apply(under.alert(alertname="PaymentLatencyHigh"))

    assert attached.outcome is ApplyOutcome.ATTACHED
    stored = under.ledger.get_incident(first.incident_id, "payment")
    assert stored is not None
    assert stored.alert_count == 3, "the other writer's change and this alert are both kept"
    assert len(under.container.documents("inbound_event")) == 2
    assert under.metrics.counts == {"LedgerConflicts": 1, "LedgerWrites": 2}
    assert len(under.sleeps) == 1
    assert 0.0 <= under.sleeps[0] <= 0.1

    under.container.failures.extend(
        CosmosHttpResponseError(status_code=503, message="unavailable") for _ in range(3)
    )
    with pytest.raises(StoreUnavailable) as refused:
        under.apply(under.alert(alertname="PaymentSaturationHigh"))

    assert (refused.value.attempts, refused.value.last_error) == (3, "Cosmos503")
    assert under.metrics.counts["LedgerWriteFailures"] == 1
    assert len(under.sleeps) == 3
    assert len(under.container.documents("inbound_event")) == 2, "a failed alert leaves nothing"


def test_req_031_hundred_alerts_are_listed_and_the_rest_counted(make_ledger: MakeLedger) -> None:
    """REQ-031, REQ-035, REQ-121: an incident lists at most 100 alerts (BR3.9).

    Later alerts are counted and still recorded as inbound events. A severity
    rise among them makes that alert the trigger of the latency timestamps and
    asks for the session (BR4.6, BR4.2).
    """
    under = make_ledger()
    first = under.apply(under.alert(severity="info", alertname="Alert000"))
    assert first.session_start is None
    for index in range(1, 104):
        under.clock.advance(seconds=1)
        under.apply(under.alert(severity="info", alertname=f"Alert{index:03d}"))
    under.clock.advance(seconds=1)

    risen = under.apply(under.alert(severity="critical", alertname="AlertRise", seconds_ago=40))

    stored = under.ledger.get_incident(first.incident_id, "payment")
    assert stored is not None
    assert (len(stored.alerts), stored.alert_count, stored.severity) == (100, 105, "critical")
    assert len(under.container.documents("inbound_event")) == 105
    assert risen.outcome is ApplyOutcome.ATTACHED
    assert risen.session_start is not None
    assert risen.alert_to_record_seconds == pytest.approx(40.0)
    assert stored.timestamps.record_created == under.clock.now()
    assert stored.created_at == stored.timestamps.record_created - timedelta(seconds=104)
