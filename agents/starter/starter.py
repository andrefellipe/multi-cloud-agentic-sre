"""Session starter (LC5): hands each session start on the queue to the hosted agent (W2, PD-1).

The intake consumer and the recovery sweep put one SessionStartRequest (contract
C4) on the queue ``session-starts`` (LC4) for each incident that needs a session
(BR4.2), and move on. This function reads that queue and, for each message:

1. reads the request. One it cannot read, or one without the incident's
   ``service``, stays with the queue, which dead-letters it at its maximum
   delivery count, where you see it (BR4.5);
2. checks the incident first (BR4.4). A session starts only for an incident that
   exists, is not terminal and has no session yet; any other request is dropped,
   logged with its reason, and its message completed;
3. starts the session through the :class:`SessionRuntime` port, in the session
   that belongs to the incident, so a repeated start reaches the same session,
   which refuses it in its first write (RD-2). The runtime answers at once and
   runs the read in the background (PD-2). The request carries the attempt
   number, the message's delivery count;
4. when the runtime refuses or does not answer, counts SessionStartFailures and
   raises, so the host abandons the message. Service Bus delivers it again, 3
   deliveries in all, then moves it unchanged to the queue's dead-letter
   sub-queue (BR4.5, BR6.6); the recovery sweep asks again for an incident that
   is still open (BR2.5).

Spacing the attempts. An abandoned message is available again at once, so the
queue alone would spend the three attempts within seconds, not within the
``session_start_deadline_seconds`` (120) that BR4.5 and SC-3 intend, and a
hosted agent that needs a moment would be given none. Azure Functions has no
retry policy for the Service Bus trigger, so the starter itself waits
``retry_delay_seconds`` (30) after a refusal, before it raises; it does not wait
after the last delivery. The host renews the message's lock while the function
runs.

The starter writes nothing: it only reads the incident store (SD-1). Logs and
metrics follow OD-2 and OD-3: no request body is ever logged.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Final, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from agents.contracts.session import SessionStartRequest, runtime_session_id
from agents.contracts.settings import SettingsError, SkeletonSettings
from agents.ledger.errors import StoreUnavailable
from agents.ledger.ledger import IncidentLedger, SessionStartVerdict
from agents.telemetry import Telemetry

__all__ = [
    "SessionRuntime",
    "SessionRuntimeError",
    "SessionStartNotDoneError",
    "SessionStarter",
    "StartAnswer",
    "StartOutcome",
    "StarterSettings",
    "runtime_session_id",
]

ACCEPTED: Final = "accepted"
IGNORED: Final = "ignored"
DEFAULT_RETRY_DELAY_SECONDS: Final = 30.0
"""SC-3: the three attempts are about 30 seconds apart, inside the 120-second deadline."""
RETRY_DELAY_SETTING: Final = "SESSION_START_RETRY_DELAY_SECONDS"


class StarterSettings(BaseModel):
    """What the starter is wired to, read from its environment at start-up."""

    model_config = ConfigDict(frozen=True)

    retry_delay_seconds: float = Field(default=DEFAULT_RETRY_DELAY_SECONDS, ge=0, le=60)
    skeleton: SkeletonSettings = Field(default_factory=SkeletonSettings)

    @classmethod
    def from_environ(cls, environ: Mapping[str, str]) -> StarterSettings:
        """Read ``SESSION_START_RETRY_DELAY_SECONDS`` (optional) and the ``SRE_*`` settings."""
        values: dict[str, object] = {"skeleton": SkeletonSettings.from_environ(environ)}
        if environ.get(RETRY_DELAY_SETTING, "").strip():
            values["retry_delay_seconds"] = environ[RETRY_DELAY_SETTING].strip()
        try:
            return cls.model_validate(values)
        except ValidationError as error:
            raise SettingsError(f"{RETRY_DELAY_SETTING} must be between 0 and 60") from error


class StartOutcome(StrEnum):
    STARTED = "started"
    IGNORED = "ignored"
    DROPPED = "dropped"
    RETRY = "retry"


@dataclass(frozen=True)
class StartAnswer:
    """The runtime's answer to a start: it took it, or the session already runs."""

    status: Literal["accepted", "ignored"]
    reason: str | None = None


class SessionRuntimeError(Exception):
    """The runtime refused the start or did not answer in time (RD-3: 20 seconds).

    ``error_class`` is a code or a class name, safe to log.
    """

    def __init__(self, error_class: str) -> None:
        super().__init__(error_class)
        self.error_class = error_class


class SessionRuntime(Protocol):
    """The port to the hosted agent (LC6): start one incident's session.

    :mod:`agents.starter.hosted_agent` holds the adapter.
    """

    def start_session(self, request: SessionStartRequest, session_id: str) -> StartAnswer:
        """Start the session, or raise SessionRuntimeError."""
        ...


class SessionStartNotDoneError(Exception):
    """The start was not done, so the host must abandon the message (BR4.5)."""

    def __init__(self, reason: str, *, last_delivery: bool) -> None:
        super().__init__(f"session start not done: {reason}")
        self.reason = reason
        self.last_delivery = last_delivery


class SessionStarter:
    """EventIntake's start path (W2): the session-start queue to the hosted agent."""

    def __init__(
        self,
        settings: StarterSettings,
        ledger: IncidentLedger,
        runtime: SessionRuntime,
        *,
        telemetry: Telemetry | None = None,
        monotonic: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._settings = settings
        self._ledger = ledger
        self._runtime = runtime
        self._telemetry = telemetry or Telemetry("starter")
        self._monotonic = monotonic
        self._sleep = sleep

    def handle(self, body: bytes | str, *, delivery_count: int = 1) -> StartOutcome:
        """Start the session of one message, and return what was done.

        Raises SessionStartNotDoneError when the queue must keep the message; a
        refused start first waits ``retry_delay_seconds``, unless this was the
        last delivery.
        """
        attempts = self._settings.skeleton.session_start_attempts
        attempt = min(max(delivery_count, 1), attempts)
        last = delivery_count >= attempts
        outcome, reason, wait = self._start(body, attempt, last)
        if outcome is not StartOutcome.RETRY:
            return outcome
        if wait and not last and self._settings.retry_delay_seconds > 0:
            self._sleep(self._settings.retry_delay_seconds)
        raise SessionStartNotDoneError(reason, last_delivery=last)

    def _start(self, body: bytes | str, attempt: int, last: bool) -> tuple[StartOutcome, str, bool]:
        """One attempt: the outcome, its reason, and whether a retry is worth waiting for."""
        try:
            text = body.decode("utf-8") if isinstance(body, bytes) else body
            request = SessionStartRequest.model_validate_json(text)
            service = request.service
            if service is None:
                raise ValueError("the request has no service")
        except (ValidationError, UnicodeDecodeError, ValueError):
            self._telemetry.log(
                "session start not readable; the queue keeps it",
                level="ERROR",
                outcome=StartOutcome.RETRY,
                reason="invalid_request",
                attempt=attempt,
            )
            return StartOutcome.RETRY, "invalid_request", False
        try:
            verdict = self._ledger.session_start_check(request.incident_id, service)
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
            return StartOutcome.RETRY, "store_unavailable", True
        if verdict is not SessionStartVerdict.ALLOWED:
            self._telemetry.log(
                "session start dropped: the incident needs no session",
                outcome=StartOutcome.DROPPED,
                reason=verdict.value,
                incident_id=request.incident_id,
                attempt=attempt,
            )
            return StartOutcome.DROPPED, verdict.value, False
        return self._invoke(request.model_copy(update={"attempt": attempt}), last)

    def _invoke(self, request: SessionStartRequest, last: bool) -> tuple[StartOutcome, str, bool]:
        session_id = runtime_session_id(request.incident_id)
        began = self._monotonic()
        try:
            answer = self._runtime.start_session(request, session_id)
        except SessionRuntimeError as error:
            return self._refused(request, session_id, error.error_class, began, last)
        except Exception as error:  # an adapter fault is a refused start, never a lost one
            return self._refused(request, session_id, type(error).__name__, began, last)
        duration_ms = int((self._monotonic() - began) * 1000)
        if answer.status == IGNORED:
            self._telemetry.log(
                "the runtime refused a second start",
                outcome=StartOutcome.IGNORED,
                reason=answer.reason,
                incident_id=request.incident_id,
                session_id=session_id,
                duration_ms=duration_ms,
                attempt=request.attempt,
            )
            return StartOutcome.IGNORED, IGNORED, False
        self._telemetry.log(
            "session started",
            outcome=StartOutcome.STARTED,
            incident_id=request.incident_id,
            session_id=session_id,
            duration_ms=duration_ms,
            attempt=request.attempt,
        )
        return StartOutcome.STARTED, ACCEPTED, False

    def _refused(
        self,
        request: SessionStartRequest,
        session_id: str,
        error_class: str,
        began: float,
        last: bool,
    ) -> tuple[StartOutcome, str, bool]:
        """BR4.5: count the refusal, and leave the message to the queue's redelivery."""
        reason = "session_start_failed" if last else "runtime_refused"
        self._telemetry.count("SessionStartFailures")
        self._telemetry.log(
            "session start refused; the dead-letter sub-queue keeps it"
            if last
            else "session start refused; the queue retries it",
            level="ERROR",
            outcome=StartOutcome.RETRY,
            reason=reason,
            incident_id=request.incident_id,
            session_id=session_id,
            error_class=error_class,
            duration_ms=int((self._monotonic() - began) * 1000),
            attempt=request.attempt,
        )
        return StartOutcome.RETRY, reason, True
