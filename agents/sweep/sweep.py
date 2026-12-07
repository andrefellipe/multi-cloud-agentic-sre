"""The recovery sweep (LC20): frees stuck incidents and retries their session starts (BR2.5).

Azure Monitor sends a firing alert once and does not repeat it, so nothing else
may ever touch an incident whose session never started or died. Every
``recovery_sweep_minutes`` (5) the sweep reads every incident that is open or
investigating and runs the ledger's recovery checks on each:

- a stale incident (BR3.10) is escalated with ``session_lost`` and its service's
  marker freed, so the next alert opens a new incident;
- an open incident at a session severity, with no session started and no request
  in the last ``session_start_deadline_seconds``, gets a new request, which the
  sweep puts on the queue ``session-starts`` (BR4.2, BR4.5);
- anything else is left alone.

The sweep writes only through the ledger. One incident that fails is logged and
counted, and the others go on; a failed hand-off is asked again by the next run
after the window. A sweep that cannot list the incidents raises, so the failed
run is visible, and the next run starts from nothing: the sweep keeps no state.

It must never overlap itself: the timer trigger starts no run while the previous
one is still going, and the app has at most one instance (SC-1).
"""

from __future__ import annotations

from collections import Counter

from agents.ledger.errors import StoreUnavailable
from agents.ledger.ledger import IncidentLedger, RecoveryOutcome
from agents.ports import QueueSender, QueueSendError
from agents.telemetry import Telemetry


class RecoverySweep:
    """One pass over the open and investigating incidents."""

    def __init__(
        self,
        ledger: IncidentLedger,
        session_starts: QueueSender,
        *,
        telemetry: Telemetry | None = None,
    ) -> None:
        self._ledger = ledger
        self._session_starts = session_starts
        self._telemetry = telemetry or Telemetry("sweep")

    def run(self) -> dict[str, int]:
        """Run the recovery checks once, and return what was done.

        Raises StoreUnavailable when the incidents cannot be listed.
        """
        counts: Counter[str] = Counter()
        try:
            incidents = self._ledger.active_incidents()
        except StoreUnavailable as error:
            self._telemetry.count("SweepErrors")
            self._telemetry.log(
                "sweep not run: the incidents could not be listed",
                level="ERROR",
                outcome="failed",
                reason="store_unavailable",
                error_class=error.last_error,
            )
            raise
        for incident in incidents:
            counts["checked"] += 1
            try:
                counts[self._recover(incident.incident_id, incident.service)] += 1
            except Exception as error:  # one incident never stops the others
                counts["failed"] += 1
                failure = error.last_error if isinstance(error, StoreUnavailable) else None
                self._telemetry.count("SweepErrors")
                self._telemetry.log(
                    "incident not checked; the next sweep tries again",
                    level="ERROR",
                    outcome="failed",
                    reason="store_unavailable" if failure else "unexpected_error",
                    incident_id=incident.incident_id,
                    error_class=failure or type(error).__name__,
                )
        self._telemetry.log("sweep done", outcome="done", attempt=counts["checked"])
        return dict(sorted(counts.items()))

    def _recover(self, incident_id: str, service: str) -> str:
        recovery = self._ledger.recover(incident_id, service)
        if recovery.outcome is RecoveryOutcome.RELEASED:
            self._telemetry.count("StaleSessionsReleased")
            self._telemetry.log(
                "stale session released",
                level="WARNING",
                outcome="escalated",
                reason="session_lost",
                incident_id=incident_id,
            )
        if recovery.session_start is None:
            return recovery.outcome.value
        try:
            self._session_starts.send(recovery.session_start.model_dump_json())
        except QueueSendError as error:
            self._telemetry.count("SessionStartFailures")
            self._telemetry.log(
                "session start not handed off; the next sweep asks again",
                level="ERROR",
                outcome="failed",
                reason="session_start_failed",
                incident_id=incident_id,
                error_class=error.error_class,
            )
            return "session_starts_failed"
        self._telemetry.log(
            "session start handed off", outcome="session_requested", incident_id=incident_id
        )
        return recovery.outcome.value
