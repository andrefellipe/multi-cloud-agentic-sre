"""Session starter (LC5): hands each session start on the queue to the agent runtime (W2, PD-1).

The intake puts one SessionStartRequest (contract C4) on the session-start queue
(LC4) for each incident that needs a session (BR4.2), and moves on. This function
reads that queue and, for each message:

1. reads the request. One it cannot read stays with the queue, which redrives it
   to the dead-letter queue after its third receive, where you see it (BR4.5);
2. checks the incident first (BR4.4). A session starts only for an incident that
   exists, is not terminal and has no session yet; any other request is dropped,
   logged with its reason, and its message deleted;
3. starts the session in the agent runtime (LC6), in the runtime session that
   belongs to the incident, so a repeated start reaches the same session, which
   refuses it in its first write (RD-2). The runtime answers at once and runs the
   read in the background (PD-2). The request carries the attempt number, the
   message's receive count;
4. when the runtime refuses or does not answer, counts SessionStartFailures and
   reports the message as failed. The queue shows it again after 30 seconds,
   3 receives in all, then redrives it unchanged to the dead-letter queue, where
   tools/lab/replay_dead_letters.py recognises it as a session start (BR4.5, BR6.6).

The starter writes nothing: it only reads the incident table (SD-1). Logs and
metrics follow OD-2 and OD-3: no request body is ever logged.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Final

from botocore.exceptions import BotoCoreError, ClientError
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from agents.contracts.common import NonEmptyStr
from agents.contracts.session import SessionStartRequest, runtime_session_id
from agents.contracts.settings import SkeletonSettings, require_setting
from agents.ledger.errors import StoreUnavailable
from agents.ledger.ledger import IncidentLedger, SessionStartVerdict
from agents.telemetry import Telemetry

if TYPE_CHECKING:
    from mypy_boto3_bedrock_agentcore.client import BedrockAgentCoreClient
    from mypy_boto3_bedrock_agentcore.type_defs import InvokeAgentRuntimeResponseTypeDef

__all__ = ["SessionStarter", "StartOutcome", "StarterSettings", "runtime_session_id"]

RUNTIME_QUALIFIER: Final = "DEFAULT"
ACCEPTED: Final = "accepted"
IGNORED: Final = "ignored"


class StarterSettings(BaseModel):
    """What the starter is wired to, read from its environment at start-up."""

    model_config = ConfigDict(frozen=True)

    incident_table_name: NonEmptyStr
    agent_runtime_arn: NonEmptyStr
    skeleton: SkeletonSettings = Field(default_factory=SkeletonSettings)

    @classmethod
    def from_environ(cls, environ: Mapping[str, str]) -> StarterSettings:
        """Read the settings; a missing one stops start-up with an error naming it."""
        return cls(
            incident_table_name=require_setting(environ, "INCIDENT_TABLE_NAME"),
            agent_runtime_arn=require_setting(environ, "AGENT_RUNTIME_ARN"),
            skeleton=SkeletonSettings.from_environ(environ),
        )


class StartOutcome(StrEnum):
    STARTED = "started"
    IGNORED = "ignored"
    DROPPED = "dropped"
    RETRY = "retry"


@dataclass(frozen=True)
class QueueMessage:
    """One message of the session-start queue, as the queue's event delivers it."""

    message_id: str
    body: str
    receive_count: int


def read_record(record: object) -> QueueMessage:
    """One SQS record of the event. A record without a message ID cannot be reported back."""
    if not isinstance(record, Mapping) or not isinstance(record.get("messageId"), str):
        raise ValueError("a session-start record has no message ID")
    attributes = record.get("attributes")
    count = attributes.get("ApproximateReceiveCount") if isinstance(attributes, Mapping) else None
    try:
        receive_count = max(1, int(str(count)))
    except ValueError:
        receive_count = 1
    body = record.get("body")
    return QueueMessage(record["messageId"], body if isinstance(body, str) else "", receive_count)


def _error_class(error: Exception) -> str:
    if isinstance(error, ClientError):
        return str(error.response.get("Error", {}).get("Code", "ClientError"))
    return type(error).__name__


class RuntimeAnswerError(ValueError):
    """The runtime answered, but not with a status the starter knows."""


def read_answer(answer: InvokeAgentRuntimeResponseTypeDef) -> tuple[str, str | None]:
    """The runtime's answer: its status, ``accepted`` or ``ignored``, and its reason."""
    status_code = answer.get("statusCode", 200)
    if status_code >= 300:
        raise RuntimeAnswerError(f"HTTP{status_code}")
    raw = answer["response"].read()
    try:
        document = json.loads(raw) if raw else {}
    except ValueError as error:
        raise RuntimeAnswerError("not JSON") from error
    status = document.get("status") if isinstance(document, dict) else None
    if status not in (ACCEPTED, IGNORED):
        raise RuntimeAnswerError("unknown status")
    reason = document.get("reason")
    return str(status), str(reason) if isinstance(reason, str) else None


class SessionStarter:
    """EventIntake's start path (W2): the session-start queue to the agent runtime."""

    def __init__(
        self,
        settings: StarterSettings,
        ledger: IncidentLedger,
        runtime: BedrockAgentCoreClient,
        *,
        telemetry: Telemetry | None = None,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._settings = settings
        self._ledger = ledger
        self._runtime = runtime
        self._telemetry = telemetry or Telemetry("starter")
        self._monotonic = monotonic

    def handle(self, event: object) -> dict[str, list[dict[str, str]]]:
        """Start the sessions of one batch; return the messages the queue must keep.

        The answer is the partial batch response of the queue's event source
        mapping: every message not listed is deleted.
        """
        failures: list[dict[str, str]] = []
        records = event.get("Records") if isinstance(event, Mapping) else None
        for record in records if isinstance(records, list) else []:
            message = read_record(record)
            if self.start(message) is StartOutcome.RETRY:
                failures.append({"itemIdentifier": message.message_id})
        return {"batchItemFailures": failures}

    def start(self, message: QueueMessage) -> StartOutcome:
        """Check one request's incident, then start its session (BR4.4, BR4.5)."""
        attempt = min(message.receive_count, self._settings.skeleton.session_start_attempts)
        try:
            request = SessionStartRequest.model_validate_json(message.body)
        except ValidationError:
            self._telemetry.log(
                "session start not readable; the queue keeps it",
                level="ERROR",
                outcome=StartOutcome.RETRY,
                reason="invalid_request",
                attempt=attempt,
            )
            return StartOutcome.RETRY
        try:
            verdict = self._ledger.session_start_check(request.incident_id)
        except StoreUnavailable as error:
            self._telemetry.log(
                "incident not read; the queue retries the start",
                level="ERROR",
                outcome=StartOutcome.RETRY,
                reason="store_unavailable",
                incident_id=request.incident_id,
                error_class=error.last_error,
                attempt=attempt,
            )
            return StartOutcome.RETRY
        if verdict is not SessionStartVerdict.ALLOWED:
            self._telemetry.log(
                "session start dropped: the incident needs no session",
                outcome=StartOutcome.DROPPED,
                reason=verdict.value,
                incident_id=request.incident_id,
                attempt=attempt,
            )
            return StartOutcome.DROPPED
        return self._invoke(request.model_copy(update={"attempt": attempt}))

    def _invoke(self, request: SessionStartRequest) -> StartOutcome:
        session_id = runtime_session_id(request.incident_id)
        began = self._monotonic()
        try:
            answer = self._runtime.invoke_agent_runtime(
                agentRuntimeArn=self._settings.agent_runtime_arn,
                runtimeSessionId=session_id,
                qualifier=RUNTIME_QUALIFIER,
                contentType="application/json",
                accept="application/json",
                payload=request.model_dump_json().encode("utf-8"),
            )
            status, reason = read_answer(answer)
        except (ClientError, BotoCoreError, RuntimeAnswerError) as error:
            return self._refused(request, session_id, _error_class(error), began)
        duration_ms = int((self._monotonic() - began) * 1000)
        if status == IGNORED:
            self._telemetry.log(
                "the runtime refused a second start",
                outcome=StartOutcome.IGNORED,
                reason=reason,
                incident_id=request.incident_id,
                session_id=session_id,
                duration_ms=duration_ms,
                attempt=request.attempt,
            )
            return StartOutcome.IGNORED
        self._telemetry.log(
            "session started",
            outcome=StartOutcome.STARTED,
            incident_id=request.incident_id,
            session_id=session_id,
            duration_ms=duration_ms,
            attempt=request.attempt,
        )
        return StartOutcome.STARTED

    def _refused(
        self, request: SessionStartRequest, session_id: str, error_class: str, began: float
    ) -> StartOutcome:
        """BR4.5: count the refusal, and leave the message to the queue's retry and redrive."""
        last = request.attempt >= self._settings.skeleton.session_start_attempts
        self._telemetry.count("SessionStartFailures")
        self._telemetry.log(
            "session start refused; the dead-letter queue keeps it"
            if last
            else "session start refused; the queue retries it",
            level="ERROR",
            outcome=StartOutcome.RETRY,
            reason="session_start_failed" if last else "runtime_refused",
            incident_id=request.incident_id,
            session_id=session_id,
            error_class=error_class,
            duration_ms=int((self._monotonic() - began) * 1000),
            attempt=request.attempt,
        )
        return StartOutcome.RETRY
