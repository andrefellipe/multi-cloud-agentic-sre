"""What a run decides, as pure functions of what it read (W4; BR3.1 to BR3.4; LSC-2; LRD-1).

- :func:`carry`: the state the newest record carries, with the nightly stop
  raised once for each nightly time (LSC-2, REQ-131.7). The run that raises it is
  the nightly check, and its trigger says so.
- :func:`decide`: BR3.1's table, taking the first row that applies, with the
  nightly stop owed (BR3.3) skipping the lease's row (LRD-1's pseudocode):

  1. a read failed: ``failed``, nightlyDue as owed;
  2. none of the three lab groups exists: ``lab-absent``, false;
  3. a fresh in-progress mark (BR2.6): ``in-progress``, as owed;
  4. neither the cluster nor the host runs: ``already-stopped``, false;
  5. an agent session is open (BR3.2): ``session-open``, as owed;
  6. a nightly stop is owed (BR3.3): stop, true;
  7. the lease's keepUntil is later than now: ``lease-active``, false;
  8. otherwise: stop, false.

  "As owed" is the carried ``nightlyDue``, unless one of your commands set the
  lease after the nightly time it is owed since: then it has ended (BR3.3). A
  stop that is confirmed ends it too; one that fails leaves it owed (LRD-2).
- :func:`still_billing`: what still bills by the hour once the run is done (BR3.4).

Nothing here reads a clock or Azure: the run passes the time and what it read, so
the unit tests drive every row with fixed values.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, time, timedelta
from typing import Final, Literal

from agents.contracts.lab_operations import LabSection
from agents.labstop.model import (
    CLUSTER_TYPE,
    HOST_TYPE,
    KEPT_RUNNING_TYPES,
    SCALE_SET_TYPE,
    CarriedState,
    LabReading,
    LeaseDocument,
    LeftoverReason,
    RecordError,
    StillBilling,
    Trigger,
    same_type,
)

Verdict = Literal[
    "stop",
    "lab-absent",
    "in-progress",
    "already-stopped",
    "session-open",
    "lease-active",
    "failed",
]
"""BR3.1's answer before any stop is asked: ``stop`` becomes ``stopped`` or ``failed``."""

ONE_DAY: Final = timedelta(days=1)


def last_nightly_time(now: datetime, nightly: time) -> datetime:
    """The latest nightly time at or before ``now``, such as today's 03:00 UTC."""
    today = datetime.combine(now.date(), nightly.replace(tzinfo=None), tzinfo=nightly.tzinfo)
    return today if today <= now else today - ONE_DAY


@dataclass(frozen=True)
class Carried:
    """The state a run works from, and its trigger (LSC-2)."""

    state: CarriedState
    trigger: Trigger


def carry(state: CarriedState | None, now: datetime, nightly: time) -> Carried:
    """LSC-2's carry: raise the nightly stop for the latest nightly time not raised yet.

    No earlier record means the job's first run: a nightly time before it owes
    nothing. A 03:00 run that is missed, late, or dies before writing its record
    leaves the raise to the next run, which finds it not raised (REQ-131.7).
    """
    last = last_nightly_time(now, nightly)
    if state is None:
        return Carried(CarriedState(nightly_due=False, nightly_raised_for=last), "hourly")
    if state.nightly_raised_for < last:
        raised = CarriedState(
            nightly_due=True,
            nightly_due_since=last,
            nightly_raised_for=last,
            lab_last_running_at=state.lab_last_running_at,
        )
        return Carried(raised, "nightly")
    return Carried(state, "hourly")


def owed(state: CarriedState | None, lease: LeaseDocument | None) -> bool | None:
    """Whether the nightly stop is still owed: carried, and no lease set since it was raised.

    None when the run carries no state, having failed to read the newest record.
    """
    if state is None:
        return None
    if not state.nightly_due:
        return False
    since = state.nightly_due_since
    set_at = None if lease is None else lease.set_at
    return not (since is not None and set_at is not None and set_at > since)


def mark_is_fresh(lease: LeaseDocument | None, now: datetime, stale_after: timedelta) -> bool:
    """A command's mark, refreshed no longer than ``stale_after`` ago (BR2.6, REQ-131.12).

    A mark refreshed exactly ``stale_after`` ago is still fresh: only a longer
    silence makes it stale, as u1's stale-session rule counts.
    """
    if lease is None or not lease.mark_set or lease.in_progress_refreshed_at is None:
        return False
    return now - lease.in_progress_refreshed_at <= stale_after


def mark_is_stale(lease: LeaseDocument | None, now: datetime, stale_after: timedelta) -> bool:
    """A mark is on the lease, but not refreshed for longer than ``stale_after``: set aside."""
    return lease is not None and lease.mark_set and not mark_is_fresh(lease, now, stale_after)


@dataclass(frozen=True)
class Facts:
    """What a run read, in LRD-1's order. A part the run did not read is left at its default.

    ``failed`` is the code of the read that failed; the parts after it are not read.
    """

    carried: CarriedState | None
    failed: RecordError | None = None
    lab_exists: bool | None = None
    lease_read: bool = False
    lease: LeaseDocument | None = None
    lab: LabReading | None = None
    open_sessions: int | None = None


@dataclass(frozen=True)
class Decided:
    """BR3.1's verdict, the ``nightlyDue`` the record carries, and whether a stale mark was
    set aside."""

    verdict: Verdict
    nightly_due: bool | None
    stale_mark: bool = False
    error: RecordError | None = None


class IncompleteFactsError(ValueError):
    """The run asked for a decision without a read the table needs: a bug, never a verdict."""


def decide(facts: Facts, now: datetime, stale_after: timedelta) -> Decided:
    """BR3.1's table, with the owed nightly stop of BR3.3, as LRD-1's pseudocode writes it."""
    lease = facts.lease if facts.lease_read else None
    due = owed(facts.carried, lease)
    stale = mark_is_stale(lease, now, stale_after)
    if facts.failed is not None:
        return Decided("failed", due, stale, facts.failed)
    if facts.carried is None or due is None:
        raise IncompleteFactsError("a run that read no state has failed")
    if facts.lab_exists is None:
        raise IncompleteFactsError("the group list comes first")
    if not facts.lab_exists:
        return Decided("lab-absent", False)
    if not facts.lease_read:
        raise IncompleteFactsError("the lease comes before the lab")
    if mark_is_fresh(lease, now, stale_after):
        return Decided("in-progress", due)
    if facts.lab is None:
        raise IncompleteFactsError("the lab comes before the ledger")
    if not facts.lab.runs:
        return Decided("already-stopped", False, stale)
    if facts.open_sessions is None:
        raise IncompleteFactsError("the ledger is read when something runs")
    if facts.open_sessions > 0:
        return Decided("session-open", due, stale)
    if due:
        return Decided("stop", True, stale)
    if lease is not None and lease.keep_until is not None and lease.keep_until > now:
        return Decided("lease-active", False, stale)
    return Decided("stop", False, stale)


def still_billing(lab: LabReading, settings: LabSection) -> tuple[StillBilling, ...]:
    """Every resource of the lab groups whose type bills by the hour and that still does (BR3.4).

    The cluster and the host are left out once they are stopped, and so are the
    cluster's node scale sets, which AKS stops with it. The read server and its
    environment keep running: the job holds no right on them (``kept-running``).
    A cluster or host still running, or a node scale set of a running cluster, is
    ``still-present``. Every other type bills whatever the job does, such as
    Grafana, disks, public addresses and load balancers (``cannot-be-stopped``).
    """
    cluster_stopped = lab.cluster is not None and not lab.cluster.runs
    host_stopped = lab.host is not None and not lab.host.runs
    found: list[StillBilling] = []
    for resource in sorted(lab.resources, key=lambda r: (r.resource_group, r.type, r.name)):
        if not resource.bills_hourly:
            continue
        name = resource.name.casefold()
        reason: LeftoverReason
        if same_type(resource.type, CLUSTER_TYPE) and name == settings.cluster.casefold():
            if cluster_stopped:
                continue
            reason = "still-present"
        elif same_type(resource.type, HOST_TYPE) and name == settings.host.casefold():
            if host_stopped:
                continue
            reason = "still-present"
        elif (
            same_type(resource.type, SCALE_SET_TYPE)
            and resource.resource_group.casefold() == settings.groups.aks_nodes.casefold()
        ):
            if cluster_stopped:
                continue
            reason = "still-present"
        elif any(same_type(resource.type, kept) for kept in KEPT_RUNNING_TYPES):
            reason = "kept-running"
        else:
            reason = "cannot-be-stopped"
        found.append(
            StillBilling(
                name=resource.name,
                type=resource.type,
                resource_group=resource.resource_group,
                reason=reason,
            )
        )
    return tuple(found)
