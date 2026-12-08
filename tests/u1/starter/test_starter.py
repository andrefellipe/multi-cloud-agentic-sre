"""Tests of the session starter (plan Steps 24 and 25).

The queue ``session-starts`` and the incident container are the in-memory fakes;
the hosted agent is a stub behind the ``SessionRuntime`` port that accepts,
ignores, refuses or times out, as scripted.
"""

import json
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

from azure.cosmos.exceptions import CosmosHttpResponseError

from agents.contracts.incident import EscalationReason, IncidentPatch, IncidentStatus
from agents.contracts.session import SessionStartRequest
from agents.starter.hosted_agent import NOT_CONNECTED, HostedAgentRuntime
from agents.starter.starter import (
    SessionRuntimeError,
    SessionStarter,
    SessionStartNotDoneError,
    StartAnswer,
    StarterSettings,
    StartOutcome,
)
from tests.u1.fakes import notifications
from tests.u1.fakes.service_bus import FakeMessage


@dataclass
class StubRuntime:
    """The hosted agent, scripted: each start takes the next answer, or raises it."""

    answers: list[StartAnswer | Exception] = field(default_factory=list)
    calls: list[tuple[SessionStartRequest, str]] = field(default_factory=list)

    def start_session(self, request: SessionStartRequest, session_id: str) -> StartAnswer:
        self.calls.append((request, session_id))
        answer = self.answers.pop(0) if self.answers else StartAnswer("accepted")
        if isinstance(answer, Exception):
            raise answer
        return answer


@dataclass
class StarterUnderTest:
    starter: SessionStarter
    runtime: StubRuntime
    sleeps: list[float]

    def function(self, message: FakeMessage) -> StartOutcome:
        """The starter app's Service Bus function, for :meth:`FakeQueue.run`."""
        return self.starter.handle(message.get_body(), delivery_count=message.delivery_count)


def make_starter(pipeline: Any, runtime: Any = None) -> StarterUnderTest:
    runtime = runtime or StubRuntime()
    sleeps: list[float] = []
    starter = SessionStarter(StarterSettings(), pipeline.ledger, runtime, sleep=sleeps.append)
    return StarterUnderTest(starter, runtime, sleeps)


def open_incident(pipeline: Any, service: str = "payment") -> str:
    """Record a critical alert through the consumer; its session start is now on the queue."""
    pipeline.deliver(
        notifications.notification(
            service=service, fired_at=pipeline.clock() - timedelta(seconds=25)
        )
    )
    (incident_id,) = [i.incident_id for i in pipeline.incidents() if i.service == service]
    return incident_id


def test_req_034_start_goes_to_the_incidents_own_session(
    azure_pipeline: Any, telemetry: Any
) -> None:
    """REQ-034, REQ-120.3: the starter hands the consumer's request to the hosted agent.

    The start goes to the session named after the incident, with the attempt
    number and the partition key (PD-1). The message completes, and the starter
    writes nothing to the incident store (SD-1).
    """
    incident_id = open_incident(azure_pipeline)
    writes = len(azure_pipeline.container.batches)
    under = make_starter(azure_pipeline)

    results = azure_pipeline.session_starts.run(under.function)

    assert results == [None]
    assert azure_pipeline.session_starts.messages == []
    ((request, session_id),) = under.runtime.calls
    assert (request.incident_id, request.service, request.attempt) == (incident_id, "payment", 1)
    assert session_id == f"sre-lab-incident-{incident_id}"
    assert len(azure_pipeline.container.batches) == writes
    assert under.sleeps == []
    started = [line for line in telemetry.logs() if line["message"] == "session started"]
    assert [(line["incident_id"], line["session_id"], line["attempt"]) for line in started] == [
        (incident_id, session_id, 1)
    ]


def test_req_034_incident_that_needs_no_session_gets_none_and_a_second_start_is_ignored(
    azure_pipeline: Any, telemetry: Any
) -> None:
    """REQ-034, REQ-141: one session per incident, whatever the queue delivers (BR4.4, BR6.6).

    A start for a missing incident, a terminal one, or one whose session already
    started is dropped and its message completed, without calling the hosted
    agent. A repeated start for an open incident reaches the same session, and
    the agent's ``ignored`` answer completes the message too.
    """
    open_id = open_incident(azure_pipeline, "payment")
    started_id = open_incident(azure_pipeline, "checkout")
    ended_id = open_incident(azure_pipeline, "cart")
    azure_pipeline.ledger.advance(
        started_id,
        IncidentStatus.INVESTIGATING,
        IncidentPatch(session_started=azure_pipeline.clock()),
        service="checkout",
    )
    azure_pipeline.ledger.advance(
        ended_id,
        IncidentStatus.ESCALATED,
        IncidentPatch(escalation_reason=EscalationReason.SESSION_ERROR),
        service="cart",
    )
    missing = SessionStartRequest.model_validate(
        {**azure_pipeline.requests()[0], "incident_id": "01JUNKNOWNINCIDENT000000000"}
    )
    azure_pipeline.session_starts.send(missing.model_dump_json())
    azure_pipeline.session_starts.send(azure_pipeline.session_starts.bodies()[0])
    under = make_starter(
        azure_pipeline,
        StubRuntime([StartAnswer("accepted"), StartAnswer("ignored", "session_already_started")]),
    )

    results = azure_pipeline.session_starts.run(under.function)

    assert results == [None] * 5
    assert azure_pipeline.session_starts.dead_letters == []
    assert [request.incident_id for request, _ in under.runtime.calls] == [open_id, open_id]
    assert len({session_id for _, session_id in under.runtime.calls}) == 1
    dropped = {
        line["incident_id"]: line["reason"]
        for line in telemetry.logs()
        if line.get("outcome") == "dropped"
    }
    assert dropped == {
        started_id: "session_already_started",
        ended_id: "incident_terminal",
        "01JUNKNOWNINCIDENT000000000": "incident_not_found",
    }
    ignored = [line for line in telemetry.logs() if line.get("outcome") == "ignored"]
    assert [line["reason"] for line in ignored] == ["session_already_started"]


def test_req_140_refused_start_is_retried_30_seconds_apart_then_dead_lettered_unchanged(
    azure_pipeline: Any, fake_clock: Any, telemetry: Any
) -> None:
    """REQ-140, REQ-140.1, REQ-034: a start the agent refuses is kept, never lost (BR4.5).

    The host abandons the message at once when the function raises, so the
    starter itself waits 30 seconds after the first and the second refusal, and
    not after the last. The third refusal leaves the request, unchanged, in the
    dead-letter sub-queue; the incident stays open, and the recovery sweep asks
    again (BR2.5). The adapter that is not connected yet refuses the same way.
    """
    incident_id = open_incident(azure_pipeline)
    (body,) = azure_pipeline.session_starts.bodies()
    under = make_starter(
        azure_pipeline,
        StubRuntime(
            [
                SessionRuntimeError("HTTP503"),
                TimeoutError("no answer in 20 s"),
                SessionRuntimeError("HTTP503"),
            ]
        ),
    )

    results = azure_pipeline.session_starts.run(under.function)

    assert [type(result) for result in results] == [SessionStartNotDoneError] * 3
    assert [result.last_delivery for result in results if result] == [False, False, True]
    assert under.sleeps == [30.0, 30.0]
    assert [request.attempt for request, _ in under.runtime.calls] == [1, 2, 3]
    assert [(m.body, m.delivery_count) for m, _ in azure_pipeline.session_starts.dead_letters] == [
        (body, 3)
    ]
    assert telemetry.metrics("SessionStartFailures", component="starter") == [1.0, 1.0, 1.0]
    refusals = [line for line in telemetry.logs() if line.get("outcome") == "retry"]
    assert [(line["reason"], line["error_class"]) for line in refusals] == [
        ("runtime_refused", "HTTP503"),
        ("runtime_refused", "TimeoutError"),
        ("session_start_failed", "HTTP503"),
    ]
    assert "no answer in 20 s" not in telemetry.raw
    (incident,) = azure_pipeline.incidents()
    assert (incident.incident_id, incident.status) == (incident_id, IncidentStatus.OPEN)

    fake_clock.advance(seconds=121)
    assert azure_pipeline.sweep.run() == {"checked": 1, "session_requested": 1}
    unconnected = make_starter(azure_pipeline, HostedAgentRuntime(None, None))
    again = azure_pipeline.session_starts.run(unconnected.function)

    assert [type(result) for result in again] == [SessionStartNotDoneError] * 3
    assert len(azure_pipeline.session_starts.dead_letters) == 2
    refused = [line for line in telemetry.logs() if line.get("error_class") == NOT_CONNECTED]
    assert len(refused) == 3


def test_req_140_unreadable_start_and_a_store_outage_stay_with_the_queue(
    azure_pipeline: Any, telemetry: Any
) -> None:
    """REQ-140, REQ-103.2: a start the starter cannot read or check is kept by the queue (BR4.5).

    A request that is not JSON, or lacks the incident's ``service``, is not
    worth waiting for: it is abandoned at once, three times, and dead-lettered.
    When the incident cannot be read, the start is retried after the pause, and
    succeeds once the store answers. No request body reaches a log.
    """
    under = make_starter(azure_pipeline)
    request = {
        "schema_version": 1,
        "incident_id": "01JCX8Z3T6Q4M2N7P5R9S1V3W5",
        "kind": "incident",
        "requested_at": "2026-12-07T10:00:00.000Z",
    }
    for body in ("not json {", json.dumps(request)):
        azure_pipeline.session_starts.send(body)

    results = azure_pipeline.session_starts.run(under.function)

    assert [type(result) for result in results] == [SessionStartNotDoneError] * 6
    assert {result.reason for result in results if result} == {"invalid_request"}
    assert under.sleeps == []
    assert under.runtime.calls == []
    assert len(azure_pipeline.session_starts.dead_letters) == 2
    unreadable = [line for line in telemetry.logs() if line.get("reason") == "invalid_request"]
    assert len(unreadable) == 6
    assert "not json" not in telemetry.raw
    assert "01JCX8Z3T6Q4M2N7P5R9S1V3W5" not in telemetry.raw

    incident_id = open_incident(azure_pipeline)
    azure_pipeline.container.failures.append(
        CosmosHttpResponseError(status_code=503, message="unavailable")
    )
    retried = azure_pipeline.session_starts.run(under.function)

    assert [type(result) for result in retried] == [SessionStartNotDoneError, type(None)]
    assert under.sleeps == [30.0]
    assert [request.incident_id for request, _ in under.runtime.calls] == [incident_id]
    unread = [line for line in telemetry.logs() if line.get("reason") == "store_unavailable"]
    assert [(line["incident_id"], line["error_class"]) for line in unread] == [
        (incident_id, "Cosmos503")
    ]
