"""What the stop job reads and writes (observability design LOD-2, scalability design LSC-4).

The job keeps nothing between runs. Each hour it reads the lab, the lease document
and the newest run record afresh, and writes one run record (BR3.7). This module
holds the shapes of those, and the closed sets of codes that the record and the
job's event share (LOD-3).

**What the job reads**

- :class:`ComputeResource`: the cluster or the Rancher host, with Azure's own
  power-state code. The cluster runs unless its power state is ``Stopped``. The
  host runs unless it is ``PowerState/deallocated``: a host that is only powered
  off still bills for its compute, so it counts as running (LRD-1).
- :class:`LabResource`: one resource of a lab group, by name, type and group.
- :class:`LabReading`: the two compute resources and each lab group's resources.
- :class:`LeaseDocument`: the lease document ``lab``, as the job reads it: the
  keep-until time, when it was set, and the in-progress mark with its last
  refresh. Your commands own the document's full shape. The job ignores the
  fields it does not read, and refuses a document it cannot judge, so it stops
  nothing on a lease it does not understand (LRD-8).
- :class:`CarriedState`: what the newest run record carries forward (LSC-2, LSC-4).

**What the job writes**

- :class:`RunRecord`: one per run. Its schema is closed: names, codes, counts and
  times only, so no field can carry an ID from Azure, an address or incident text
  (BR8.1, LSD-7).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Annotated, Any, Final, Literal, Self, TypedDict, get_args

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictInt,
    model_validator,
)
from pydantic.alias_generators import to_camel

from agents.contracts.common import Instant, format_instant

Decision = Literal[
    "stopped",
    "already-stopped",
    "lab-absent",
    "in-progress",
    "lease-active",
    "session-open",
    "failed",
]
"""What a run decided: BR3.1's values (LOD-2)."""
DECISIONS: Final[frozenset[str]] = frozenset(get_args(Decision))

Trigger = Literal["hourly", "nightly"]
"""``nightly`` for the run that raised the nightly stop, otherwise ``hourly`` (LSC-2)."""
TRIGGERS: Final[frozenset[str]] = frozenset(get_args(Trigger))

LabState = Literal["absent", "running", "stopped", "partial", "unknown"]
"""The lab as the run last read it; ``unknown`` when it was not read (LOD-2)."""
LAB_STATES: Final[frozenset[str]] = frozenset(get_args(LabState))

RecordError = Literal[
    "lease-unreadable",
    "lab-unreadable",
    "ledger-unreadable",
    "records-unreadable",
    "stop-failed",
    "stop-not-confirmed",
    "decision-timeout",
]
"""Why a run failed, as its record says: a code, never an SDK's message (LOD-2, LSD-7).

``records-unreadable`` is the newest run record that could not be read (LRD-1).
"""
RECORD_ERRORS: Final[frozenset[str]] = frozenset(get_args(RecordError))

RECORD_WRITE_FAILED: Final = "record-write-failed"
"""The event's code when the run's record could not be written (LRD-8). No record carries it."""

EventError = Literal[RecordError, "record-write-failed"]
"""The event's ``errorCode``: a record's code, or ``record-write-failed`` (LOD-3)."""
EVENT_ERRORS: Final[frozenset[str]] = frozenset(get_args(EventError))

LeftoverReason = Literal[
    "still-present",
    "cannot-be-stopped",
    "kept-running",
    "soft-deleted",
    "purge-protected",
    "untagged-in-lab-group",
    "delete-failed",
]
"""Why something still bills (``entities.md``, LeftoverResource). The job uses the first three."""
LEFTOVER_REASONS: Final[frozenset[str]] = frozenset(get_args(LeftoverReason))

TIME_BILLED_TYPES: Final = frozenset(
    {
        "Microsoft.ContainerService/managedClusters",
        "Microsoft.Compute/virtualMachines",
        "Microsoft.Compute/virtualMachineScaleSets",
        "Microsoft.Compute/disks",
        "Microsoft.Network/publicIPAddresses",
        "Microsoft.Network/loadBalancers",
        "Microsoft.Network/natGateways",
        "Microsoft.Network/bastionHosts",
        "Microsoft.Network/virtualNetworkGateways",
        "Microsoft.Network/azureFirewalls",
        "Microsoft.Dashboard/grafana",
        "Microsoft.App/managedEnvironments",
        "Microsoft.App/containerApps",
    }
)
"""The types that bill for every hour they exist (``entities.md``, TimeBilledType)."""
_TIME_BILLED: Final = frozenset(name.casefold() for name in TIME_BILLED_TYPES)

CLUSTER_TYPE: Final = "Microsoft.ContainerService/managedClusters"
HOST_TYPE: Final = "Microsoft.Compute/virtualMachines"
SCALE_SET_TYPE: Final = "Microsoft.Compute/virtualMachineScaleSets"
KEPT_RUNNING_TYPES: Final = frozenset(
    {"Microsoft.App/managedEnvironments", "Microsoft.App/containerApps"}
)
"""The read server and its environment: they keep running, since the job holds no right on them."""

CLUSTER_RUNNING: Final = "Running"
CLUSTER_STOPPED: Final = "Stopped"
"""The cluster's ``powerState.code`` values (azure-mgmt-containerservice, ``Code``)."""
HOST_DEALLOCATED: Final = "PowerState/deallocated"
"""The host's instance-view status when it bills no compute. Every other power state bills."""
POWER_STATE_PREFIX: Final = "PowerState/"

LEASE_ID: Final = "lab"
"""The lease document's ID and partition key: the container holds this one document (LSC-4)."""

ComputeKind = Literal["aks-cluster", "virtual-machine"]


def same_type(left: str, right: str) -> bool:
    """Whether two Azure resource types are the same: Azure compares them without case."""
    return left.casefold() == right.casefold()


@dataclass(frozen=True)
class ComputeResource:
    """The cluster or the Rancher host, as one read found it (ComputeResourceRef)."""

    name: str
    kind: ComputeKind
    power_code: str | None
    """Azure's code: the cluster's ``powerState.code``, or the host's ``PowerState/...``
    status from its instance view. None when Azure gave none."""

    @property
    def runs(self) -> bool:
        """Whether it bills for its compute. A state Azure did not give counts as running."""
        code = (self.power_code or "").casefold()
        if self.kind == "aks-cluster":
            return code != CLUSTER_STOPPED.casefold()
        return code != HOST_DEALLOCATED.casefold()

    @property
    def askable(self) -> bool:
        """Whether a stop is asked of it (LRD-2): the cluster when it is ``Running``, the host
        until it is deallocated."""
        if self.kind == "aks-cluster":
            return (self.power_code or "").casefold() == CLUSTER_RUNNING.casefold()
        return self.runs


@dataclass(frozen=True)
class LabResource:
    """One resource in a lab group: its name, type and group, and nothing else (BR8.1)."""

    name: str
    type: str
    resource_group: str

    @property
    def bills_hourly(self) -> bool:
        return self.type.casefold() in _TIME_BILLED


@dataclass(frozen=True)
class LabReading:
    """What a run read of a lab whose groups exist: the two compute resources and the resources
    of each lab group. A resource the run found absent is None."""

    cluster: ComputeResource | None
    host: ComputeResource | None
    resources: tuple[LabResource, ...] = ()

    @property
    def runs(self) -> bool:
        """Whether anything the job can stop still runs (BR3.1: a partial lab counts as running)."""
        return any(resource is not None and resource.runs for resource in (self.cluster, self.host))

    @property
    def state(self) -> LabState:
        """``running`` when both run, ``stopped`` when neither does, ``partial`` otherwise,
        such as one of the two missing (``entities.md``, LabLayer)."""
        if self.cluster is None or self.host is None:
            return "partial"
        if self.cluster.runs and self.host.runs:
            return "running"
        if not self.cluster.runs and not self.host.runs:
            return "stopped"
        return "partial"


class _Shape(BaseModel):
    """Field names as the documents spell them (``keepUntil``), and Python's in the code."""

    model_config = ConfigDict(
        alias_generator=to_camel,
        validate_by_alias=True,
        validate_by_name=True,
        serialize_by_alias=True,
        frozen=True,
    )


class LeaseDocument(_Shape):
    """The lease document ``lab``, as the job reads it (LSC-4, ``entities.md`` LabLease).

    Unknown fields, Cosmos DB's own among them, are ignored. A document whose
    keep-until time comes without its ``setAt``, or whose mark comes without its
    last refresh, is refused: the job could not tell whether a nightly stop is
    still owed, or whether a command is at work.
    """

    model_config = ConfigDict(extra="ignore")

    keep_until: Instant | None = None
    set_at: Instant | None = None
    in_progress: Any = None
    """The mark: the command at work and its run ID, in the shape your commands write.
    The job reads only whether it is set."""
    in_progress_refreshed_at: Instant | None = None
    etag: str | None = Field(default=None, alias="_etag")
    """Cosmos DB's version of the document: a changed one means someone wrote it (LRD-2)."""

    @property
    def mark_set(self) -> bool:
        """Whether a command's mark is on the document: anything but nothing, empty or ``none``."""
        value = self.in_progress
        if value is None or value is False:
            return False
        if isinstance(value, str):
            return value.strip().casefold() not in {"", "none"}
        if isinstance(value, dict | list):
            return bool(value)
        return True

    @model_validator(mode="after")
    def _judgeable(self) -> Self:
        if self.keep_until is not None and self.set_at is None:
            raise ValueError("a lease's keepUntil comes with its setAt")
        if self.mark_set and self.in_progress_refreshed_at is None:
            raise ValueError("a mark comes with its inProgressRefreshedAt")
        return self


class CarriedState(_Shape):
    """What a run record carries to the next run (LSC-2, LSC-4)."""

    model_config = ConfigDict(extra="ignore")

    nightly_due: StrictBool
    """Whether a nightly stop is owed (BR3.3)."""
    nightly_due_since: Instant | None = None
    """The nightly time it has been owed since, while it is owed."""
    nightly_raised_for: Instant
    """The last nightly time it was raised for."""
    lab_last_running_at: Instant | None = None
    """When a run last saw anything of the lab running, for the stopped-lab reminder."""

    @model_validator(mode="after")
    def _owed_since(self) -> Self:
        if self.nightly_due != (self.nightly_due_since is not None):
            raise ValueError("nightlyDueSince is set exactly while nightlyDue holds")
        return self


class StillBilling(_Shape):
    """One resource still billing by the hour after a run (BR3.4): name, type, group, reason."""

    model_config = ConfigDict(extra="forbid")

    name: Annotated[str, Field(min_length=1)]
    type: Annotated[str, Field(min_length=1)]
    resource_group: Annotated[str, Field(min_length=1)]
    reason: LeftoverReason


def slot_of(run_at: datetime) -> datetime:
    """The hour a run belongs to: its start, cut to the hour, in UTC."""
    return run_at.replace(minute=0, second=0, microsecond=0)


class RunNames(TypedDict):
    """A run's ``id``, ``day`` and ``slot``, all from its start."""

    id: str
    day: str
    slot: str


class RunRecord(_Shape):
    """One run of the stop job, as written to ``lab-stop-runs`` (LOD-2, BR3.7; StopRun).

    ``id`` is the run's start, which also names it; ``day`` is its UTC date, the
    partition key; ``slot`` is the hour it belongs to. The four carried fields and
    the trigger are left out when the run could not read the newest record, and
    such a run has failed (LSC-4).
    """

    model_config = ConfigDict(extra="forbid")

    id: str
    day: str
    slot: str
    run_at: Instant
    duration_seconds: Annotated[float, Field(ge=0)]
    trigger: Trigger | None = None
    decision: Decision
    lab_state: LabState
    lease_keep_until: Instant | None = None
    open_sessions: Annotated[StrictInt, Field(ge=0)] | None = None
    nightly_due: StrictBool | None = None
    nightly_due_since: Instant | None = None
    nightly_raised_for: Instant | None = None
    stale_in_progress_mark: StrictBool = False
    lab_last_running_at: Instant | None = None
    stopped_resources: tuple[str, ...] = ()
    still_billing: tuple[StillBilling, ...] = ()
    error: RecordError | None = None

    @classmethod
    def names(cls, run_at: datetime) -> RunNames:
        """The ``id``, ``day`` and ``slot`` of the run that started at ``run_at``."""
        return RunNames(
            id=format_instant(run_at),
            day=format_instant(run_at)[:10],
            slot=format_instant(slot_of(run_at)),
        )

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if RunNames(id=self.id, day=self.day, slot=self.slot) != self.names(self.run_at):
            raise ValueError("id, day and slot are the run's start, its date and its hour")
        if (self.decision == "failed") != (self.error is not None):
            raise ValueError("a failed run carries an error code, and only a failed run does")
        carried = (self.trigger, self.nightly_due, self.nightly_raised_for)
        if any(value is None for value in carried):
            if any(value is not None for value in carried):
                raise ValueError("trigger, nightlyDue and nightlyRaisedFor come together")
            if self.decision != "failed":
                raise ValueError("only a failed run leaves the carried fields out")
            if self.nightly_due_since is not None or self.lab_last_running_at is not None:
                raise ValueError("a run that carries no state leaves every carried field out")
        elif bool(self.nightly_due) != (self.nightly_due_since is not None):
            raise ValueError("nightlyDueSince is set exactly while nightlyDue holds")
        if self.lab_state in ("absent", "unknown") and self.still_billing:
            raise ValueError("a lab that is absent or was not read lists nothing still billing")
        if self.stopped_resources and self.decision not in ("stopped", "failed"):
            raise ValueError("only a run that asked for a stop names what it stopped")
        return self

    @property
    def hours_stopped(self) -> float | None:
        """Hours since a run last saw the lab running, while the lab is stopped (LOD-3, AR-4)."""
        if self.lab_state != "stopped" or self.lab_last_running_at is None:
            return None
        seconds = (self.run_at - self.lab_last_running_at).total_seconds()
        return round(max(seconds, 0.0) / 3600, 2)

    def to_document(self) -> dict[str, Any]:
        """The record as the container stores it: the fields that are set, under LOD-2's names."""
        document: dict[str, Any] = self.model_dump(mode="json", by_alias=True, exclude_none=True)
        return document
