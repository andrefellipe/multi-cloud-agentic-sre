"""Tests of the session starter (plan Step 33): agents/starter/.

The incident table and both queues are moto, the agent runtime is FakeRuntime
(conftest.py). Each test checks what the starter leaves behind: the runtime's
calls, the queue's messages, the logs and the metrics.
"""

import json
from collections.abc import Callable
from typing import Any

import boto3
import pytest

from agents.contracts.incident import IncidentPatch, IncidentStatus
from agents.contracts.settings import SettingsError
from agents.starter.handler import build_starter
from agents.starter.starter import runtime_session_id
from tools.lab import replay_dead_letters

LAB_TOPIC_ARN = "arn:aws:sns:us-east-1:123456789012:sre-lab-alerts"
ALLOWED_LOG_FIELDS = {
    "level",
    "location",
    "message",
    "timestamp",
    "service",
    "component",
    "incident_id",
    "key_prefix",
    "session_id",
    "outcome",
    "reason",
    "error_class",
    "duration_ms",
    "attempt",
}


def starter_logs(telemetry: Any) -> list[dict[str, Any]]:
    return [line for line in telemetry.logs() if line.get("component") == "starter"]


def test_req_034_start_goes_to_the_incidents_own_runtime_session(
    pipeline: Any,
    open_incident: Callable[..., Any],
    make_starter: Callable[..., Any],
    enqueue: Callable[..., None],
    receive: Callable[..., Any],
    runtime_arn: str,
    telemetry: Any,
) -> None:
    """REQ-034, REQ-120.3: the starter hands the intake's request to the agent runtime.

    The request goes to the incident's own runtime session, so a repeated start
    reaches the same session; it carries attempt 1, the message's first receive.
    The message is deleted, and the logs hold only OD-2's fields, no request body.
    """
    incident = open_incident()
    enqueue(incident.request)
    under = make_starter()

    answer = under.starter.handle(receive())

    assert answer == {"batchItemFailures": []}
    (start,) = under.runtime.starts
    assert start["agentRuntimeArn"] == runtime_arn
    assert start["runtimeSessionId"] == runtime_session_id(incident.incident_id)
    assert len(start["runtimeSessionId"]) >= 33
    assert start["qualifier"] == "DEFAULT"
    assert under.runtime.payloads() == [
        json.loads(incident.request.model_copy(update={"attempt": 1}).model_dump_json())
    ]
    (log,) = [line for line in starter_logs(telemetry) if line["message"] == "session started"]
    assert (log["outcome"], log["incident_id"], log["attempt"]) == (
        "started",
        incident.incident_id,
        1,
    )
    assert all(set(line) <= ALLOWED_LOG_FIELDS for line in telemetry.logs())
    assert incident.service not in telemetry.raw
    assert telemetry.metrics("SessionStartFailures") == []
    assert pipeline.session_starts() == []


def test_req_034_a_second_start_for_one_incident_is_ignored(
    pipeline: Any,
    open_incident: Callable[..., Any],
    make_starter: Callable[..., Any],
    enqueue: Callable[..., None],
    receive: Callable[..., Any],
    fake_clock: Any,
    telemetry: Any,
) -> None:
    """REQ-034, BR4.4: an incident gets at most one session.

    Once its session has started, a start for it is dropped without calling the
    runtime. When two starts race, the runtime refuses the second ("ignored"),
    and the starter leaves it at that: no retry, and the message is deleted.
    """
    started = open_incident("payment")
    racing = open_incident("checkout", fingerprint="b1c2d3e4f5a60718")
    under = make_starter()
    under.ledger.advance(
        started.incident_id,
        IncidentStatus.INVESTIGATING,
        IncidentPatch(session_started=fake_clock.now()),
    )
    enqueue(started.request)

    assert under.starter.handle(receive()) == {"batchItemFailures": []}
    assert under.runtime.starts == []
    (dropped,) = [line for line in starter_logs(telemetry) if line.get("outcome") == "dropped"]
    assert (dropped["incident_id"], dropped["reason"]) == (
        started.incident_id,
        "session_already_started",
    )

    under.runtime.answer = {"status": "ignored", "reason": "session_already_started"}
    enqueue(racing.request)

    assert under.starter.handle(receive()) == {"batchItemFailures": []}
    assert [start["runtimeSessionId"] for start in under.runtime.starts] == [
        runtime_session_id(racing.incident_id)
    ]
    (ignored,) = [line for line in starter_logs(telemetry) if line.get("outcome") == "ignored"]
    assert ignored["reason"] == "session_already_started"
    assert pipeline.session_starts() == []


def test_req_034_terminal_or_missing_incident_gets_no_session(
    pipeline: Any,
    open_incident: Callable[..., Any],
    make_starter: Callable[..., Any],
    enqueue: Callable[..., None],
    receive: Callable[..., Any],
    fake_clock: Any,
    telemetry: Any,
) -> None:
    """REQ-034, BR4.4, BR3.6: a start for a finished or unknown incident is dropped.

    An escalated incident is terminal, and an incident that does not exist has
    nothing to investigate: neither reaches the runtime, and both messages are
    deleted, each logged with its reason.
    """
    finished = open_incident()
    under = make_starter()
    under.ledger.advance(
        finished.incident_id,
        IncidentStatus.INVESTIGATING,
        IncidentPatch(session_started=fake_clock.now()),
    )
    under.ledger.advance(finished.incident_id, IncidentStatus.ESCALATED)
    enqueue(finished.request)
    enqueue(finished.request.model_copy(update={"incident_id": "01JZZZZZZZZZZZZZZZZZZZZZZZ"}))

    assert under.starter.handle(receive()) == {"batchItemFailures": []}

    assert under.runtime.starts == []
    reasons = sorted(
        line["reason"] for line in starter_logs(telemetry) if line.get("outcome") == "dropped"
    )
    assert reasons == ["incident_not_found", "incident_terminal"]
    assert pipeline.session_starts() == []


def test_req_140_refused_start_is_left_to_the_queue_and_counted(
    pipeline: Any,
    open_incident: Callable[..., Any],
    make_starter: Callable[..., Any],
    refusing_runtime: Callable[[str], Any],
    enqueue: Callable[..., None],
    receive: Callable[..., Any],
    telemetry: Any,
) -> None:
    """REQ-140.1, BR4.5: a start the runtime refuses is retried by the queue, not lost.

    The message is reported back as failed, so the queue shows it again; the
    refusal counts one SessionStartFailures and logs its error class and attempt.
    A message that is not a session start is kept the same way, never dropped.
    """
    incident = open_incident()
    enqueue(incident.request)
    pipeline.sqs.send_message(QueueUrl=pipeline.session_start_queue_url, MessageBody="{not json")
    under = make_starter(refusing_runtime("ThrottlingException"))

    event = receive()
    answer = under.starter.handle(event)

    assert sorted(f["itemIdentifier"] for f in answer["batchItemFailures"]) == sorted(
        record["messageId"] for record in event["Records"]
    )
    assert len(under.runtime.starts) == 1
    assert telemetry.metrics("SessionStartFailures", component="starter") == [1.0]
    (refused,) = [
        line for line in starter_logs(telemetry) if line.get("reason") == "runtime_refused"
    ]
    assert (refused["error_class"], refused["attempt"], refused["incident_id"]) == (
        "ThrottlingException",
        1,
        incident.incident_id,
    )
    assert [line for line in starter_logs(telemetry) if line.get("reason") == "invalid_request"]


def test_req_140_third_refusal_redrives_the_unchanged_start_as_a_replayable_item(
    pipeline: Any,
    open_incident: Callable[..., Any],
    make_starter: Callable[..., Any],
    refusing_runtime: Callable[[str], Any],
    enqueue: Callable[..., None],
    receive: Callable[..., Any],
    telemetry: Any,
) -> None:
    """REQ-140.1, BR4.5, BR6.6: after 3 refused receives the start is in the dead-letter queue.

    The queue redrives the message unchanged, and the replay tool recognises it
    as a session start for its incident. The third refusal says so in its log.
    """
    incident = open_incident()
    enqueue(incident.request)
    under = make_starter(refusing_runtime("ServiceQuotaExceededException"))

    for _ in range(3):
        event = receive()
        assert len(event["Records"]) == 1
        assert under.starter.handle(event)["batchItemFailures"]
        pipeline.sqs.change_message_visibility(
            QueueUrl=pipeline.session_start_queue_url,
            ReceiptHandle=event["Records"][0]["receiptHandle"],
            VisibilityTimeout=0,
        )

    assert receive() == {"Records": []}
    (redriven,) = pipeline.drain(pipeline.dead_letter_queue_url)
    assert redriven == json.loads(incident.request.model_dump_json())
    plan = replay_dead_letters.recognise(json.dumps(redriven), LAB_TOPIC_ARN)
    assert plan.shape is replay_dead_letters.Shape.SESSION_START
    assert plan.session_start is not None
    assert plan.session_start.incident_id == incident.incident_id
    assert [start["payload"] for start in under.runtime.starts] == [
        incident.request.model_copy(update={"attempt": n}).model_dump_json().encode()
        for n in (1, 2, 3)
    ]
    last = starter_logs(telemetry)[-1]
    assert (last["reason"], last["attempt"]) == ("session_start_failed", 3)


def test_req_141_replayed_start_reaches_the_runtime_once(
    pipeline: Any,
    open_incident: Callable[..., Any],
    make_starter: Callable[..., Any],
    enqueue: Callable[..., None],
    receive: Callable[..., Any],
    capsys: pytest.CaptureFixture[str],
) -> None:
    """REQ-141.1, BR6.6: a dead-lettered start, replayed, starts its session once.

    The replay tool puts the start back on the session-start queue, and the
    starter hands it to the runtime. A second replay finds nothing to do.
    """
    incident = open_incident()
    enqueue(incident.request, pipeline.dead_letter_queue_url)
    under = make_starter()
    target = replay_dead_letters.Target(
        dead_letter_queue_url=pipeline.dead_letter_queue_url,
        session_start_queue_url=pipeline.session_start_queue_url,
        lab_topic_arn=LAB_TOPIC_ARN,
    )

    def replay() -> int:
        return replay_dead_letters.Replayer(
            replay_dead_letters.Settings(),
            pipeline.sqs,
            under.ledger,
            lambda _: replay_dead_letters.Delivery(False, "not used"),
            target,
            replay_dead_letters.Console(),
        ).run()

    assert replay() == 0
    assert under.starter.handle(receive()) == {"batchItemFailures": []}
    assert replay() == 0

    assert [start["runtimeSessionId"] for start in under.runtime.starts] == [
        runtime_session_id(incident.incident_id)
    ]
    out = capsys.readouterr().out
    assert "session start: incident " in out
    assert "sent back to the session-start queue" in out
    assert out.strip().endswith("0 item(s) read; 0 replayed or dropped; 0 left in the queue.")


def test_req_034_handler_builds_the_starter_from_its_environment(
    pipeline: Any, runtime_arn: str
) -> None:
    """REQ-034: the function is wired from its environment, and a missing setting is named.

    As for every component, start-up stops with an error that names the missing
    variable; a queue record without a message ID fails the whole batch rather
    than vanish.
    """
    environ = {"INCIDENT_TABLE_NAME": pipeline.table_name, "AGENT_RUNTIME_ARN": runtime_arn}

    starter = build_starter(environ, session=boto3.Session(region_name="us-east-1"))

    assert starter.handle({"Records": []}) == {"batchItemFailures": []}
    with pytest.raises(SettingsError, match="AGENT_RUNTIME_ARN"):
        build_starter({"INCIDENT_TABLE_NAME": pipeline.table_name})
    with pytest.raises(ValueError, match="no message ID"):
        starter.handle({"Records": [{"body": "{}"}]})
