"""Tests of tools/lab/replay_dead_letters.py (plan Step 28): a dead letter replays by its own path.

Service Bus and Cosmos DB are the in-memory fakes of tests/u1/fakes. The script's
own adapter runs on ``FakeDeadLetterReceiver``, which stands in for the SDK's
receiver on a dead-letter sub-queue, and the real ledger and the real consumer
run on the same fakes. So a replay really applies, and idempotency really holds.
"""

import io
import json
from datetime import timedelta
from types import ModuleType
from typing import Any

import pytest
from azure.core.exceptions import ClientAuthenticationError
from azure.cosmos.exceptions import CosmosHttpResponseError
from azure.servicebus.exceptions import ServiceBusAuthorizationError

from agents.contracts.incident import EscalationReason, IncidentPatch, IncidentStatus
from agents.contracts.session import SessionKind, SessionStartRequest
from agents.ledger.cosmos import CosmosLedgerStore
from tests.u1.fakes import notifications
from tests.u1.fakes.service_bus import TTL_EXPIRED, FakeDeadLetterReceiver

NAMESPACE = "sbns-example.servicebus.windows.net"
LEDGER_ENDPOINT = "https://cosmos-example.documents.azure.com:443/"
SECRET_WORD = "do-not-print-this"  # noqa: S105 - a marker the output is searched for
DEAD_LETTERED = "dead-lettered for MaxDeliveryCountExceeded"


class Lab:
    """The two queues, their dead-letter sub-queues and the ledger, as the script sees them."""

    def __init__(self, script: ModuleType, pipeline: Any) -> None:
        self.script = script
        self.pipeline = pipeline
        self.receivers = {
            "alerts": FakeDeadLetterReceiver(pipeline.alerts),
            "session-starts": FakeDeadLetterReceiver(pipeline.session_starts),
        }
        self.out = ""
        self.err = ""

    def run(self, *arguments: str) -> int:
        """Run the script once, as you would, and keep what it printed."""
        script, out, err = self.script, io.StringIO(), io.StringIO()
        queues = [
            script.ReplayQueue(
                queue.name,
                shape,
                script.ServiceBusDeadLetters(self.receivers[queue.name], 0),
                queue,
            )
            for queue, shape in (
                (self.pipeline.alerts, script.Shape.ALERT),
                (self.pipeline.session_starts, script.Shape.SESSION_START),
            )
        ]
        status = script.main(
            ["--namespace", NAMESPACE, "--cosmos-endpoint", LEDGER_ENDPOINT, *arguments],
            environ={},
            queues=queues,
            ledger=self.pipeline.ledger,
            console=script.Console(out, err),
        )
        self.out, self.err = out.getvalue(), err.getvalue()
        return int(status)

    def lines(self) -> list[str]:
        return self.out.splitlines()

    def waiting(self, queue: str) -> list[str]:
        """The bodies in a queue's dead-letter sub-queue."""
        source = self.pipeline.alerts if queue == "alerts" else self.pipeline.session_starts
        return [message.body for message, _ in source.dead_letters]


@pytest.fixture
def lab(replay_dead_letters: ModuleType, azure_pipeline: Any) -> Lab:
    return Lab(replay_dead_letters, azure_pipeline)


def fired(pipeline: Any, service: str = "payment", **changes: Any) -> str:
    """A notification for an alert that started 25 seconds ago, as the intake enqueues it."""
    body = notifications.notification(
        service=service, fired_at=pipeline.clock() - timedelta(seconds=25), **changes
    )
    return json.dumps(body)


def open_incident(pipeline: Any, service: str = "payment", **changes: Any) -> Any:
    """Record a firing alert through the real consumer and return its incident."""
    assert pipeline.deliver(fired(pipeline, service, **changes)) == [None]
    return next(incident for incident in pipeline.incidents() if incident.service == service)


def session_start(pipeline: Any, incident_id: str, service: str | None = "payment") -> str:
    request = SessionStartRequest(
        schema_version=1,
        incident_id=incident_id,
        service=service,
        kind=SessionKind.INCIDENT,
        requested_at=pipeline.clock(),
    )
    return request.model_dump_json()


def test_req_140_listing_changes_nothing_and_says_what_apply_would_do(lab: Lab) -> None:
    """REQ-140.1, REQ-140.2: without --apply the script only lists the dead letters (BR6.6).

    It peeks, so nothing is locked, sent or removed, and it prints one line per
    dead letter with its queue, why the queue dead-lettered it and what --apply
    would do, never its content. A dead letter with no message ID is named by
    its sequence number.
    """
    pipeline = lab.pipeline
    incident = open_incident(pipeline)
    pipeline.session_starts.messages.clear()
    alert = fired(
        pipeline, "cart", alertname="CartErrorRatioHigh", extra_labels={"note": SECRET_WORD}
    )
    pipeline.alerts.dead_letter(alert)
    pipeline.alerts.dead_letter("not json " + SECRET_WORD, TTL_EXPIRED)
    pipeline.session_starts.dead_letter(session_start(pipeline, incident.incident_id))
    lab.receivers["alerts"].message_ids[alert] = "message-7"

    assert lab.run() == 0

    assert lab.lines() == [
        "alerts: message-7: alert notification (as the intake accepted it), "
        "dead-lettered for MaxDeliveryCountExceeded: would be sent back to alerts",
        "alerts: 2: unrecognised (not JSON), dead-lettered for TTLExpiredException: would be left",
        f"session-starts: 1: session start (incident {incident.incident_id}), "
        "dead-lettered for MaxDeliveryCountExceeded: would be sent back to session-starts",
        "3 dead letter(s) listed; nothing was changed. Run again with --apply to replay.",
    ]
    assert SECRET_WORD not in lab.out + lab.err
    assert len(lab.waiting("alerts")) == 2
    assert len(lab.waiting("session-starts")) == 1
    assert pipeline.alerts.messages == []
    assert pipeline.session_starts.messages == []
    assert all(message.locked_until is None for message, _ in pipeline.alerts.dead_letters)

    assert lab.run("--max-items", "1") == 0
    assert lab.lines()[-1].startswith("1 dead letter(s) listed")


def test_req_033_dead_lettered_alert_goes_back_to_its_queue_and_is_recorded_once(lab: Lab) -> None:
    """REQ-033, REQ-140.1, REQ-141.1: an alert the store never took is replayed and recorded (S6).

    The store refuses every write, so the queue dead-letters the alert after its
    three deliveries. With the store back, --apply sends the notification back
    to ``alerts`` unchanged and removes the dead letter; the pipeline then
    records it. Replaying a copy of an alert that was recorded has no second
    effect (BR2.2), and a second run finds nothing.
    """
    pipeline = lab.pipeline
    pipeline.container.failures.extend(
        CosmosHttpResponseError(status_code=503, message="unavailable") for _ in range(9)
    )
    body = fired(pipeline)
    assert len(pipeline.deliver(body)) == 3
    assert lab.waiting("alerts") == [body]
    assert pipeline.incidents() == []

    assert lab.run("--apply") == 0

    assert lab.lines() == [
        "alerts: 1: alert notification (as the intake accepted it), "
        "dead-lettered for MaxDeliveryCountExceeded: sent back to alerts",
        "1 dead letter(s) read; 1 replayed or dropped; 0 left.",
    ]
    assert lab.waiting("alerts") == []
    assert pipeline.alerts.bodies() == [body]
    assert pipeline.alerts.run(pipeline.consume) == [None]
    (incident,) = pipeline.incidents()
    assert incident.alert_count == 1

    pipeline.alerts.dead_letter(body)
    assert lab.run("--apply") == 0
    assert pipeline.alerts.run(pipeline.consume) == [None]
    (incident,) = pipeline.incidents()
    assert incident.alert_count == 1
    assert len(pipeline.requests()) == 1

    assert lab.run("--apply") == 0
    assert lab.lines() == ["0 dead letter(s) read; 0 replayed or dropped; 0 left."]


def test_req_140_session_start_is_sent_back_only_for_an_open_incident_with_no_session(
    lab: Lab,
) -> None:
    """REQ-140.1: a session start replays only while its incident still needs one (BR6.6, BR4.4).

    The request of an open incident with no session goes back to
    ``session-starts`` unchanged. One whose incident is escalated, has its
    session running, or does not exist is dropped: removed, with the reason
    printed, and nothing sent.
    """
    pipeline, ledger = lab.pipeline, lab.pipeline.ledger
    waiting = open_incident(pipeline, "payment")
    ended = open_incident(pipeline, "cart", alertname="CartErrorRatioHigh")
    running = open_incident(pipeline, "checkout", alertname="CheckoutErrorRatioHigh")
    now = pipeline.clock()
    for incident in (ended, running):
        ledger.advance(
            incident.incident_id,
            IncidentStatus.INVESTIGATING,
            IncidentPatch(session_started=now),
            service=incident.service,
        )
    ledger.advance(
        ended.incident_id,
        IncidentStatus.ESCALATED,
        IncidentPatch(escalation_reason=EscalationReason.READ_FAILED),
        service=ended.service,
    )
    pipeline.session_starts.messages.clear()
    wanted = session_start(pipeline, waiting.incident_id, "payment")
    for body in (
        wanted,
        session_start(pipeline, ended.incident_id, "cart"),
        session_start(pipeline, running.incident_id, "checkout"),
        session_start(pipeline, "01JD0000000000000000000009", "payment"),
    ):
        pipeline.session_starts.dead_letter(body)

    assert lab.run("--apply") == 0

    start = "session-starts: {}: session start (incident {}), " + DEAD_LETTERED + ": {}"
    assert lab.lines() == [
        start.format(1, waiting.incident_id, "sent back to session-starts"),
        start.format(2, ended.incident_id, "dropped: incident_terminal"),
        start.format(3, running.incident_id, "dropped: session_already_started"),
        start.format(4, "01JD0000000000000000000009", "dropped: incident_not_found"),
        "4 dead letter(s) read; 4 replayed or dropped; 0 left.",
    ]
    assert pipeline.session_starts.bodies() == [wanted]
    assert lab.waiting("session-starts") == []


def test_req_141_what_cannot_be_replayed_stays_and_the_rest_goes_on(
    lab: Lab, fake_clock: Any
) -> None:
    """REQ-141.1, REQ-140.1: a dead letter is removed only after its replay was sent (BR6.6).

    A replay that cannot be sent, a session start the ledger cannot be asked
    about, one that names no service, a body that is no session start, and a
    dead letter that cannot be removed after its replay all stay in their
    sub-queue; the others are replayed, and the exit status is 1. Once the
    locks have run out, a second run replays what the first could not.
    """
    pipeline = lab.pipeline
    incident = open_incident(pipeline)
    pipeline.session_starts.messages.clear()
    first, second = fired(pipeline, "cart"), fired(pipeline, "checkout")
    third = fired(pipeline, "shipping")
    for body in (first, second, third):
        pipeline.alerts.dead_letter(body)
    request = session_start(pipeline, incident.incident_id)
    for body in (
        request,
        session_start(pipeline, incident.incident_id, service=None),
        json.dumps({"incident": SECRET_WORD}),
    ):
        pipeline.session_starts.dead_letter(body)
    pipeline.alerts.send_failures.append("ServiceBusServerBusyError")
    pipeline.container.failures.append(
        CosmosHttpResponseError(status_code=503, message="unavailable")
    )

    # The second alert's replay is sent, and then removing its dead letter fails.
    original_complete = lab.receivers["alerts"].complete_message
    refused: list[Any] = []

    def complete(message: Any) -> None:
        if message.source.body == second and not refused:
            refused.append(message)
            raise ServiceBusAuthorizationError(message=f"no claim for {SECRET_WORD}")
        original_complete(message)

    lab.receivers["alerts"].complete_message = complete  # type: ignore[method-assign]

    assert lab.run("--apply") == 1

    alert = "alerts: {}: alert notification (as the intake accepted it), " + DEAD_LETTERED + ": {}"
    start = "session-starts: {}: {}, " + DEAD_LETTERED + ": {}"
    assert lab.lines() == [
        alert.format(1, "not sent back (ServiceBusServerBusyError); left"),
        alert.format(
            2, "sent back to alerts, but not removed (ServiceBusAuthorizationError); left"
        ),
        alert.format(3, "sent back to alerts"),
        start.format(
            1,
            f"session start (incident {incident.incident_id}; the ledger answered Cosmos503)",
            "left",
        ),
        start.format(2, f"unrecognised (incident {incident.incident_id}, with no service)", "left"),
        start.format(3, "unrecognised (not a session start)", "left"),
        "6 dead letter(s) read; 1 replayed or dropped; 5 left.",
    ]
    assert SECRET_WORD not in lab.out + lab.err
    assert lab.waiting("alerts") == [first, second]
    assert pipeline.alerts.bodies() == [second, third]
    assert len(lab.waiting("session-starts")) == 3
    assert pipeline.session_starts.messages == []

    # At once, everything left is still locked by the first run: nothing is read,
    # and the script says so instead of reporting an empty sub-queue.
    assert lab.run("--apply") == 1
    assert lab.lines() == [
        "0 dead letter(s) read; 0 replayed or dropped; 0 left.",
        "5 more could not be read: an earlier run or another reader still holds them. "
        "Run again in a minute.",
    ]

    fake_clock.advance(seconds=31)
    assert lab.run("--apply") == 1
    assert lab.lines() == [
        alert.format(1, "sent back to alerts"),
        alert.format(2, "sent back to alerts"),
        start.format(
            1, f"session start (incident {incident.incident_id})", "sent back to session-starts"
        ),
        start.format(2, f"unrecognised (incident {incident.incident_id}, with no service)", "left"),
        start.format(3, "unrecognised (not a session start)", "left"),
        "5 dead letter(s) read; 3 replayed or dropped; 2 left.",
    ]
    assert lab.waiting("alerts") == []
    assert pipeline.alerts.bodies() == [second, third, first, second]
    assert pipeline.session_starts.bodies() == [request]


def test_req_141_replay_that_fails_again_is_left_for_the_next_run(lab: Lab) -> None:
    """REQ-141.1: one run replays each dead letter once, however fast it comes back (BR6.6).

    The cause is not fixed: the replayed alert uses its three deliveries again
    and is dead-lettered again while the run is still going. The run does not
    pick it up a second time.
    """
    pipeline = lab.pipeline
    pipeline.alerts.dead_letter(fired(pipeline, "cart"))
    pipeline.alerts.dead_letter(fired(pipeline, "checkout"))
    receive = lab.receivers["alerts"].receive_messages

    def receive_after_the_pipeline_failed_again(*args: Any, **kwargs: Any) -> Any:
        pipeline.container.failures.extend(
            CosmosHttpResponseError(status_code=503, message="unavailable") for _ in range(9)
        )
        pipeline.alerts.run(pipeline.consume)
        return receive(*args, **kwargs)

    lab.receivers["alerts"].receive_messages = receive_after_the_pipeline_failed_again  # type: ignore[method-assign]

    assert lab.run("--apply") == 0

    assert lab.lines()[-1] == "2 dead letter(s) read; 2 replayed or dropped; 0 left."
    assert len(lab.waiting("alerts")) + len(pipeline.alerts.messages) == 2


def test_req_103_azure_failure_is_reported_by_its_class_and_usage_errors_exit_2(
    lab: Lab, replay_dead_letters: ModuleType, monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    """REQ-103.2, REQ-140.1: a failed Azure call ends the run with the error's class only.

    An error's message can carry a namespace or a tenant, so only its class is
    printed, for the sub-queue and for the sign-in alike. Without a namespace
    and a ledger endpoint, from the arguments or the environment, the script
    stops with a usage error before it signs in.
    """
    script = replay_dead_letters
    lab.pipeline.alerts.dead_letter(fired(lab.pipeline))
    lab.receivers["alerts"].failures.append(
        ServiceBusAuthorizationError(message=f"unauthorized for {SECRET_WORD}")
    )

    assert lab.run() == 1
    assert lab.err == (
        "replay_dead_letters: reading the dead letters failed: ServiceBusAuthorizationError\n"
    )
    lab.receivers["alerts"].failures.append(ServiceBusAuthorizationError(message=SECRET_WORD))
    assert lab.run("--apply") == 1
    assert SECRET_WORD not in lab.out + lab.err
    assert len(lab.waiting("alerts")) == 1

    signed_in: list[str] = []

    def no_sign_in() -> Any:
        signed_in.append("asked")
        raise ClientAuthenticationError(message=f"no account for {SECRET_WORD}")

    monkeypatch.setattr(script, "DefaultAzureCredential", no_sign_in)
    environ = {"SERVICE_BUS_NAMESPACE": NAMESPACE, "COSMOS_ENDPOINT": LEDGER_ENDPOINT}
    assert script.main([], environ=environ) == 1
    assert signed_in == ["asked"]
    captured = capsys.readouterr()
    assert captured.err == "replay_dead_letters: an Azure call failed: ClientAuthenticationError\n"

    for arguments, settings in (
        ([], {}),
        (["--namespace", NAMESPACE], {}),
        (["--max-items", "0"], environ),
    ):
        with pytest.raises(SystemExit) as usage:
            script.main(arguments, environ=settings)
        assert usage.value.code == 2
    assert signed_in == ["asked"]
    assert SECRET_WORD not in capsys.readouterr().err


def test_req_140_real_clients_open_each_queues_dead_letter_sub_queue(
    replay_dead_letters: ModuleType, azure_pipeline: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """REQ-140.1, REQ-103.2: the script reads the two sub-queues with your Entra sign-in (LC8).

    It opens the dead-letter sub-queue of ``alerts`` and of ``session-starts``
    on the namespace it was given, with a sender back onto each queue, signs in
    with one credential for Service Bus and the ledger, and closes the client.
    A long sub-queue is peeked page by page; a received dead letter's body is
    read whether the SDK hands it over as bytes, parts or text.
    """
    script = replay_dead_letters
    opened: list[Any] = []

    class Client:
        def __init__(self) -> None:
            self.closed = False

        def get_queue_receiver(self, queue: str, **options: Any) -> Any:
            opened.append(("receiver", queue, options))
            return FakeDeadLetterReceiver(queues[queue])

        def get_queue_sender(self, queue: str) -> Any:
            opened.append(("sender", queue))
            return object()

        def close(self) -> None:
            self.closed = True

    client = Client()
    queues = {"alerts": azure_pipeline.alerts, "session-starts": azure_pipeline.session_starts}
    seen: dict[str, Any] = {}

    def service_bus(environ: Any, credential: Any) -> Client:
        seen["namespace"], seen["bus credential"] = environ["SERVICE_BUS_NAMESPACE"], credential
        return client

    def ledger_store(environ: Any, credential: Any) -> Any:
        seen["endpoint"], seen["ledger credential"] = environ["COSMOS_ENDPOINT"], credential
        seen["database"] = environ.get("COSMOS_DATABASE")
        return CosmosLedgerStore(azure_pipeline.container)

    for number in range(120):
        azure_pipeline.alerts.dead_letter(json.dumps({"number": number}))
    monkeypatch.setattr(script, "DefaultAzureCredential", lambda: "your sign-in")
    monkeypatch.setattr(script.azure, "service_bus", service_bus)
    monkeypatch.setattr(script.azure, "ledger_store", ledger_store)
    out = io.StringIO()

    status = script.main(
        ["--namespace", NAMESPACE, "--max-items", "110"],
        environ={"COSMOS_ENDPOINT": LEDGER_ENDPOINT, "COSMOS_DATABASE": "sre"},
        console=script.Console(out, io.StringIO()),
    )

    assert status == 0
    assert out.getvalue().splitlines()[-1].startswith("110 dead letter(s) listed")
    assert seen == {
        "namespace": NAMESPACE,
        "bus credential": "your sign-in",
        "endpoint": LEDGER_ENDPOINT,
        "ledger credential": "your sign-in",
        "database": "sre",
    }
    assert opened == [
        ("receiver", "alerts", {"sub_queue": script.ServiceBusSubQueue.DEAD_LETTER}),
        ("sender", "alerts"),
        ("receiver", "session-starts", {"sub_queue": script.ServiceBusSubQueue.DEAD_LETTER}),
        ("sender", "session-starts"),
    ]
    assert client.closed

    class Message:
        message_id = None
        sequence_number = 5
        dead_letter_reason = "moved by hand: " + SECRET_WORD

        def __init__(self, body: Any) -> None:
            self.body = body

    letters = [
        script._letter(Message(body), received=True) for body in (b"{}", "{}", [b"{", b"}"], 7)
    ]
    assert [letter.body for letter in letters] == ["{}", "{}", "{}", ""]
    assert {(letter.message_id, letter.reason) for letter in letters} == {
        ("5", "a reason not printed")
    }
