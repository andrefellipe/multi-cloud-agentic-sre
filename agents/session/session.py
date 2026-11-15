"""AgentSession, skeleton form (W3): accept a start, then make the one read in the background.

:meth:`SkeletonSession.accept` is the agent runtime's answer to the session
starter (PD-2). It takes seconds, not the length of the session:

1. it reads the SessionStartRequest (contract C4);
2. it checks the incident (BR4.4): only an incident that exists, is not terminal
   and has no session gets one; any other request is answered ``ignored``;
3. it advances the incident from ``open`` to ``investigating`` and sets
   ``session_started``, in one write conditional on what it read (BR3.7, BR3.8,
   BR4.6, RD-2). That write is the session's start time, the one AC3.1.1
   measures. When another start won the race, the write is refused and this one
   is answered ``ignored``. When the table refuses every attempt, the call fails
   and the starter's queue retries it (BR4.5);
4. it counts SessionsStarted and AlertToSessionSeconds (REQ-120.6), hands the read
   to the background, and answers ``accepted``.

:meth:`SkeletonSession.run`, in the background, asks the investigator for the read
(W3 steps 3 to 7), then makes the end write (BR5.7): the session summary, the
tokens and steps, the ReadCheck, the status ``escalated`` with the reason that
matches the ending, and the release of the service's marker, in one write
through the ledger, which escalates only an incident that is still
``investigating``. It posts nothing to Slack (BR5.8). If that write fails after
the ledger's attempts, the incident stays ``investigating`` and the next
notification for its service releases it (BR3.10). Session and end write share
one span carrying the incident ID (BR5.10, OD-1).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Final, Protocol

from opentelemetry import trace
from pydantic import ValidationError

from agents.contracts.common import utc_now
from agents.contracts.incident import (
    EscalationReason,
    Incident,
    IncidentPatch,
    IncidentStatus,
    SessionEndReason,
    SessionSummary,
)
from agents.contracts.session import SessionKind, SessionStartRequest, runtime_session_id
from agents.investigator.skeleton import Investigation
from agents.ledger.errors import IncidentNotFoundError, StoreUnavailable, TransitionNotAllowed
from agents.ledger.ledger import IncidentLedger, SessionStartVerdict
from agents.telemetry import Telemetry

if TYPE_CHECKING:
    from datetime import datetime

ACCEPTED: Final = "accepted"
IGNORED: Final = "ignored"

ESCALATION_REASONS: Final[Mapping[SessionEndReason, EscalationReason]] = {
    SessionEndReason.READ_OK: EscalationReason.SKELETON_READ_DONE,
    SessionEndReason.READ_FAILED: EscalationReason.READ_FAILED,
    SessionEndReason.MODEL_MADE_NO_CALL: EscalationReason.MODEL_MADE_NO_CALL,
    SessionEndReason.STEP_CAP_REACHED: EscalationReason.STEP_CAP_REACHED,
    SessionEndReason.SESSION_ERROR: EscalationReason.SESSION_ERROR,
}
"""BR5.7, W3 step 7: the escalation reason of each ending."""

_TRACER: Final = trace.get_tracer("agents.session")


class Investigator(Protocol):
    """Makes the read: :class:`agents.investigator.skeleton.SkeletonInvestigator`."""

    def investigate(self, *, incident_id: str, session_id: str) -> Investigation: ...


class SessionMetrics(Protocol):
    """Where the session counts its metrics (OD-3)."""

    def count(self, metric: str, value: int = 1, *, reason: str | None = None) -> None: ...

    def seconds(self, metric: str, value: float) -> None: ...


Background = Callable[[Callable[[], None]], None]
"""Runs work after the answer has been sent; the runtime keeps the session busy until done."""


def _alert_to_session_seconds(incident: Incident) -> float | None:
    """AlertToSessionSeconds (OD-3): skipped when the start time is suspect (BR1.7)."""
    timestamps = incident.timestamps
    if timestamps.alert_fired_suspect or timestamps.session_started is None:
        return None
    return (timestamps.session_started - timestamps.alert_fired).total_seconds()


class SkeletonSession:
    """The skeleton session of the agent runtime (W3)."""

    def __init__(
        self,
        ledger: IncidentLedger,
        investigator: Investigator,
        *,
        metrics: SessionMetrics,
        background: Background,
        telemetry: Telemetry | None = None,
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        self._ledger = ledger
        self._investigator = investigator
        self._metrics = metrics
        self._background = background
        self._telemetry = telemetry or Telemetry("session")
        self._clock = clock

    def accept(self, payload: object, runtime_session: str | None) -> dict[str, str]:
        """Start a session for the request, or say why not (PD-2, BR4.4).

        ``runtime_session`` is AgentCore's session ID for the call, which is the
        incident's own (:func:`agents.contracts.session.runtime_session_id`); it
        names the session on the incident and in the logs and traces.
        """
        try:
            request = SessionStartRequest.model_validate(payload)
        except ValidationError:
            self._telemetry.log("start ignored: not a session start", outcome=IGNORED)
            return {"status": IGNORED, "reason": "invalid_request"}
        session_id = runtime_session or runtime_session_id(request.incident_id)
        if request.kind is not SessionKind.INCIDENT:
            return self._ignored(request, session_id, "kind_not_in_u1")
        verdict = self._ledger.session_start_check(request.incident_id)
        if verdict is not SessionStartVerdict.ALLOWED:
            return self._ignored(request, session_id, verdict.value)
        try:
            incident = self._ledger.advance(
                request.incident_id,
                IncidentStatus.INVESTIGATING,
                IncidentPatch(session_started=self._clock()),
            )
        except TransitionNotAllowed:
            return self._ignored(request, session_id, SessionStartVerdict.SESSION_ALREADY_STARTED)
        except IncidentNotFoundError:
            return self._ignored(request, session_id, SessionStartVerdict.INCIDENT_NOT_FOUND)
        self._metrics.count("SessionsStarted")
        latency = _alert_to_session_seconds(incident)
        if latency is not None:
            self._metrics.seconds("AlertToSessionSeconds", latency)
        self._telemetry.log(
            "session started",
            outcome="started",
            incident_id=request.incident_id,
            session_id=session_id,
            attempt=request.attempt,
        )
        self._background(lambda: self.run(request.incident_id, session_id))
        return {"status": ACCEPTED, "incident_id": request.incident_id, "session_id": session_id}

    def run(self, incident_id: str, session_id: str) -> None:
        """Make the read, then the end write (W3 steps 3 to 10). Never raises."""
        with _TRACER.start_as_current_span(
            "skeleton_session", attributes={"incident_id": incident_id, "session.id": session_id}
        ) as span:
            try:
                investigation = self._investigator.investigate(
                    incident_id=incident_id, session_id=session_id
                )
            except Exception as error:  # W3 step 7: anything unexpected is a session error.
                investigation = Investigation(
                    SessionEndReason.SESSION_ERROR, None, (), 0, 0, type(error).__name__
                )
            span.set_attribute("session.ended_reason", investigation.ended_reason.value)
            try:
                self._end(incident_id, session_id, investigation)
            except Exception as error:  # W3 step 10: the incident stays investigating.
                self._telemetry.log(
                    "end write failed unexpectedly; the incident stays investigating",
                    level="ERROR",
                    outcome="not_recorded",
                    incident_id=incident_id,
                    session_id=session_id,
                    error_class=type(error).__name__,
                )

    def _end(self, incident_id: str, session_id: str, investigation: Investigation) -> None:
        """BR5.7: one write records the ending and escalates the incident to you."""
        reason = investigation.ended_reason
        summary = SessionSummary(
            session_id=session_id,
            ended_reason=reason,
            ended_at=self._clock(),
            tool_calls=investigation.tool_calls,
        )
        patch = IncidentPatch(
            escalation_reason=ESCALATION_REASONS[reason],
            last_session=summary,
            read_check=investigation.read_check,
            tokens_used=investigation.tokens_used,
            steps_used=investigation.steps_used,
        )
        self._metrics.count("SessionsEnded", reason=reason.value)
        try:
            self._ledger.advance(incident_id, IncidentStatus.ESCALATED, patch)
        except TransitionNotAllowed as error:
            self._telemetry.log(
                "end write refused: the incident had already left investigating",
                level="WARNING",
                outcome="not_recorded",
                reason=reason.value,
                incident_id=incident_id,
                session_id=session_id,
                error_class=f"{type(error).__name__}:{error.from_status}",
            )
            return
        except (StoreUnavailable, IncidentNotFoundError) as error:
            self._telemetry.log(
                "end write failed: the incident stays investigating until it is released",
                level="ERROR",
                outcome="not_recorded",
                reason=reason.value,
                incident_id=incident_id,
                session_id=session_id,
                error_class=type(error).__name__,
            )
            return
        self._telemetry.log(
            "session ended; the incident is escalated",
            level="INFO" if reason is SessionEndReason.READ_OK else "WARNING",
            outcome=reason.value,
            reason=ESCALATION_REASONS[reason].value,
            incident_id=incident_id,
            session_id=session_id,
            error_class=investigation.error_class,
        )

    def _ignored(
        self, request: SessionStartRequest, session_id: str, reason: str
    ) -> dict[str, str]:
        self._telemetry.log(
            "start ignored",
            outcome=IGNORED,
            reason=reason,
            incident_id=request.incident_id,
            session_id=session_id,
            attempt=request.attempt,
        )
        return {"status": IGNORED, "reason": reason}
