"""One run of the stop job: read, decide, stop, record, tell (LRD-1, LRD-2, LRD-8; LPD-5).

**Reads (LRD-1, REQ-131.10).** Fresh each run, in BR3.1's order, and no further
than the answer needs:

1. the newest run record that carries the job's state, then the resource-group
   list: none of the three lab groups means ``lab-absent``;
2. the lease document: a fresh mark means ``in-progress``, and the lab is not read;
3. the lab: the cluster's and the host's power states, and the resources of each
   lab group that exists;
4. the ledger's count of open sessions, only when something runs.

A read that fails ends the reading, and the run records ``failed`` with that
read's code and asks for no stop (LRD-8). No read starts after the decision
deadline, 2 minutes from the start, and a run that reaches it undecided records
``decision-timeout`` (LPD-5).

**The stop (LRD-2, REQ-131.3).** The lease is read again just before: if its
ETag changed, a command wrote it, and the run decides again with the new one.
The cluster is asked to stop when it is ``Running``, then the host to deallocate
unless it already is, without waiting between them; a refusal on one does not
skip the other, and a 409 counts as asked. Then both power states are read every
30 seconds until neither runs, or until one minute before the run's deadline,
25 minutes from the start. That last minute is kept for the record.

**The end (LRD-8, BR3.7).** One record per run, then the event, then, when the
decision was ``failed`` or the record could not be written, a
:class:`LabStopRunFailedError` that carries only the code.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Final, Protocol

from agents.contracts.common import utc_now
from agents.contracts.lab_operations import JobSettings
from agents.labstop.client import (
    AbsentError,
    DeadlineReachedError,
    LabStopClient,
    StopAnswer,
)
from agents.labstop.decision import (
    Carried,
    Decided,
    Facts,
    IncompleteFactsError,
    carry,
    decide,
    mark_is_fresh,
    still_billing,
)
from agents.labstop.model import (
    RECORD_WRITE_FAILED,
    CarriedState,
    ComputeKind,
    ComputeResource,
    Decision,
    EventError,
    LabReading,
    LabResource,
    LabState,
    LeaseDocument,
    RecordError,
    RunRecord,
)
from agents.telemetry import Telemetry

LEASE_RE_READS: Final = 3
"""How many times the lease may change under a run before it gives up (LSC-2)."""
RECORD_MINUTE_SECONDS: Final = 60
"""The run's last minute, kept for writing its record (LPD-5)."""


class Clock(Protocol):
    """The run's clocks: the time of day, a monotonic clock for its deadlines, and sleep."""

    def now(self) -> datetime: ...

    def monotonic(self) -> float: ...

    def sleep(self, seconds: float) -> None: ...


class SystemClock:
    """The real clocks."""

    def now(self) -> datetime:
        return utc_now()

    def monotonic(self) -> float:
        return time.monotonic()

    def sleep(self, seconds: float) -> None:
        time.sleep(seconds)


class LabStopRunFailedError(Exception):
    """The run failed, or could not write its record: the code, and nothing of what caused it."""

    def __init__(self, code: EventError) -> None:
        super().__init__(code)
        self.code: EventError = code


@dataclass(frozen=True)
class Outcome:
    """What a run did: its record, and whether the record reached the container."""

    record: RunRecord
    record_written: bool

    @property
    def event_error(self) -> EventError | None:
        """The event's ``errorCode``: ``record-write-failed`` above any other (LRD-8)."""
        return RECORD_WRITE_FAILED if not self.record_written else self.record.error


@dataclass(frozen=True)
class _Deadlines:
    start: datetime
    started: float
    decision: float
    run: float

    @property
    def confirm(self) -> float:
        return self.run - RECORD_MINUTE_SECONDS


@dataclass(frozen=True)
class _PowerRead:
    """One read while confirming: whether Azure answered, and the resource, None when gone."""

    answered: bool
    resource: ComputeResource | None


@dataclass(frozen=True)
class _Stop:
    """What the stop did: the lab as last read, what it stopped, and its error if it failed."""

    lab: LabReading
    stopped: tuple[str, ...]
    error: RecordError | None


class LabStopRun:
    """The stop job's run, on a client, the settings, a clock and the job's telemetry."""

    def __init__(
        self,
        client: LabStopClient,
        settings: JobSettings,
        *,
        stale_session_minutes: int,
        telemetry: Telemetry,
        clock: Clock | None = None,
    ) -> None:
        self._client = client
        self._settings = settings
        self._stale_session = timedelta(minutes=stale_session_minutes)
        self._stale_mark = timedelta(minutes=settings.mark.stale_after_minutes)
        self._telemetry = telemetry
        self._clock: Clock = clock or SystemClock()

    def run(self) -> Outcome:
        """Run once: read, decide, stop when the table says so, record and tell.

        Raises :class:`LabStopRunFailedError` after the record and the event when
        the decision is ``failed`` or the record could not be written.
        """
        deadlines = self._deadlines()
        carried, facts = self._read(deadlines)
        decided = decide(facts, self._clock.now(), self._stale_mark)
        if decided.verdict != "failed" and self._clock.monotonic() > deadlines.decision:
            facts = replace(facts, failed="decision-timeout")
            decided = decide(facts, self._clock.now(), self._stale_mark)
        if decided.verdict == "stop":
            facts, decided = self._decide_again_if_the_lease_changed(facts, decided, deadlines)
        stop: _Stop | None = None
        decision: Decision
        if decided.verdict == "stop":
            stop = self._stop(facts.lab, deadlines)
            decision = "failed" if stop.error else "stopped"
        else:
            decision = decided.verdict
        record = self._record(deadlines, carried, facts, decided, decision, stop)
        outcome = Outcome(record, self._write(record, deadlines))
        self._tell(outcome)
        if outcome.event_error is not None:
            raise LabStopRunFailedError(outcome.event_error)
        return outcome

    def _deadlines(self) -> _Deadlines:
        job = self._settings.job
        started = self._clock.monotonic()
        return _Deadlines(
            start=self._clock.now(),
            started=started,
            decision=started + job.decision_minutes * 60,
            run=started + job.run_minutes * 60,
        )

    def _read(self, deadlines: _Deadlines) -> tuple[Carried | None, Facts]:
        """LRD-1's reads, in order, stopping as soon as the answer is known."""
        client, deadline = self._client, deadlines.decision
        newest, failed = self._attempt(
            lambda: client.read_newest_run_record(deadline=deadline), "records-unreadable"
        )
        if failed:
            return None, Facts(None, failed=failed)
        carried = carry(newest, deadlines.start, self._settings.job.nightly_time)
        facts = Facts(carried.state)
        groups, failed = self._attempt(
            lambda: client.list_groups(deadline=deadline), "lab-unreadable"
        )
        if failed or groups is None:
            return carried, replace(facts, failed=failed or "lab-unreadable")
        present = tuple(
            name for name in self._settings.lab.groups.names() if name.casefold() in groups
        )
        facts = replace(facts, lab_exists=bool(present))
        if not present:
            return carried, facts
        lease, failed = self._attempt(
            lambda: client.read_lease(deadline=deadline), "lease-unreadable"
        )
        facts = replace(facts, lease_read=failed is None, lease=lease, failed=failed)
        if failed or mark_is_fresh(lease, self._clock.now(), self._stale_mark):
            return carried, facts
        lab, failed = self._attempt(lambda: self._read_lab(present, deadline), "lab-unreadable")
        facts = replace(facts, lab=lab, failed=failed)
        if failed or lab is None or not lab.runs:
            return carried, facts
        since = self._clock.now() - self._stale_session
        sessions, failed = self._attempt(
            lambda: client.count_open_sessions(since=since, deadline=deadline), "ledger-unreadable"
        )
        return carried, replace(facts, open_sessions=sessions, failed=failed)

    def _read_lab(self, present: tuple[str, ...], deadline: float) -> LabReading:
        env = self._settings.lab.groups.env
        has_env = env in present
        cluster = self._client.read_cluster(deadline=deadline) if has_env else None
        host = self._client.read_host(deadline=deadline) if has_env else None
        resources: list[LabResource] = []
        for group in present:
            try:
                resources.extend(self._client.list_group_resources(group, deadline=deadline))
            except AbsentError:
                continue
        return LabReading(cluster, host, tuple(resources))

    def _attempt[T](
        self, read: Callable[[], T], code: RecordError
    ) -> tuple[T | None, RecordError | None]:
        """One read: its value, or the run's code for it. A read cut by the decision deadline
        is ``decision-timeout``; anything else that goes wrong is the read's own code."""
        try:
            return read(), None
        except DeadlineReachedError:
            return None, "decision-timeout"
        except Exception:
            return None, code

    def _decide_again_if_the_lease_changed(
        self, facts: Facts, decided: Decided, deadlines: _Deadlines
    ) -> tuple[Facts, Decided]:
        """LRD-2's first step: read the lease again, and decide again while it keeps changing."""
        for _ in range(LEASE_RE_READS):
            lease, failed = self._attempt(
                lambda: self._client.read_lease(deadline=deadlines.decision), "lease-unreadable"
            )
            if failed:
                facts = replace(facts, failed=failed)
                return facts, decide(facts, self._clock.now(), self._stale_mark)
            if _etag(lease) == _etag(facts.lease):
                return facts, decided
            facts = replace(facts, lease=lease)
            decided = decide(facts, self._clock.now(), self._stale_mark)
            if decided.verdict != "stop":
                return facts, decided
        facts = replace(facts, failed="lease-unreadable")
        return facts, decide(facts, self._clock.now(), self._stale_mark)

    def _stop(self, lab: LabReading | None, deadlines: _Deadlines) -> _Stop:
        """LRD-2: ask what runs, once each, then confirm from the power states."""
        if lab is None:
            raise IncompleteFactsError("a stop needs the lab's reading")
        running = [found for found in (lab.cluster, lab.host) if found is not None and found.runs]
        asked: list[str] = []
        refused: set[str] = set()
        for resource in running:
            if not resource.askable:
                continue
            ask = self._ask(resource, deadlines.confirm)
            if ask is None:
                refused.add(resource.name)
            else:
                asked.append(resource.name)
        latest: dict[ComputeKind, ComputeResource | None] = {found.kind: found for found in running}
        waiting = [found for found in running if found.name not in refused]
        power_read = self._settings.job.power_read_seconds
        while waiting and self._clock.monotonic() + power_read <= deadlines.confirm:
            self._clock.sleep(power_read)
            for resource in list(waiting):
                read = self._read_power(resource.kind, deadlines.confirm)
                if not read.answered:
                    continue
                latest[resource.kind] = read.resource
                if read.resource is None or not read.resource.runs:
                    waiting.remove(resource)
        final = LabReading(
            cluster=latest.get("aks-cluster", lab.cluster) if lab.cluster else None,
            host=latest.get("virtual-machine", lab.host) if lab.host else None,
            resources=lab.resources,
        )
        unconfirmed = {resource.name for resource in waiting}
        stopped = tuple(name for name in asked if name not in unconfirmed)
        error: RecordError | None = None
        if refused:
            error = "stop-failed"
        elif waiting:
            error = "stop-not-confirmed"
        return _Stop(final, stopped, error)

    def _ask(self, resource: ComputeResource, deadline: float) -> StopAnswer | None:
        """Ask one resource to stop. None when Azure refused or the request failed; a
        resource found gone counts as asked, and its read confirms it."""
        try:
            if resource.kind == "aks-cluster":
                return self._client.stop_cluster(deadline=deadline)
            return self._client.deallocate_host(deadline=deadline)
        except AbsentError:
            return "asked"
        except Exception:
            return None

    def _read_power(self, kind: ComputeKind, deadline: float) -> _PowerRead:
        """One power-state read while confirming a stop. A read that fails confirms nothing,
        and the next one, 30 seconds later, tries again (LRD-2)."""
        try:
            if kind == "aks-cluster":
                return _PowerRead(True, self._client.read_cluster(deadline=deadline))
            return _PowerRead(True, self._client.read_host(deadline=deadline))
        except Exception:
            return _PowerRead(False, None)

    def _record(
        self,
        deadlines: _Deadlines,
        carried: Carried | None,
        facts: Facts,
        decided: Decided,
        decision: Decision,
        stop: _Stop | None,
    ) -> RunRecord:
        """The run's record (LOD-2): only names, codes, counts and times."""
        state = None if carried is None else carried.state
        nightly_due: bool | None = decided.nightly_due
        if decision == "stopped":
            nightly_due = False
        if state is None:
            nightly_due = None
        lab = facts.lab if stop is None else stop.lab
        lease = facts.lease if facts.lease_read else None
        error = decided.error if stop is None else (stop.error or decided.error)
        return RunRecord(
            **RunRecord.names(deadlines.start),
            run_at=deadlines.start,
            duration_seconds=round(max(self._clock.monotonic() - deadlines.started, 0.0), 3),
            trigger=None if carried is None else carried.trigger,
            decision=decision,
            lab_state=_lab_state(facts, lab),
            lease_keep_until=None if lease is None else lease.keep_until,
            open_sessions=facts.open_sessions,
            nightly_due=nightly_due,
            nightly_due_since=state.nightly_due_since if state and nightly_due else None,
            nightly_raised_for=None if state is None else state.nightly_raised_for,
            stale_in_progress_mark=decided.stale_mark,
            lab_last_running_at=_last_running(state, facts.lab, deadlines.start),
            stopped_resources=() if stop is None else stop.stopped,
            still_billing=() if lab is None else still_billing(lab, self._settings.lab),
            error=error if decision == "failed" else None,
        )

    def _write(self, record: RunRecord, deadlines: _Deadlines) -> bool:
        try:
            self._client.create_run_record(record.to_document(), deadline=deadlines.run)
        except Exception:
            return False
        return True

    def _tell(self, outcome: Outcome) -> None:
        """The run's event (LOD-3): the record's codes and counts, never its names."""
        record = outcome.record
        self._telemetry.lab_stop_run(
            decision=record.decision,
            trigger=record.trigger,
            duration_seconds=record.duration_seconds,
            error_code=outcome.event_error,
            stopped_count=len(record.stopped_resources),
            still_billing_count=len(record.still_billing),
            nightly_due=record.nightly_due,
            stale_in_progress_mark=record.stale_in_progress_mark,
            lab_state=record.lab_state,
            hours_stopped=record.hours_stopped,
        )


def _etag(lease: LeaseDocument | None) -> str | None:
    return None if lease is None else (lease.etag or "")


def _lab_state(facts: Facts, lab: LabReading | None) -> LabState:
    if facts.lab_exists is False:
        return "absent"
    if lab is None:
        return "unknown"
    return lab.state


def _last_running(
    state: CarriedState | None, lab: LabReading | None, start: datetime
) -> datetime | None:
    """When a run last saw anything of the lab running (LSC-4): this run's start when it
    did; otherwise the carried time; or this run's start when it is the first to find the lab
    stopped. A run that carries no state leaves it out."""
    if state is None:
        return None
    if lab is not None and lab.runs:
        return start
    if state.lab_last_running_at is not None:
        return state.lab_last_running_at
    if lab is not None and lab.state == "stopped":
        return start
    return None
