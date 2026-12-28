"""One run of the stop job, ``agents/labstop/run.py`` (LRD-1, LRD-2, LRD-8; plan Step 23).

The run reads in BR3.1's order and stops reading once the answer is known; asks
for a stop once and confirms it from the power states every 30 seconds, within
the 25-minute run; writes one record; sends one event; and fails, after both,
when the decision was ``failed`` or the record could not be written. The client
is a fake of the job's own client, on a clock that moves only when the run
sleeps or a call takes time.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, cast

import pytest

from agents.labstop.client import (
    AbsentError,
    CallFailedError,
    DeadlineReachedError,
    LabStopClient,
    RefusedError,
    UnreadableError,
)
from agents.labstop.model import (
    CarriedState,
    ComputeResource,
    LabResource,
    LeaseDocument,
)
from agents.labstop.run import LabStopRun, LabStopRunFailedError, Outcome, SystemClock
from agents.telemetry import Telemetry
from tests.u3.labstop_fakes import START, FakeClock, job_settings

TODAY_0300 = START.replace(hour=3, minute=0, second=0, microsecond=0)
LAB_GROUPS = frozenset({"rg-sre-lab-env", "rg-sre-lab-aks-nodes", "rg-sre-lab-cae", "rg-sre-lab"})
RESOURCES = {
    "rg-sre-lab-env": (
        LabResource("aks-sre-lab", "Microsoft.ContainerService/managedClusters", "rg-sre-lab-env"),
        LabResource("vm-sre-rancher", "Microsoft.Compute/virtualMachines", "rg-sre-lab-env"),
        LabResource("graf-sre-lab", "Microsoft.Dashboard/grafana", "rg-sre-lab-env"),
        LabResource("ca-read-server", "Microsoft.App/containerApps", "rg-sre-lab-env"),
    ),
    "rg-sre-lab-aks-nodes": (
        LabResource("kubernetes", "Microsoft.Network/loadBalancers", "rg-sre-lab-aks-nodes"),
    ),
    "rg-sre-lab-cae": (),
}


def cluster(code: str | None) -> ComputeResource:
    return ComputeResource("aks-sre-lab", "aks-cluster", code)


def host(code: str | None) -> ComputeResource:
    return ComputeResource("vm-sre-rancher", "virtual-machine", code)


RUNNING_CLUSTER = cluster("Running")
STOPPED_CLUSTER = cluster("Stopped")
RUNNING_HOST = host("PowerState/running")
DEALLOCATED_HOST = host("PowerState/deallocated")


class FakeClient:
    """The job's client, scripted: each operation answers in order, the last answer repeats.

    It records each call in order, and refuses one that starts at or after its
    deadline, as the real client's retries do. Each call takes ``takes`` seconds.
    """

    def __init__(self, clock: FakeClock, **answers: list[object]) -> None:
        self.clock = clock
        self.takes = 0.0
        self.calls: list[str] = []
        self.deadlines: dict[str, list[float]] = {}
        self.records: list[dict[str, Any]] = []
        self.answers: dict[str, list[object]] = {
            "read_newest_run_record": [
                CarriedState(nightly_due=False, nightly_raised_for=TODAY_0300)
            ],
            "list_groups": [LAB_GROUPS],
            "read_lease": [None],
            "read_cluster": [RUNNING_CLUSTER],
            "read_host": [RUNNING_HOST],
            "stop_cluster": ["asked"],
            "deallocate_host": ["asked"],
            "count_open_sessions": [0],
            "create_run_record": [None],
        }
        self.answers.update(answers)

    def _answer(self, name: str, deadline: float) -> Any:
        self.calls.append(name)
        self.deadlines.setdefault(name, []).append(deadline)
        if self.clock.monotonic() >= deadline:
            raise DeadlineReachedError
        self.clock.advance(self.takes)
        queue = self.answers[name]
        answer = queue.pop(0) if len(queue) > 1 else queue[0]
        if isinstance(answer, BaseException):
            raise answer
        return answer

    def read_newest_run_record(self, *, deadline: float) -> Any:
        return self._answer("read_newest_run_record", deadline)

    def list_groups(self, *, deadline: float) -> Any:
        return self._answer("list_groups", deadline)

    def read_lease(self, *, deadline: float) -> Any:
        return self._answer("read_lease", deadline)

    def read_cluster(self, *, deadline: float) -> Any:
        return self._answer("read_cluster", deadline)

    def read_host(self, *, deadline: float) -> Any:
        return self._answer("read_host", deadline)

    def list_group_resources(self, group: str, *, deadline: float) -> Any:
        answer = self._answer("list_group_resources", deadline)
        return RESOURCES.get(group, ()) if answer is None else answer

    def stop_cluster(self, *, deadline: float) -> Any:
        return self._answer("stop_cluster", deadline)

    def deallocate_host(self, *, deadline: float) -> Any:
        return self._answer("deallocate_host", deadline)

    def count_open_sessions(self, *, since: datetime, deadline: float) -> Any:
        self.since = since
        return self._answer("count_open_sessions", deadline)

    def create_run_record(self, document: dict[str, Any], *, deadline: float) -> None:
        self._answer("create_run_record", deadline)
        self.records.append(document)


class RecordingTelemetry(Telemetry):
    """The job's telemetry, keeping each event's arguments after checking them as the real
    method does."""

    def __init__(self) -> None:
        super().__init__("labstop")
        self.events: list[dict[str, Any]] = []

    def lab_stop_run(self, **arguments: Any) -> None:
        super().lab_stop_run(**arguments)
        self.events.append(arguments)


class Harness:
    def __init__(self, start: datetime = START, **answers: list[object]) -> None:
        self.clock = FakeClock(start)
        self.client = FakeClient(self.clock, **answers)
        self.client.answers.setdefault("list_group_resources", [None])
        self.telemetry = RecordingTelemetry()

    def run(self) -> Outcome:
        return LabStopRun(
            cast(LabStopClient, self.client),
            job_settings(),
            stale_session_minutes=15,
            telemetry=self.telemetry,
            clock=self.clock,
        ).run()

    def fails(self, code: str) -> dict[str, Any]:
        with pytest.raises(LabStopRunFailedError) as failed:
            self.run()
        assert failed.value.code == code
        assert str(failed.value) == code
        (record,) = self.client.records or [{}]
        return record

    @property
    def event(self) -> dict[str, Any]:
        (event,) = self.telemetry.events
        return event


READS_OF_A_RUNNING_LAB = [
    "read_newest_run_record",
    "list_groups",
    "read_lease",
    "read_cluster",
    "read_host",
    "list_group_resources",
    "list_group_resources",
    "list_group_resources",
    "count_open_sessions",
]


def test_req_131_a_run_reads_in_br3_1_order_then_stops_and_confirms() -> None:
    """REQ-131.10, REQ-131.3, LRD-1, LRD-2: the newest record and the group list, the lease,
    the lab, then the ledger; the lease again; the cluster asked, then the host; then their
    power states every 30 seconds until neither runs; one record, then one event."""
    harness = Harness(
        read_cluster=[RUNNING_CLUSTER, RUNNING_CLUSTER, STOPPED_CLUSTER],
        read_host=[RUNNING_HOST, DEALLOCATED_HOST],
    )
    outcome = harness.run()

    assert harness.client.calls == [
        *READS_OF_A_RUNNING_LAB,
        "read_lease",
        "stop_cluster",
        "deallocate_host",
        "read_cluster",
        "read_host",
        "read_cluster",
        "create_run_record",
    ]
    assert harness.clock.sleeps == [30, 30]
    assert harness.client.since == START - timedelta(minutes=15)
    (document,) = harness.client.records
    assert document == outcome.record.to_document()
    assert document["decision"] == "stopped"
    assert document["trigger"] == "hourly"
    assert document["labState"] == "stopped"
    assert document["stoppedResources"] == ["aks-sre-lab", "vm-sre-rancher"]
    assert document["openSessions"] == 0
    assert document["labLastRunningAt"] == document["runAt"]
    assert document["nightlyDue"] is False
    assert document["durationSeconds"] == 60.0
    assert [(item["name"], item["reason"]) for item in document["stillBilling"]] == [
        ("kubernetes", "cannot-be-stopped"),
        ("ca-read-server", "kept-running"),
        ("graf-sre-lab", "cannot-be-stopped"),
    ]
    assert harness.event == {
        "decision": "stopped",
        "trigger": "hourly",
        "duration_seconds": 60.0,
        "error_code": None,
        "stopped_count": 2,
        "still_billing_count": 3,
        "nightly_due": False,
        "stale_in_progress_mark": False,
        "lab_state": "stopped",
        "hours_stopped": 0.0,
    }


def test_req_131_reads_have_the_decision_deadline_and_the_stop_the_run_deadline() -> None:
    """REQ-131.3, LPD-5: reads start within 2 minutes; the stop is confirmed until a minute
    before the 25-minute end, which is kept for the record."""
    harness = Harness(
        read_cluster=[RUNNING_CLUSTER, STOPPED_CLUSTER], read_host=[RUNNING_HOST, DEALLOCATED_HOST]
    )
    harness.run()
    deadlines = harness.client.deadlines
    assert deadlines["list_groups"] == [120.0]
    assert deadlines["read_lease"] == [120.0, 120.0]
    assert deadlines["stop_cluster"] == [24 * 60.0]
    assert deadlines["read_cluster"] == [120.0, 24 * 60.0]
    assert deadlines["create_run_record"] == [25 * 60.0]


def test_req_131_a_marked_lab_is_not_read() -> None:
    """REQ-131.10, REQ-131.12: a fresh mark means a command is at work: the run records
    in-progress, never reads the lab or the ledger, and asks for no stop."""
    marked = LeaseDocument(
        in_progress="rebuild a1b2", in_progress_refreshed_at=START - timedelta(minutes=4)
    )
    harness = Harness(read_lease=[marked])
    outcome = harness.run()
    assert harness.client.calls == [
        "read_newest_run_record",
        "list_groups",
        "read_lease",
        "create_run_record",
    ]
    assert (outcome.record.decision, outcome.record.lab_state) == ("in-progress", "unknown")
    assert outcome.record.open_sessions is None
    assert harness.event["lab_state"] == "unknown"


def test_req_131_a_stale_mark_is_set_aside_and_said_so() -> None:
    """REQ-131.12, BR2.6: a mark not refreshed for more than 15 minutes is set aside; the
    record says so, and the run goes on to decide."""
    stale = LeaseDocument(
        in_progress="rebuild a1b2", in_progress_refreshed_at=START - timedelta(minutes=16)
    )
    harness = Harness(read_lease=[stale], read_cluster=[RUNNING_CLUSTER, STOPPED_CLUSTER])
    harness.client.answers["read_host"] = [RUNNING_HOST, DEALLOCATED_HOST]
    outcome = harness.run()
    assert outcome.record.stale_in_progress_mark
    assert outcome.record.decision == "stopped"
    assert harness.event["stale_in_progress_mark"] is True


def test_req_131_an_absent_lab_reads_nothing_more() -> None:
    """REQ-131.10, BR3.1: none of the three lab groups: lab-absent, from the group list
    alone; an owed nightly stop ends."""
    owed = CarriedState(
        nightly_due=True, nightly_due_since=TODAY_0300, nightly_raised_for=TODAY_0300
    )
    harness = Harness(read_newest_run_record=[owed], list_groups=[frozenset({"rg-sre-lab"})])
    outcome = harness.run()
    assert harness.client.calls == ["read_newest_run_record", "list_groups", "create_run_record"]
    record = outcome.record
    assert (record.decision, record.lab_state, record.nightly_due) == (
        "lab-absent",
        "absent",
        False,
    )
    assert record.still_billing == ()
    assert harness.event["hours_stopped"] is None


def test_req_131_a_refused_group_list_fails_with_lab_unreadable() -> None:
    """REQ-131.10, LRD-8: a refused group list is not an absent lab: the run records failed
    with lab-unreadable, asks for no stop, sends the event, then fails the invocation."""
    harness = Harness(list_groups=[RefusedError("AuthorizationFailed", 403)])
    record = harness.fails("lab-unreadable")
    assert harness.client.calls == ["read_newest_run_record", "list_groups", "create_run_record"]
    assert record["decision"] == "failed"
    assert record["error"] == "lab-unreadable"
    assert record["labState"] == "unknown"
    assert record["trigger"] == "hourly"
    assert harness.event["error_code"] == "lab-unreadable"


@pytest.mark.parametrize(
    ("failing", "error", "code", "reads"),
    [
        (
            "read_newest_run_record",
            CallFailedError("ServiceUnavailable", 503),
            "records-unreadable",
            1,
        ),
        ("read_lease", UnreadableError(), "lease-unreadable", 3),
        ("read_lease", RefusedError("Forbidden", 403), "lease-unreadable", 3),
        ("read_host", CallFailedError("InternalServerError", 500), "lab-unreadable", 5),
        ("list_group_resources", RefusedError("AuthorizationFailed", 403), "lab-unreadable", 6),
        ("count_open_sessions", CallFailedError("TooManyRequests", 429), "ledger-unreadable", 9),
    ],
)
def test_req_131_a_failed_read_writes_its_record_before_the_failure(
    failing: str, error: Exception, code: str, reads: int
) -> None:
    """REQ-131.10, LRD-8, BR3.8: a read that fails ends the reading; the run asks for no
    stop, writes its record with the read's code, sends the event, and only then fails."""
    harness = Harness()
    harness.client.answers[failing] = [error]
    record = harness.fails(code)
    assert harness.client.calls[:reads] == READS_OF_A_RUNNING_LAB[:reads]
    assert harness.client.calls[reads:] == ["create_run_record"]
    assert record["decision"] == "failed"
    assert record["error"] == code
    assert "stop_cluster" not in harness.client.calls
    assert harness.event["error_code"] == code


def test_req_131_a_run_that_cannot_read_the_records_carries_no_state() -> None:
    """REQ-131.17, LSC-4: its record leaves out the trigger and the carried fields, and the
    next run reads past it."""
    harness = Harness(read_newest_run_record=[DeadlineReachedError()])
    record = harness.fails("decision-timeout")
    harness2 = Harness(read_newest_run_record=[CallFailedError("ServiceUnavailable", 503)])
    record2 = harness2.fails("records-unreadable")
    for document in (record, record2):
        assert not {"trigger", "nightlyDue", "nightlyRaisedFor", "labLastRunningAt"} & set(document)
    assert "trigger" not in {k for k, v in harness2.event.items() if v is not None}


def test_req_131_ledger_unreadable_keeps_the_lab_state_and_an_owed_stop() -> None:
    """REQ-131.10, BR3.2, LRD-8: the ledger could not be read, so a session may be open: no
    stop; the lab as read is recorded; an owed nightly stop stays owed."""
    owed = CarriedState(
        nightly_due=True, nightly_due_since=TODAY_0300, nightly_raised_for=TODAY_0300
    )
    harness = Harness(
        read_newest_run_record=[owed],
        count_open_sessions=[CallFailedError("ServiceUnavailable", 503)],
    )
    record = harness.fails("ledger-unreadable")
    assert record["labState"] == "running"
    assert (record["nightlyDue"], record["nightlyDueSince"]) == (True, "2026-12-28T03:00:00.000Z")
    assert "openSessions" not in record


def test_req_131_a_partial_lab_stops_what_runs() -> None:
    """REQ-131.10, BR3.1, BR3.4: a partial lab with anything running counts as running, and
    the stop asks only what runs: here the host, the cluster being stopped already."""
    harness = Harness(
        read_cluster=[STOPPED_CLUSTER],
        read_host=[RUNNING_HOST, DEALLOCATED_HOST],
    )
    outcome = harness.run()
    assert "stop_cluster" not in harness.client.calls
    assert harness.client.calls.count("deallocate_host") == 1
    assert outcome.record.stopped_resources == ("vm-sre-rancher",)
    assert outcome.record.lab_state == "stopped"


def test_req_131_a_host_only_powered_off_is_deallocated() -> None:
    """REQ-131.10, LRD-1: a host that is powered off but not deallocated still bills for its
    compute: it is asked to deallocate, and only deallocated confirms it."""
    harness = Harness(
        read_cluster=[STOPPED_CLUSTER],
        read_host=[host("PowerState/stopped"), host("PowerState/deallocating"), DEALLOCATED_HOST],
    )
    outcome = harness.run()
    assert harness.client.calls.count("deallocate_host") == 1
    assert harness.clock.sleeps == [30, 30]
    assert outcome.record.decision == "stopped"


def test_req_131_a_lab_stopped_twice_asks_nothing_the_second_time() -> None:
    """REQ-131.10, LRD-2: a run that finds the lab stopped asks nothing, so a second stop
    changes nothing; the ledger is not read, since nothing runs."""
    harness = Harness(read_cluster=[STOPPED_CLUSTER], read_host=[DEALLOCATED_HOST])
    outcome = harness.run()
    assert outcome.record.decision == "already-stopped"
    assert "count_open_sessions" not in harness.client.calls
    assert not {"stop_cluster", "deallocate_host"} & set(harness.client.calls)
    assert outcome.record.open_sessions is None


def test_req_131_stop_not_confirmed_within_the_run_fails_and_stays_owed() -> None:
    """REQ-131.3, LRD-2: a stop that never shows done is read every 30 seconds until a minute
    before the 25-minute end, then recorded failed with stop-not-confirmed; the owed nightly
    stop stays owed, and the record is still written within the run."""
    owed = CarriedState(
        nightly_due=True, nightly_due_since=TODAY_0300, nightly_raised_for=TODAY_0300
    )
    harness = Harness(read_newest_run_record=[owed], read_host=[RUNNING_HOST, DEALLOCATED_HOST])
    record = harness.fails("stop-not-confirmed")
    assert harness.clock.monotonic() <= 24 * 60
    assert len(harness.clock.sleeps) == 48
    assert record["decision"] == "failed"
    assert record["nightlyDue"] is True
    assert record["stoppedResources"] == ["vm-sre-rancher"]
    assert record["labState"] == "partial"
    assert harness.event["error_code"] == "stop-not-confirmed"


def test_req_131_a_refused_stop_does_not_skip_the_other() -> None:
    """REQ-131.3, LRD-2, BR3.4: a refusal on the cluster does not skip the host, which is
    confirmed; the run records failed with stop-failed."""
    harness = Harness(
        stop_cluster=[RefusedError("AuthorizationFailed", 403)],
        read_host=[RUNNING_HOST, DEALLOCATED_HOST],
    )
    record = harness.fails("stop-failed")
    assert harness.client.calls.count("deallocate_host") == 1
    assert record["stoppedResources"] == ["vm-sre-rancher"]
    assert harness.clock.sleeps == [30]


def test_req_131_a_stop_already_under_way_counts_as_asked() -> None:
    """REQ-131.3, LRD-2: a 409, a stop already under way, counts as asked and is confirmed;
    a resource gone when asked is confirmed by its read."""
    harness = Harness(
        stop_cluster=["under-way"],
        deallocate_host=[AbsentError("ResourceNotFound", 404)],
        read_cluster=[RUNNING_CLUSTER, STOPPED_CLUSTER],
        read_host=[RUNNING_HOST, None],
    )
    outcome = harness.run()
    assert outcome.record.decision == "stopped"
    assert outcome.record.stopped_resources == ("aks-sre-lab", "vm-sre-rancher")


def test_req_131_a_failed_power_read_confirms_nothing_and_is_read_again() -> None:
    """REQ-131.3, LRD-2: a power-state read that fails is tried again at the next read."""
    harness = Harness(
        read_cluster=[RUNNING_CLUSTER, CallFailedError("ServiceUnavailable", 503), STOPPED_CLUSTER],
        read_host=[RUNNING_HOST, DEALLOCATED_HOST],
    )
    assert harness.run().record.decision == "stopped"
    assert harness.clock.sleeps == [30, 30]


def test_req_131_a_lease_changed_before_the_stop_is_decided_again() -> None:
    """REQ-131.10, LSC-2, LRD-2: the lease read again just before the stop; a changed ETag
    means a command wrote it, and the run decides again with it: here a keep, so no stop."""
    expired = LeaseDocument(
        keep_until=START - timedelta(minutes=1),
        set_at=START - timedelta(hours=2),
        etag='"1"',
    )
    kept = LeaseDocument(keep_until=START + timedelta(hours=2), set_at=START, etag='"2"')
    harness = Harness(read_lease=[expired, kept])
    outcome = harness.run()
    assert outcome.record.decision == "lease-active"
    assert not {"stop_cluster", "deallocate_host"} & set(harness.client.calls)
    assert outcome.record.lease_keep_until == START + timedelta(hours=2)


def test_req_131_a_lease_that_keeps_changing_fails_the_run() -> None:
    """REQ-131.10, LRD-8: a lease that changes under every read is not judged: no stop."""
    leases: list[object] = [LeaseDocument(etag=f'"{n}"', keep_until=None) for n in range(5)]
    harness = Harness(read_lease=leases)
    harness.fails("lease-unreadable")
    assert not {"stop_cluster", "deallocate_host"} & set(harness.client.calls)

    failing = Harness(read_lease=[None, CallFailedError("ServiceUnavailable", 503)])
    failing.fails("lease-unreadable")


def test_req_131_session_open_holds_the_lab_and_keeps_an_owed_stop() -> None:
    """REQ-131.4, BR3.2, BR3.3: an open session holds the lab up, even at the nightly check,
    whose stop stays owed for the next run."""
    yesterday = CarriedState(nightly_due=False, nightly_raised_for=TODAY_0300 - timedelta(days=1))
    harness = Harness(
        start=TODAY_0300 + timedelta(seconds=2),
        read_newest_run_record=[yesterday],
        count_open_sessions=[1],
    )
    outcome = harness.run()
    record = outcome.record
    assert (record.decision, record.trigger, record.nightly_due) == (
        "session-open",
        "nightly",
        True,
    )
    assert record.nightly_due_since == TODAY_0300
    assert record.open_sessions == 1


def test_req_131_the_nightly_check_stops_whatever_the_lease() -> None:
    """REQ-131.4, BR3.3: at the nightly check the lease does not hold the lab up; the stop
    starts within the decision's 2 minutes; once confirmed, nothing is owed."""
    yesterday = CarriedState(nightly_due=False, nightly_raised_for=TODAY_0300 - timedelta(days=1))
    kept = LeaseDocument(
        keep_until=TODAY_0300 + timedelta(hours=5), set_at=TODAY_0300 - timedelta(hours=4)
    )
    harness = Harness(
        start=TODAY_0300 + timedelta(seconds=2),
        read_newest_run_record=[yesterday],
        read_lease=[kept],
        read_cluster=[RUNNING_CLUSTER, STOPPED_CLUSTER],
        read_host=[RUNNING_HOST, DEALLOCATED_HOST],
    )
    record = harness.run().record
    assert (record.decision, record.trigger, record.nightly_due) == ("stopped", "nightly", False)
    assert record.nightly_raised_for == TODAY_0300
    assert record.nightly_due_since is None


def test_req_131_reads_cut_by_the_decision_deadline_record_decision_timeout() -> None:
    """REQ-131.3, LPD-5: no read starts after 2 minutes; a run still undecided then records
    decision-timeout and asks for no stop."""
    harness = Harness()
    harness.client.takes = 20.0
    record = harness.fails("decision-timeout")
    assert "stop_cluster" not in harness.client.calls
    assert record["error"] == "decision-timeout"

    late = Harness(read_cluster=[STOPPED_CLUSTER], read_host=[DEALLOCATED_HOST])
    late.client.takes = 16.0
    late_record = late.fails("decision-timeout")
    assert late.client.calls.count("list_group_resources") == 3
    assert late_record["decision"] == "failed"
    assert late_record["labState"] == "stopped"


def test_req_131_a_cluster_with_no_power_state_is_not_asked_and_not_confirmed() -> None:
    """REQ-131.3, LRD-2: only a Running cluster is asked to stop; one whose power state Azure
    did not give still counts as running, so the stop cannot be confirmed."""
    harness = Harness(
        read_cluster=[cluster(None)],
        read_host=[RUNNING_HOST, DEALLOCATED_HOST],
    )
    record = harness.fails("stop-not-confirmed")
    assert "stop_cluster" not in harness.client.calls
    assert record["stoppedResources"] == ["vm-sre-rancher"]


def test_req_131_a_record_that_cannot_be_written_fails_the_run_after_the_event() -> None:
    """REQ-131.17, LRD-8: the event carries record-write-failed, and the invocation fails,
    even for a run whose decision was not failed."""
    harness = Harness(
        read_cluster=[STOPPED_CLUSTER],
        read_host=[DEALLOCATED_HOST],
        create_run_record=[CallFailedError("ServiceUnavailable", 503)],
    )
    with pytest.raises(LabStopRunFailedError) as failed:
        harness.run()
    assert failed.value.code == "record-write-failed"
    assert harness.event["decision"] == "already-stopped"
    assert harness.event["error_code"] == "record-write-failed"


def test_req_130_hours_stopped_counts_from_the_last_run_that_saw_the_lab_running() -> None:
    """REQ-130.5, LSC-4: a stopped lab keeps the carried time it was last seen running, and
    the event carries the hours since; the first run to find it stopped starts the count."""
    seen = START - timedelta(hours=50)
    carried = CarriedState(
        nightly_due=False, nightly_raised_for=TODAY_0300, lab_last_running_at=seen
    )
    harness = Harness(
        read_newest_run_record=[carried],
        read_cluster=[STOPPED_CLUSTER],
        read_host=[DEALLOCATED_HOST],
    )
    record = harness.run().record
    assert record.lab_last_running_at == seen
    assert harness.event["hours_stopped"] == 50.0

    first = Harness(read_cluster=[STOPPED_CLUSTER], read_host=[DEALLOCATED_HOST])
    first_record = first.run().record
    assert first_record.lab_last_running_at == first_record.run_at
    assert first.event["hours_stopped"] == 0.0


def test_req_131_a_partial_lab_without_its_compute_reads_no_power_state() -> None:
    """REQ-131.10: groups left without the lab's own group: nothing to read or stop."""
    harness = Harness(list_groups=[frozenset({"rg-sre-lab-cae"})])
    outcome = harness.run()
    assert not {"read_cluster", "read_host"} & set(harness.client.calls)
    assert (outcome.record.decision, outcome.record.lab_state) == ("already-stopped", "partial")


def test_req_131_a_group_gone_between_reads_lists_nothing() -> None:
    """REQ-131.10: a group whose resources answer 404 was removed since the list: it holds
    nothing."""
    harness = Harness(
        list_group_resources=[None, AbsentError("ResourceGroupNotFound", 404), None],
        read_cluster=[STOPPED_CLUSTER],
        read_host=[DEALLOCATED_HOST],
    )
    assert harness.run().record.decision == "already-stopped"


def test_req_131_the_system_clock_is_utc_and_monotonic() -> None:
    """REQ-131.3: the real clock gives UTC times and a monotonic count for the deadlines."""
    clock = SystemClock()
    first = clock.monotonic()
    clock.sleep(0)
    assert clock.monotonic() >= first
    assert clock.now().utcoffset() == timedelta(0)
