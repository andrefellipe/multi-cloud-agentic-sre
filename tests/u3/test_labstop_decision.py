"""W4's decision table and the nightly stop owed, ``agents/labstop/decision.py`` (plan Step 23).

BR3.1 takes the first row that applies; BR3.3's owed nightly stop skips the
lease's row and is carried from record to record until a stop is confirmed, the
lab is found stopped or absent, or one of your commands sets the lease after the
nightly time (LSC-2, LRD-1). Every branch is driven here by day (14:00 UTC) and
by night (the 03:00 check), with fixed times and no clock.
"""

from __future__ import annotations

from datetime import UTC, datetime, time, timedelta

import pytest

from agents.labstop.decision import (
    Decided,
    Facts,
    IncompleteFactsError,
    carry,
    decide,
    last_nightly_time,
    mark_is_fresh,
    mark_is_stale,
    owed,
    still_billing,
)
from agents.labstop.model import (
    CarriedState,
    ComputeResource,
    LabReading,
    LabResource,
    LeaseDocument,
)
from tests.u3.labstop_fakes import job_settings

NIGHTLY = time(3, 0, tzinfo=UTC)
TODAY_0300 = datetime(2026, 12, 28, 3, 0, tzinfo=UTC)
YESTERDAY_0300 = TODAY_0300 - timedelta(days=1)
BY_DAY = datetime(2026, 12, 28, 14, 0, 1, tzinfo=UTC)
BY_NIGHT = datetime(2026, 12, 28, 3, 0, 2, tzinfo=UTC)
STALE_AFTER = timedelta(minutes=15)

RUNNING = LabReading(
    ComputeResource("aks-sre-lab", "aks-cluster", "Running"),
    ComputeResource("vm-sre-rancher", "virtual-machine", "PowerState/running"),
)
STOPPED = LabReading(
    ComputeResource("aks-sre-lab", "aks-cluster", "Stopped"),
    ComputeResource("vm-sre-rancher", "virtual-machine", "PowerState/deallocated"),
)
POWERED_OFF = LabReading(
    ComputeResource("aks-sre-lab", "aks-cluster", "Stopped"),
    ComputeResource("vm-sre-rancher", "virtual-machine", "PowerState/stopped"),
)


def state(*, due_since: datetime | None = None, raised: datetime = TODAY_0300) -> CarriedState:
    """The carried state: a nightly stop owed since ``due_since``, if given."""
    return CarriedState(
        nightly_due=due_since is not None, nightly_due_since=due_since, nightly_raised_for=raised
    )


def lease(
    *,
    keep_until: datetime | None = None,
    set_at: datetime | None = None,
    refreshed: datetime | None = None,
) -> LeaseDocument:
    """The lease document; a keep-until time is set the evening before, unless ``set_at``."""
    return LeaseDocument(
        keep_until=keep_until,
        set_at=set_at or (None if keep_until is None else TODAY_0300 - timedelta(hours=7)),
        in_progress=None if refreshed is None else "rebuild a1b2",
        in_progress_refreshed_at=refreshed,
        etag='"1"',
    )


def facts(
    carried: CarriedState,
    *,
    the_lease: LeaseDocument | None = None,
    lab: LabReading = RUNNING,
    sessions: int = 0,
) -> Facts:
    """A run that read everything, in order."""
    return Facts(
        carried,
        lab_exists=True,
        lease_read=True,
        lease=the_lease,
        lab=lab,
        open_sessions=sessions,
    )


def test_req_131_nightly_time_is_the_latest_at_or_before_now() -> None:
    """REQ-131.7: the nightly time at or before now, 03:00 UTC today or yesterday."""
    assert last_nightly_time(TODAY_0300, NIGHTLY) == TODAY_0300
    assert last_nightly_time(BY_DAY, NIGHTLY) == TODAY_0300
    assert last_nightly_time(TODAY_0300 - timedelta(milliseconds=1), NIGHTLY) == YESTERDAY_0300
    assert job_settings().job.nightly_time == NIGHTLY


def test_req_131_first_run_owes_no_nightly_stop() -> None:
    """REQ-131.7, LSC-2: no earlier record means the job's first run: a nightly time before
    it owes nothing, and it is an hourly check."""
    first = carry(None, BY_DAY, NIGHTLY)
    assert first.trigger == "hourly"
    assert first.state == CarriedState(nightly_due=False, nightly_raised_for=TODAY_0300)


def test_req_131_nightly_check_is_the_first_run_at_or_after_the_nightly_time() -> None:
    """REQ-131.7, LSC-2: the first run at or after 03:00 raises the nightly stop once, and
    keeps when the lab was last seen running; the runs after it are hourly."""
    yesterday = CarriedState(
        nightly_due=False,
        nightly_raised_for=YESTERDAY_0300,
        lab_last_running_at=YESTERDAY_0300 + timedelta(hours=10),
    )
    at_night = carry(yesterday, BY_NIGHT, NIGHTLY)
    assert at_night.trigger == "nightly"
    assert at_night.state == CarriedState(
        nightly_due=True,
        nightly_due_since=TODAY_0300,
        nightly_raised_for=TODAY_0300,
        lab_last_running_at=yesterday.lab_last_running_at,
    )
    before = carry(yesterday, TODAY_0300 - timedelta(minutes=1), NIGHTLY)
    assert (before.trigger, before.state) == ("hourly", yesterday)
    later = carry(at_night.state, BY_NIGHT + timedelta(hours=1), NIGHTLY)
    assert (later.trigger, later.state) == ("hourly", at_night.state)


def test_req_131_a_missed_nightly_run_hands_the_check_to_the_next_run() -> None:
    """REQ-131.7, LSC-2: a 03:00 run that is missed, late or dies before its record leaves
    the raise to the next run, which finds it not raised for today."""
    yesterday = state(raised=YESTERDAY_0300)
    next_run = carry(yesterday, datetime(2026, 12, 28, 4, 0, 1, tzinfo=UTC), NIGHTLY)
    assert next_run.trigger == "nightly"
    assert next_run.state.nightly_due_since == TODAY_0300


def test_req_131_an_owed_stop_is_carried_across_midnight() -> None:
    """REQ-131.4, BR3.3: an owed stop stays owed, across midnight too, until it is done."""
    owed_state = state(due_since=YESTERDAY_0300, raised=YESTERDAY_0300)
    after_midnight = carry(owed_state, datetime(2026, 12, 28, 0, 0, 1, tzinfo=UTC), NIGHTLY)
    assert (after_midnight.trigger, after_midnight.state) == ("hourly", owed_state)
    next_night = carry(owed_state, BY_NIGHT, NIGHTLY)
    assert next_night.trigger == "nightly"
    assert next_night.state.nightly_due_since == TODAY_0300


def test_req_131_owed_stop_ends_when_your_command_sets_the_lease_after_the_nightly_time() -> None:
    """REQ-131.4, BR3.3: rebuild, start or keep set the lease after the nightly time, and the
    owed stop ends; a lease set before it does not end it."""
    owed_state = state(due_since=TODAY_0300)
    assert owed(owed_state, None) is True
    assert not owed(owed_state, lease(keep_until=BY_DAY, set_at=TODAY_0300 + timedelta(minutes=5)))
    assert not owed(owed_state, lease(keep_until=BY_DAY, set_at=TODAY_0300 + timedelta(hours=1)))
    assert owed(owed_state, lease(keep_until=BY_DAY, set_at=TODAY_0300 - timedelta(hours=1)))
    assert owed(owed_state, lease(keep_until=BY_DAY, set_at=TODAY_0300)) is True
    assert owed(state(), lease(keep_until=BY_DAY)) is False
    assert owed(None, None) is None


def test_req_131_mark_goes_stale_15_minutes_after_its_last_refresh() -> None:
    """REQ-131.12, BR2.6: a mark refreshed 15 minutes ago is still fresh; one a moment older
    is stale and set aside; no mark is neither."""
    now = BY_DAY
    fresh = lease(refreshed=now - STALE_AFTER)
    stale = lease(refreshed=now - STALE_AFTER - timedelta(milliseconds=1))
    assert mark_is_fresh(fresh, now, STALE_AFTER)
    assert not mark_is_stale(fresh, now, STALE_AFTER)
    assert not mark_is_fresh(stale, now, STALE_AFTER)
    assert mark_is_stale(stale, now, STALE_AFTER)
    assert not mark_is_fresh(lease(), now, STALE_AFTER)
    assert not mark_is_stale(None, now, STALE_AFTER)


@pytest.mark.parametrize(
    ("name", "run_facts", "now", "expected"),
    [
        (
            "a read failed, by day",
            Facts(state(), failed="lab-unreadable"),
            BY_DAY,
            Decided("failed", False, False, "lab-unreadable"),
        ),
        (
            "a read failed at night: the raised stop stays owed",
            Facts(state(due_since=TODAY_0300), failed="lab-unreadable"),
            BY_NIGHT,
            Decided("failed", True, False, "lab-unreadable"),
        ),
        (
            "the records could not be read: nothing is carried",
            Facts(None, failed="records-unreadable"),
            BY_DAY,
            Decided("failed", None, False, "records-unreadable"),
        ),
        (
            "the lab is absent: an owed stop ends",
            Facts(state(due_since=TODAY_0300), lab_exists=False),
            BY_NIGHT,
            Decided("lab-absent", False),
        ),
        (
            "a fresh mark, by day",
            Facts(state(), lab_exists=True, lease_read=True, lease=lease(refreshed=BY_DAY)),
            BY_DAY,
            Decided("in-progress", False),
        ),
        (
            "a fresh mark at night: the stop stays owed",
            Facts(
                state(due_since=TODAY_0300),
                lab_exists=True,
                lease_read=True,
                lease=lease(refreshed=BY_NIGHT),
            ),
            BY_NIGHT,
            Decided("in-progress", True),
        ),
        (
            "neither runs: an owed stop ends",
            facts(state(due_since=TODAY_0300), lab=STOPPED),
            BY_NIGHT,
            Decided("already-stopped", False),
        ),
        (
            "a session is open, by day",
            facts(state(), sessions=1),
            BY_DAY,
            Decided("session-open", False),
        ),
        (
            "a session is open at night: the stop stays owed",
            facts(state(due_since=TODAY_0300), sessions=2),
            BY_NIGHT,
            Decided("session-open", True),
        ),
        (
            "the nightly stop, whatever the lease",
            facts(
                state(due_since=TODAY_0300),
                the_lease=lease(keep_until=BY_NIGHT + timedelta(hours=8)),
            ),
            BY_NIGHT,
            Decided("stop", True),
        ),
        (
            "an active lease, by day",
            facts(state(), the_lease=lease(keep_until=BY_DAY + timedelta(minutes=1))),
            BY_DAY,
            Decided("lease-active", False),
        ),
        (
            "an active lease set after the nightly time ends the owed stop",
            facts(
                state(due_since=TODAY_0300),
                the_lease=lease(keep_until=BY_DAY + timedelta(hours=1), set_at=BY_DAY),
            ),
            BY_DAY + timedelta(minutes=5),
            Decided("lease-active", False),
        ),
        (
            "a lease that has run out",
            facts(state(), the_lease=lease(keep_until=BY_DAY)),
            BY_DAY,
            Decided("stop", False),
        ),
        (
            "no lease document: nothing holds the lab up",
            facts(state()),
            BY_DAY,
            Decided("stop", False),
        ),
        (
            "a host only powered off still runs",
            facts(state(), lab=POWERED_OFF),
            BY_DAY,
            Decided("stop", False),
        ),
        (
            "a stale mark is set aside",
            facts(state(), the_lease=lease(refreshed=BY_DAY - timedelta(minutes=16))),
            BY_DAY,
            Decided("stop", False, True),
        ),
    ],
    ids=lambda value: value if isinstance(value, str) else "",
)
def test_req_131_decision_table_by_day_and_by_night(
    name: str, run_facts: Facts, now: datetime, expected: Decided
) -> None:
    """REQ-131.4, REQ-131.10, REQ-131.12, BR3.1 to BR3.3: each row of W4's table, first match
    wins, and the nightlyDue the record carries."""
    assert decide(run_facts, now, STALE_AFTER) == expected, name


def test_req_131_an_owed_stop_is_skipped_by_nothing_but_the_rows_above_it() -> None:
    """REQ-131.4, BR3.3: the owed stop comes after the mark, the lab's state and the sessions,
    and before the lease."""
    owed_state = state(due_since=TODAY_0300)
    keep = lease(keep_until=BY_DAY + timedelta(hours=3), set_at=TODAY_0300 - timedelta(hours=1))
    assert decide(facts(owed_state, the_lease=keep), BY_DAY, STALE_AFTER).verdict == "stop"
    assert decide(facts(state(), the_lease=keep), BY_DAY, STALE_AFTER).verdict == "lease-active"


@pytest.mark.parametrize(
    ("run_facts", "message"),
    [
        (Facts(None), "a run that read no state has failed"),
        (Facts(state()), "the group list comes first"),
        (Facts(state(), lab_exists=True), "the lease comes before the lab"),
        (Facts(state(), lab_exists=True, lease_read=True), "the lab comes before the ledger"),
        (
            Facts(state(), lab_exists=True, lease_read=True, lab=RUNNING),
            "the ledger is read when something runs",
        ),
    ],
)
def test_req_131_decide_refuses_facts_out_of_order(run_facts: Facts, message: str) -> None:
    """REQ-131.10, LRD-1: the table needs its reads in order; a part missing is a bug, never
    a verdict that could stop the lab."""
    with pytest.raises(IncompleteFactsError, match=message):
        decide(run_facts, BY_DAY, STALE_AFTER)


def test_req_131_still_billing_lists_what_bills_by_the_hour_and_why() -> None:
    """REQ-131.3, BR3.4: after a stop, the stopped cluster, its node scale set and the
    deallocated host are not listed; Grafana, disks, addresses and load balancers cannot be
    stopped; the read server and its environment keep running. Other types are not listed."""
    settings = job_settings().lab
    resources = (
        LabResource("aks-sre-lab", "Microsoft.ContainerService/managedClusters", "rg-sre-lab-env"),
        LabResource("vm-sre-rancher", "Microsoft.Compute/virtualMachines", "rg-sre-lab-env"),
        LabResource("vm-sre-rancher_OsDisk", "Microsoft.Compute/disks", "rg-sre-lab-env"),
        LabResource("graf-sre-lab", "Microsoft.Dashboard/grafana", "rg-sre-lab-env"),
        LabResource("ca-read-server", "Microsoft.App/containerApps", "rg-sre-lab-env"),
        LabResource("cae-sre-lab", "microsoft.app/managedEnvironments", "rg-sre-lab-env"),
        LabResource(
            "aks-nodes-vmss", "Microsoft.Compute/virtualMachineScaleSets", "RG-SRE-LAB-AKS-NODES"
        ),
        LabResource("kubernetes", "Microsoft.Network/loadBalancers", "rg-sre-lab-aks-nodes"),
        LabResource("pip-1", "Microsoft.Network/publicIPAddresses", "rg-sre-lab-cae"),
        LabResource("vnet-sre-lab", "Microsoft.Network/virtualNetworks", "rg-sre-lab-env"),
        LabResource("kv-sre-lab", "Microsoft.KeyVault/vaults", "rg-sre-lab-env"),
    )
    stopped = LabReading(STOPPED.cluster, STOPPED.host, resources)
    reasons = {(item.name, item.reason) for item in still_billing(stopped, settings)}
    assert reasons == {
        ("vm-sre-rancher_OsDisk", "cannot-be-stopped"),
        ("graf-sre-lab", "cannot-be-stopped"),
        ("ca-read-server", "kept-running"),
        ("cae-sre-lab", "kept-running"),
        ("kubernetes", "cannot-be-stopped"),
        ("pip-1", "cannot-be-stopped"),
    }

    running = LabReading(RUNNING.cluster, POWERED_OFF.host, resources)
    still_running = {
        (item.name, item.reason)
        for item in still_billing(running, settings)
        if item.reason == "still-present"
    }
    assert still_running == {
        ("aks-sre-lab", "still-present"),
        ("vm-sre-rancher", "still-present"),
        ("aks-nodes-vmss", "still-present"),
    }
    (grafana,) = [item for item in still_billing(stopped, settings) if item.name == "graf-sre-lab"]
    assert (grafana.type, grafana.resource_group) == (
        "Microsoft.Dashboard/grafana",
        "rg-sre-lab-env",
    )


def test_req_131_a_cluster_read_as_absent_but_listed_is_still_present() -> None:
    """REQ-131.3, BR3.4: when the read found no cluster but the list still holds it, it is
    listed as still billing rather than left out."""
    resources = (
        LabResource("aks-sre-lab", "Microsoft.ContainerService/managedClusters", "rg-sre-lab-env"),
    )
    lab = LabReading(None, STOPPED.host, resources)
    (item,) = still_billing(lab, job_settings().lab)
    assert item.reason == "still-present"
