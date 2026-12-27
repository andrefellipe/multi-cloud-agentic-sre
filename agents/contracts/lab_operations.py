"""The lab's operating settings: one JSON file, read by the lab tool, the stop job and Terraform.

``infra/azure/lab-operations.json`` holds every number u3's requirements set, so
none is written in code (REQ-131.6, ``scalability-design.md`` LSC-1). Its nine
sections:

- ``lab``: the names of the lab's three resource groups, its cluster and its host;
- ``lease``: the idle period that rebuild, start and a bare keep set, and the
  durations keep accepts (BR2.1, BR2.3);
- ``mark``: how often a command at work refreshes its in-progress mark, when it
  takes its own mark for lost, and when anyone takes it for stale (REQ-131.12,
  LRD-4);
- ``job``: the stop job's schedule, its nightly time, its time limits, and the
  retry policy of LRD-3, which the tool shares (REQ-131.3, REQ-131.11);
- ``waits``: the wait limits of LPD-2, the status reads of LPD-4 and the limit on
  your yes (REQ-025.2, REQ-025.3, REQ-131.2, REQ-131.5, REQ-131.13);
- ``notices``: when the stopped-lab reminder first comes, and how often after
  (REQ-130.5);
- ``records``: when the job's run records expire (REQ-131.17);
- ``targets``: the soft targets of rebuild, start and teardown (REQ-025.1,
  REQ-131.2, REQ-026.1);
- ``costs``: the stopped lab's daily cost, for the reminder's text, and the
  registry's daily charge, for status.

There are two ways in. The tool reads the whole file with
:meth:`LabOperations.from_file`. The stop job reads the ``lab``, ``mark`` and
``job`` sections from its app setting ``LAB_SETTINGS`` with
:meth:`JobSettings.from_environ`; the permanent root writes that setting as
``jsonencode()`` of the same three sections, which :meth:`JobSettings.to_app_setting`
reproduces. The job's timer reads ``job.schedule`` from a second app setting,
``LAB_STOP_SCHEDULE``, which the permanent root fills from the same file.

Unlike the message contracts, which ignore unknown fields, these settings refuse
an unknown key and a key given twice: a misspelt key would leave a limit at a
value nobody chose. Every number is an integer in the unit its key names, except
the two costs, which are US dollars with at most two decimals. Each is checked
against the bounds and the orderings the design states. Nothing here is private:
the names are those the repository's Terraform already gives the lab.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import UTC, time
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Any, Final, Self

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    PositiveInt,
    ValidationError,
    model_validator,
)

from agents.contracts.settings import SettingsError, require_setting

SETTINGS_FILE: Final = Path("infra/azure/lab-operations.json")
"""The settings file, from the repository's root."""

APP_SETTING: Final = "LAB_SETTINGS"
"""The stop job's app setting that holds the ``lab``, ``mark`` and ``job`` sections."""

SCHEDULE_APP_SETTING: Final = "LAB_STOP_SCHEDULE"
"""The stop job's app setting that holds ``job.schedule``, which its timer names as ``%...%``."""

JOB_SECTIONS: Final = ("lab", "mark", "job")
"""The sections the stop job reads, in its app setting."""

NON_LAB_GROUPS: Final = frozenset({"rg-sre-lab", "rg-sre-lab-state"})
"""The permanent layer's group and the bootstrap's. A lab group is never one of them (BR4.1)."""

FUNCTION_TIMEOUT_MINUTES: Final = 30
"""The stop job's function timeout in its ``host.json``. A run ends before it (LPD-5)."""

KEEP_CEILING_MINUTES: Final = 24 * 60
"""The longest keep that can count: the nightly stop ignores the lease (BR3.3)."""

MARK_CEILING_MINUTES: Final = 60
"""The latest a mark may go stale: a dead command holds back at most one hourly run."""

STATUS_CEILING_SECONDS: Final = 60
"""Status prints within a minute (REQ-131.5), so its reads end before that."""

SLO_WINDOW_DAYS: Final = 30
"""REQ-131.9's rolling window, measured from the run records, which must outlive it."""

LabName = Annotated[str, Field(pattern=r"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$")]
"""A lab resource's name: lowercase letters, digits and inner hyphens, at most 63 characters.

Narrower than Azure allows, and wide enough for every name in the lab. A group's
name is written into role assignment scopes (``/resourceGroups/<name>``), so it can
hold no ``/``, ``.`` or space.
"""

NcrontabSchedule = Annotated[str, Field(pattern=r"^[0-9A-Za-z*/,-]+( [0-9A-Za-z*/,-]+){5}$")]
"""An Azure Functions NCRONTAB expression: six fields, the seconds first, in UTC."""

UtcTimeOfDay = Annotated[str, Field(pattern=r"^([01][0-9]|2[0-3]):[0-5][0-9]$")]
"""A time of day as ``HH:MM``, on the 24-hour clock."""


def _amount_from_json_number(value: object) -> Decimal:
    """Take a JSON number as an exact decimal, and refuse text or a flag in its place.

    Strict parsing would take ``"0.17"`` for a decimal; every number in the file
    is a JSON number, as Terraform reads it.
    """
    if isinstance(value, Decimal):
        return value
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ValueError("an amount must be a JSON number")
    return Decimal(str(value))


Usd = Annotated[
    Decimal,
    BeforeValidator(_amount_from_json_number),
    Field(ge=0, max_digits=7, decimal_places=2),
]
"""An amount in US dollars, with at most two decimals."""


class LabSettingsError(SettingsError):
    """The lab settings cannot be read or are invalid. The message names where they came from."""


class _DuplicateKeyError(ValueError):
    """A JSON object gives the same key twice."""

    def __init__(self, key: str) -> None:
        super().__init__(key)
        self.key = key


class SettingsSection(BaseModel):
    """A part of the lab settings: immutable, strict about types, and closed to unknown keys."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


class LabGroups(SettingsSection):
    """The lab's three resource groups (``entities.md``, LabLayer)."""

    env: LabName
    """The lab's own group: the network, the cluster, the Rancher host, Grafana, the read server."""
    aks_nodes: LabName
    """The cluster's node group, which AKS manages."""
    cae: LabName
    """The Container Apps environment's infrastructure group, which Azure manages."""

    @model_validator(mode="after")
    def _three_lab_groups(self) -> Self:
        names = self.names()
        if len(set(names)) != len(names):
            raise ValueError("the three lab groups need three different names")
        if NON_LAB_GROUPS.intersection(names):
            raise ValueError("a lab group cannot be the permanent layer's or the bootstrap's group")
        return self

    def names(self) -> tuple[str, str, str]:
        """The three names, in the order ``env``, ``aks_nodes``, ``cae``."""
        return (self.env, self.aks_nodes, self.cae)


class LabSection(SettingsSection):
    """The ``lab`` section: what the lab's resources are called."""

    groups: LabGroups
    cluster: LabName
    """The AKS cluster, which the job stops and start starts."""
    host: LabName
    """The Rancher host, which the job deallocates and start starts."""


class LeaseSection(SettingsSection):
    """The ``lease`` section: how long a running lab is kept up (REQ-131.6, BR2.1, BR2.3)."""

    idle_minutes: PositiveInt
    """The idle period: what rebuild, start and a bare keep add to now."""
    keep_min_minutes: PositiveInt
    """The shortest duration keep accepts."""
    keep_max_minutes: Annotated[int, Field(ge=1, le=KEEP_CEILING_MINUTES)]
    """The longest duration keep accepts."""

    @model_validator(mode="after")
    def _idle_is_a_keep(self) -> Self:
        if not self.keep_min_minutes <= self.idle_minutes <= self.keep_max_minutes:
            raise ValueError(
                "idle_minutes must lie between keep_min_minutes and keep_max_minutes, "
                "since a bare keep sets it"
            )
        return self


class MarkSection(SettingsSection):
    """The ``mark`` section: the in-progress mark's clock (REQ-131.12, BR2.6, LRD-4)."""

    refresh_minutes: PositiveInt
    """How often a command at work refreshes its mark."""
    lost_after_minutes: PositiveInt
    """A command whose mark has gone this long without a refresh stops at its next step."""
    stale_after_minutes: Annotated[int, Field(ge=1, le=MARK_CEILING_MINUTES)]
    """A mark not refreshed for this long belongs to a command that died."""

    @model_validator(mode="after")
    def _refreshed_before_lost_before_stale(self) -> Self:
        if not self.refresh_minutes < self.lost_after_minutes < self.stale_after_minutes:
            raise ValueError(
                "the mark needs refresh_minutes < lost_after_minutes < stale_after_minutes"
            )
        return self


class RetryPolicy(SettingsSection):
    """LRD-3's retries, the job's and the tool's alike (REQ-131.11).

    Only HTTP 429, a 5xx status, a dropped connection or a timeout is tried
    again, after a jittered wait that grows from the base up to the cap.
    """

    attempts: Annotated[int, Field(ge=1, le=3)]
    """Attempts in all, the first included: at most 3 (REQ-131.11)."""
    backoff_base_seconds: PositiveInt
    backoff_max_seconds: PositiveInt

    @model_validator(mode="after")
    def _base_within_cap(self) -> Self:
        if self.backoff_base_seconds > self.backoff_max_seconds:
            raise ValueError("backoff_base_seconds must not exceed backoff_max_seconds")
        return self


class JobSection(SettingsSection):
    """The ``job`` section: when the stop job runs and how long it may take.

    REQ-131.3, REQ-131.4 and REQ-131.6; LPD-5 places the limits in a run.
    """

    schedule: NcrontabSchedule
    """The timer's schedule, in UTC: ``0 0 * * * *`` is every hour on the hour."""
    nightly_time_utc: UtcTimeOfDay
    """The nightly time: the first run at or after it raises the nightly stop (BR3.3)."""
    decision_minutes: PositiveInt
    """A run decides within this, from its start."""
    run_minutes: Annotated[int, Field(ge=1, lt=FUNCTION_TIMEOUT_MINUTES)]
    """A run ends within this, from its start, before the host's function timeout."""
    power_read_seconds: PositiveInt
    """After asking for a stop, the job reads the two power states this often."""
    call_timeout_seconds: PositiveInt
    """Each Resource Manager call's timeout."""
    retry: RetryPolicy

    @model_validator(mode="after")
    def _a_run_has_room_for_its_parts(self) -> Self:
        if self.call_timeout_seconds >= self.decision_minutes * 60:
            raise ValueError("call_timeout_seconds must be shorter than decision_minutes")
        # The stop is confirmed between the decision and the run's last minute,
        # which is kept for writing the record (LPD-5).
        confirming_seconds = (self.run_minutes - self.decision_minutes - 1) * 60
        if confirming_seconds < self.power_read_seconds:
            raise ValueError(
                "run_minutes must leave room, after decision_minutes and the last minute "
                "kept for the record, for one power-state read"
            )
        return self

    @property
    def nightly_time(self) -> time:
        """The nightly time, as a time of day in UTC."""
        hours, minutes = self.nightly_time_utc.split(":")
        return time(int(hours), int(minutes), tzinfo=UTC)


class RebuildWaits(SettingsSection):
    """Each step of the rebuild after the apply, with its wait limit (REQ-025.2, LPD-2)."""

    rancher_answers_minutes: PositiveInt
    """Rancher answers, from the apply's end."""
    rancher_configured_minutes: PositiveInt
    """The Rancher configuration ends with the registered cluster reported active."""
    fleet_ready_minutes: PositiveInt
    """Fleet's ``observability`` namespace, the Collector's Secret, every bundle Ready."""
    gateway_token_minutes: PositiveInt
    """The gateway's copy of the agent's Rancher token shows a successful refresh."""
    dashboard_loaded_minutes: PositiveInt
    """Grafana returns the dashboard."""
    collector_scraped_minutes: PositiveInt
    """Managed Prometheus has scraped the Collector, from Fleet Ready."""


class SlowCheckWaits(SettingsSection):
    """The slow checks, after the rebuild's clock has stopped (REQ-025.3, BR1.7)."""

    span_metrics_minutes: PositiveInt
    log_store_minutes: PositiveInt
    dashboard_data_minutes: PositiveInt


class StartWaits(SettingsSection):
    """Start's two resources, each until it runs (REQ-131.2)."""

    cluster_minutes: PositiveInt
    host_minutes: PositiveInt


class StatusWaits(SettingsSection):
    """Status's reads, made side by side (REQ-131.5, LPD-4)."""

    read_seconds: PositiveInt
    """Each read's own timeout."""
    deadline_seconds: Annotated[int, Field(ge=1, lt=STATUS_CEILING_SECONDS)]
    """The deadline every read shares."""

    @model_validator(mode="after")
    def _reads_within_deadline(self) -> Self:
        if self.read_seconds > self.deadline_seconds:
            raise ValueError("read_seconds must not exceed deadline_seconds")
        return self


class WaitsSection(SettingsSection):
    """The ``waits`` section: every wait of the tool, each a poll with a deadline (LPD-2)."""

    poll_first_seconds: PositiveInt
    """A wait's first interval between two reads, which doubles from there."""
    poll_max_seconds: PositiveInt
    """The longest interval between two reads."""
    prompt_minutes: PositiveInt
    """A prompt left unanswered this long cancels the command (REQ-131.13)."""
    rebuild: RebuildWaits
    slow_checks: SlowCheckWaits
    start: StartWaits
    status: StatusWaits

    @model_validator(mode="after")
    def _intervals_in_order(self) -> Self:
        if self.poll_first_seconds > self.poll_max_seconds:
            raise ValueError("poll_first_seconds must not exceed poll_max_seconds")
        return self


class NoticesSection(SettingsSection):
    """The ``notices`` section: the stopped-lab reminder, alert rule AR-4 (REQ-130.5)."""

    stopped_after_hours: PositiveInt
    """The first reminder comes once the lab has been stopped this long."""
    repeat_every_hours: PositiveInt
    """While the lab stays stopped, the reminder comes again this often."""


class RecordsSection(SettingsSection):
    """The ``records`` section: the job's run records (REQ-131.17)."""

    expiry_days: Annotated[int, Field(ge=SLO_WINDOW_DAYS)]
    """A run record expires after this, and outlives the SLO's 30-day window."""

    @property
    def ttl_seconds(self) -> int:
        """The record container's default time-to-live, in seconds."""
        return self.expiry_days * 86_400


class TargetsSection(SettingsSection):
    """The ``targets`` section: soft targets, which a command reports against and never stops at."""

    rebuild_minutes: PositiveInt
    """From the command's start to the four timed checks passed (REQ-025.1)."""
    start_minutes: PositiveInt
    """From the command's start to the first three timed checks passed (REQ-131.2)."""
    teardown_minutes: PositiveInt
    """From the command's start to the destroy and the scan done (REQ-026.1)."""


class CostRange(SettingsSection):
    """An amount known only within a range, until a cost query settles it (REQ-130.6)."""

    low: Usd
    high: Usd

    @model_validator(mode="after")
    def _low_not_above_high(self) -> Self:
        if self.low > self.high:
            raise ValueError("low must not exceed high")
        return self


class CostsSection(SettingsSection):
    """The ``costs`` section: figures for the reminder's text and for status (BR8.3)."""

    stopped_lab_daily_usd: CostRange
    """What a stopped lab costs a day, named by the reminder (REQ-130.5)."""
    registry_daily_usd: Usd
    """The permanent registry's daily charge, which status names."""


class JobSettings(SettingsSection):
    """What the stop job reads: the ``lab``, ``mark`` and ``job`` sections, from its app setting."""

    lab: LabSection
    mark: MarkSection
    job: JobSection

    @classmethod
    def from_app_setting(cls, value: str) -> JobSettings:
        """Read the value of ``LAB_SETTINGS``, or raise :class:`LabSettingsError`."""
        return _parse(cls, value, source=f"the app setting {APP_SETTING}")

    @classmethod
    def from_environ(cls, environ: Mapping[str, str]) -> JobSettings:
        """Read ``LAB_SETTINGS`` from the environment; a missing or invalid value stops start-up."""
        return cls.from_app_setting(require_setting(environ, APP_SETTING))

    def to_app_setting(self) -> str:
        """The value of ``LAB_SETTINGS``: compact JSON with sorted keys, like ``jsonencode()``."""
        return json.dumps(self.model_dump(mode="json"), separators=(",", ":"), sort_keys=True)


class LabOperations(SettingsSection):
    """The whole settings file, as the lab tool reads it."""

    lab: LabSection
    lease: LeaseSection
    mark: MarkSection
    job: JobSection
    waits: WaitsSection
    notices: NoticesSection
    records: RecordsSection
    targets: TargetsSection
    costs: CostsSection

    @model_validator(mode="after")
    def _each_rebuild_wait_within_the_target(self) -> Self:
        # Each limit is shorter than the rebuild target; together they are longer
        # (performance-requirements.md), so a rebuild that needs them all says so.
        too_long = [
            name
            for name, minutes in self.waits.rebuild.model_dump().items()
            if minutes >= self.targets.rebuild_minutes
        ]
        if too_long:
            raise ValueError(
                "each rebuild wait must be shorter than targets.rebuild_minutes: "
                + ", ".join(too_long)
            )
        return self

    @classmethod
    def from_json(cls, text: str, *, source: str = str(SETTINGS_FILE)) -> LabOperations:
        """Read the settings from their JSON text, or raise :class:`LabSettingsError`."""
        return _parse(cls, text, source=source)

    @classmethod
    def from_file(cls, path: Path) -> LabOperations:
        """Read the settings file at ``path``, or raise :class:`LabSettingsError`."""
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            raise LabSettingsError(f"{path} is not UTF-8 text") from None
        except OSError as error:
            reason = error.strerror or type(error).__name__
            raise LabSettingsError(f"{path} cannot be read: {reason}") from None
        return cls.from_json(text, source=str(path))

    def job_settings(self) -> JobSettings:
        """The three sections the stop job reads."""
        return JobSettings(lab=self.lab, mark=self.mark, job=self.job)


def _refuse_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """Build a JSON object, refusing a key given twice."""
    found: dict[str, Any] = {}
    for key, value in pairs:
        if key in found:
            raise _DuplicateKeyError(key)
        found[key] = value
    return found


def _describe(error: ValidationError) -> str:
    """Each failure as ``<key path>: <reason>``, without the value at fault."""
    failures = []
    for item in error.errors(include_url=False, include_input=False):
        where = ".".join(str(part) for part in item["loc"]) or "the top level"
        failures.append(f"{where}: {item['msg']}")
    return "; ".join(failures)


def _parse[Model: SettingsSection](model: type[Model], text: str, *, source: str) -> Model:
    """Validate ``text`` as ``model``; ``source`` names where the text came from in errors."""
    try:
        json.loads(text, object_pairs_hook=_refuse_duplicate_keys)
    except _DuplicateKeyError as error:
        raise LabSettingsError(f"{source} gives the key {error.key!r} twice") from None
    except json.JSONDecodeError as error:
        raise LabSettingsError(
            f"{source} is not JSON: {error.msg}, at line {error.lineno} column {error.colno}"
        ) from None
    try:
        return model.model_validate_json(text)
    except ValidationError as error:
        raise LabSettingsError(f"{source} is invalid: {_describe(error)}") from None
