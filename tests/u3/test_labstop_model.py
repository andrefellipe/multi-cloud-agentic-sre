"""The stop job's data model, ``agents/labstop/model.py`` (LOD-2, LSC-4; plan Step 19).

The run record's schema is closed: LOD-2's fields under LOD-2's names, codes from
fixed sets, and no room for an ID, an address or a message. The lease and the
newest record are read as the job reads them: unknown fields ignored, and a
document the job cannot judge refused.
"""

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from pydantic import ValidationError

from agents.labstop.model import (
    DECISIONS,
    EVENT_ERRORS,
    LAB_STATES,
    LEFTOVER_REASONS,
    RECORD_ERRORS,
    RECORD_WRITE_FAILED,
    TIME_BILLED_TYPES,
    TRIGGERS,
    CarriedState,
    ComputeResource,
    LabReading,
    LabResource,
    LeaseDocument,
    RunRecord,
    StillBilling,
    same_type,
    slot_of,
)

START = datetime(2026, 12, 28, 3, 0, 4, 123_000, tzinfo=UTC)
NIGHTLY = datetime(2026, 12, 28, 3, 0, tzinfo=UTC)

LOD_2_FIELDS = {
    "id",
    "day",
    "slot",
    "runAt",
    "durationSeconds",
    "trigger",
    "decision",
    "labState",
    "leaseKeepUntil",
    "openSessions",
    "nightlyDue",
    "nightlyDueSince",
    "nightlyRaisedFor",
    "staleInProgressMark",
    "labLastRunningAt",
    "stoppedResources",
    "stillBilling",
    "error",
}
"""LOD-2's table, field by field."""

CARRIED = ("trigger", "nightlyDue", "nightlyDueSince", "nightlyRaisedFor", "labLastRunningAt")


def record(**changes: Any) -> RunRecord:
    """A nightly run that stopped the lab, with ``changes`` applied."""
    fields: dict[str, Any] = {
        **RunRecord.names(START),
        "run_at": START,
        "duration_seconds": 312.25,
        "trigger": "nightly",
        "decision": "stopped",
        "lab_state": "stopped",
        "lease_keep_until": START + timedelta(hours=1),
        "open_sessions": 0,
        "nightly_due": False,
        "nightly_raised_for": NIGHTLY,
        "stale_in_progress_mark": False,
        "lab_last_running_at": START,
        "stopped_resources": ("aks-sre-lab", "vm-sre-rancher"),
        "still_billing": (
            StillBilling(
                name="graf-sre-lab",
                type="Microsoft.Dashboard/grafana",
                resource_group="rg-sre-lab-env",
                reason="cannot-be-stopped",
            ),
        ),
    }
    fields.update(changes)
    return RunRecord(**fields)


def test_req_131_record_carries_lod_2_fields_under_their_names() -> None:
    """REQ-131.17, BR3.7: one record per run, with LOD-2's fields and no other.

    ``id`` is the run's start, ``day`` its UTC date (the partition key) and ``slot``
    its hour. Times are written in the contracts' one form.
    """
    document = record(error=None).to_document()
    assert set(document) == LOD_2_FIELDS - {"error", "nightlyDueSince"}
    failed = record(
        decision="failed",
        error="stop-not-confirmed",
        nightly_due=True,
        nightly_due_since=NIGHTLY,
        lab_state="partial",
    ).to_document()
    assert set(failed) == LOD_2_FIELDS
    assert (failed["nightlyDue"], failed["nightlyDueSince"]) == (True, "2026-12-28T03:00:00.000Z")
    assert document["id"] == document["runAt"] == "2026-12-28T03:00:04.123Z"
    assert document["day"] == "2026-12-28"
    assert document["slot"] == "2026-12-28T03:00:00.000Z"
    assert document["nightlyRaisedFor"] == "2026-12-28T03:00:00.000Z"
    assert document["stillBilling"] == [
        {
            "name": "graf-sre-lab",
            "type": "Microsoft.Dashboard/grafana",
            "resourceGroup": "rg-sre-lab-env",
            "reason": "cannot-be-stopped",
        }
    ]
    assert document["stoppedResources"] == ["aks-sre-lab", "vm-sre-rancher"]
    assert slot_of(START) == NIGHTLY


def test_req_131_record_codes_are_the_design_sets() -> None:
    """REQ-131.17, REQ-131.14: decisions, triggers, states and codes are LOD-2's, closed.

    ``records-unreadable`` is the newest record that could not be read (LRD-1), and
    ``record-write-failed`` reaches the event only, never a record (LRD-8).
    """
    assert {
        "stopped",
        "already-stopped",
        "lab-absent",
        "in-progress",
        "lease-active",
        "session-open",
        "failed",
    } == DECISIONS
    assert {"hourly", "nightly"} == TRIGGERS
    assert {"absent", "running", "stopped", "partial", "unknown"} == LAB_STATES
    assert {
        "lease-unreadable",
        "lab-unreadable",
        "ledger-unreadable",
        "records-unreadable",
        "stop-failed",
        "stop-not-confirmed",
        "decision-timeout",
    } == RECORD_ERRORS
    assert RECORD_WRITE_FAILED not in RECORD_ERRORS
    assert RECORD_ERRORS | {RECORD_WRITE_FAILED} == EVENT_ERRORS
    assert {"still-present", "cannot-be-stopped", "kept-running"} <= LEFTOVER_REASONS
    assert len(TIME_BILLED_TYPES) == 13
    for value, field in [
        ("paused", "decision"),
        ("weekly", "trigger"),
        ("halted", "lab_state"),
        (RECORD_WRITE_FAILED, "error"),
        ("AuthorizationFailed", "error"),
    ]:
        changes: dict[str, Any] = {field: value}
        if field == "error":
            changes["decision"] = "failed"
        with pytest.raises(ValidationError):
            record(**changes)


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"comment": "an incident's text"}, "Extra inputs are not permitted"),
        ({"day": "2026-12-27"}, "id, day and slot are the run's start"),
        ({"decision": "failed"}, "a failed run carries an error code"),
        ({"error": "stop-failed"}, "a failed run carries an error code"),
        ({"trigger": None}, "trigger, nightlyDue and nightlyRaisedFor come together"),
        ({"nightly_due": True}, "nightlyDueSince is set exactly while nightlyDue holds"),
        ({"lab_state": "absent"}, "lists nothing still billing"),
        ({"decision": "lease-active"}, "only a run that asked for a stop names"),
        ({"open_sessions": -1}, "greater than or equal to 0"),
        ({"duration_seconds": -0.5}, "greater than or equal to 0"),
    ],
)
def test_req_103_record_refuses_what_lod_2_does_not_hold(
    changes: dict[str, Any], message: str
) -> None:
    """REQ-103.5, BR8.1: no field outside LOD-2's, and no record that contradicts itself."""
    with pytest.raises(ValidationError, match=message):
        record(**changes)


def test_req_131_record_of_a_run_that_could_not_read_the_records_carries_no_state() -> None:
    """REQ-131.17, LSC-4: a run that could not read the newest record leaves the carried fields
    and the trigger out, and the next run reads past it."""
    failed = RunRecord(
        **RunRecord.names(START),
        run_at=START,
        duration_seconds=1.0,
        decision="failed",
        lab_state="unknown",
        error="records-unreadable",
    )
    document = failed.to_document()
    assert not set(CARRIED) & set(document)
    assert document["error"] == "records-unreadable"
    with pytest.raises(ValidationError, match="only a failed run leaves the carried fields out"):
        RunRecord(
            **RunRecord.names(START),
            run_at=START,
            duration_seconds=1.0,
            decision="lab-absent",
            lab_state="absent",
        )
    with pytest.raises(ValidationError, match="leaves every carried field out"):
        RunRecord(
            **RunRecord.names(START),
            run_at=START,
            duration_seconds=1.0,
            decision="failed",
            lab_state="unknown",
            error="records-unreadable",
            lab_last_running_at=START,
        )


def test_req_130_hours_stopped_counts_from_the_last_time_the_lab_ran() -> None:
    """REQ-130.5, LOD-3: ``hoursStopped`` while the lab is stopped, from ``labLastRunningAt``."""
    assert record().hours_stopped == 0.0
    earlier = record(lab_last_running_at=START - timedelta(hours=49, minutes=30))
    assert earlier.hours_stopped == 49.5
    assert record(lab_state="partial").hours_stopped is None
    assert record(lab_last_running_at=None).hours_stopped is None


def test_req_131_lease_is_read_as_the_job_reads_it() -> None:
    """REQ-131.12, LSC-4: the lease document, with Cosmos DB's fields and your commands'
    other fields ignored, its ETag kept, and a mark known by its presence."""
    lease = LeaseDocument.model_validate(
        {
            "id": "lab",
            "keepUntil": "2026-12-28T05:00:00.000Z",
            "setBy": "rebuild",
            "setAt": "2026-12-28T03:00:00.000Z",
            "inProgress": {"command": "start", "runId": "a1b2"},
            "inProgressSince": "2026-12-28T02:50:00.000Z",
            "inProgressRefreshedAt": "2026-12-28T02:55:00.000Z",
            "_etag": '"0000-etag"',
            "_rid": "x",
            "_ts": 1,
        }
    )
    assert lease.keep_until == datetime(2026, 12, 28, 5, tzinfo=UTC)
    assert lease.etag == '"0000-etag"'
    assert lease.mark_set
    no_marks: tuple[object, ...] = (None, "", "none", " None ", {}, [], False)
    for mark in no_marks:
        assert not LeaseDocument(in_progress=mark).mark_set
    assert LeaseDocument(in_progress="rebuild a1b2", in_progress_refreshed_at=START).mark_set
    assert LeaseDocument.model_validate({"id": "lab"}).keep_until is None


@pytest.mark.parametrize(
    ("document", "message"),
    [
        ({"keepUntil": "2026-12-28T05:00:00.000Z"}, "keepUntil comes with its setAt"),
        ({"inProgress": "start a1b2"}, "a mark comes with its inProgressRefreshedAt"),
        ({"keepUntil": "tomorrow", "setAt": "2026-12-28T03:00:00.000Z"}, "keep_until|keepUntil"),
        ({"setAt": "2026-12-28T03:00:00"}, "timezone"),
    ],
)
def test_req_131_lease_the_job_cannot_judge_is_refused(
    document: dict[str, Any], message: str
) -> None:
    """REQ-131.10, LRD-8: a lease without its setAt, or a mark without its refresh time,
    is refused, so the run fails with ``lease-unreadable`` and stops nothing."""
    with pytest.raises(ValidationError, match=message):
        LeaseDocument.model_validate(document)


def test_req_131_carried_state_reads_the_newest_record() -> None:
    """REQ-131.7, LSC-4: the newest record's carried fields, and nightlyDueSince exactly
    while nightlyDue holds."""
    state = CarriedState.model_validate(
        {
            "runAt": "2026-12-28T02:00:00.000Z",
            "nightlyDue": True,
            "nightlyDueSince": "2026-12-27T03:00:00.000Z",
            "nightlyRaisedFor": "2026-12-27T03:00:00.000Z",
            "labLastRunningAt": "2026-12-27T22:00:00.000Z",
        }
    )
    assert state.nightly_due
    assert state.nightly_due_since == datetime(2026, 12, 27, 3, tzinfo=UTC)
    with pytest.raises(ValidationError, match="nightlyDueSince is set exactly"):
        CarriedState.model_validate(
            {"nightlyDue": True, "nightlyRaisedFor": "2026-12-27T03:00:00.000Z"}
        )
    with pytest.raises(ValidationError):
        CarriedState.model_validate({"nightlyDue": "yes", "nightlyRaisedFor": "x"})


def test_req_131_what_runs_follows_the_power_states() -> None:
    """REQ-131.10, LRD-1: the cluster runs unless Stopped; the host runs unless deallocated,
    so a host only powered off still counts as running; a state Azure did not give counts
    as running. Only a Running cluster is asked to stop."""
    cluster = ComputeResource("aks-sre-lab", "aks-cluster", "Running")
    assert cluster.runs
    assert cluster.askable
    assert not ComputeResource("aks-sre-lab", "aks-cluster", "Stopped").runs
    unknown = ComputeResource("aks-sre-lab", "aks-cluster", None)
    assert unknown.runs
    assert not unknown.askable
    for code in ("PowerState/running", "PowerState/stopped", "PowerState/deallocating", None):
        host = ComputeResource("vm-sre-rancher", "virtual-machine", code)
        assert host.runs
        assert host.askable
    assert not ComputeResource("vm-sre-rancher", "virtual-machine", "PowerState/deallocated").runs


def test_req_131_lab_state_is_the_entity_state() -> None:
    """REQ-131.10, LabLayer: running when both run, stopped when neither does, partial
    otherwise, a missing one included; a partial lab with anything running runs (BR3.1)."""
    running_cluster = ComputeResource("aks-sre-lab", "aks-cluster", "Running")
    stopped_cluster = ComputeResource("aks-sre-lab", "aks-cluster", "Stopped")
    running_host = ComputeResource("vm-sre-rancher", "virtual-machine", "PowerState/running")
    stopped_host = ComputeResource("vm-sre-rancher", "virtual-machine", "PowerState/deallocated")
    assert LabReading(running_cluster, running_host).state == "running"
    assert LabReading(stopped_cluster, stopped_host).state == "stopped"
    assert not LabReading(stopped_cluster, stopped_host).runs
    assert LabReading(stopped_cluster, running_host).state == "partial"
    assert LabReading(stopped_cluster, running_host).runs
    assert LabReading(None, stopped_host).state == "partial"
    assert not LabReading(None, stopped_host).runs
    assert LabReading(None, None).state == "partial"


def test_req_131_time_billed_types_compare_without_case() -> None:
    """REQ-131.10, BR3.4: Azure compares resource types without case."""
    assert same_type("microsoft.compute/DISKS", "Microsoft.Compute/disks")
    assert LabResource("d", "microsoft.compute/disks", "rg").bills_hourly
    assert not LabResource("k", "Microsoft.KeyVault/vaults", "rg").bills_hourly
