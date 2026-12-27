"""The lab's settings file and its model, ``agents/contracts/lab_operations.py``.

The real file must load with the values the NFR requirements set, every limit
must be checked, and a broken file must be refused with an error that names
the key at fault and not its value. The stop job's app setting must carry the
file's ``lab``, ``mark`` and ``job`` sections and nothing else, and the file
must be among the Terraform workflow's inputs, so that a change to it is planned.
"""

import json
from datetime import UTC, time
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from agents.contracts.lab_operations import (
    APP_SETTING,
    FUNCTION_TIMEOUT_MINUTES,
    JOB_SECTIONS,
    NON_LAB_GROUPS,
    SETTINGS_FILE,
    JobSettings,
    LabOperations,
    LabSettingsError,
)
from agents.contracts.settings import SettingsError
from tests.u1.tools_ci.test_terraform_inputs import listed_inputs, uncovered

SECTIONS = ["lab", "lease", "mark", "job", "waits", "notices", "records", "targets", "costs"]

TODAYS_TERRAFORM_NAMES = {
    "env": "rg-sre-lab-env",
    "aks_nodes": "rg-sre-lab-aks-nodes",
    "cluster": "aks-sre-lab",
    "host": "vm-sre-rancher",
}
"""The names the lab root gives these resources today, which the file must not change."""

MISSING = object()
"""In the table below: take the key out instead of setting it."""

BROKEN_VALUES: list[tuple[tuple[str, ...], object, str]] = [
    (("lab", "groups", "cae"), "rg-sre-lab-env", "three different names"),
    (("lab", "groups", "env"), "rg-sre-lab", "the permanent layer's or the bootstrap's group"),
    (("lab", "groups", "aks_nodes"), "rg-sre-lab-state", "the permanent layer's or the boot"),
    (("lab", "groups", "env"), "rg/sre-lab", "lab.groups.env: String should match pattern"),
    (("lab", "cluster"), "AKS-SRE-LAB", "lab.cluster: String should match pattern"),
    (("lab", "host"), "vm-sre-rancher\n", "lab.host: String should match pattern"),
    (("lease", "idle_minutes"), 10, "idle_minutes must lie between"),
    (("lease", "keep_min_minutes"), 0, "lease.keep_min_minutes: Input should be greater than 0"),
    (("lease", "keep_max_minutes"), 1441, "lease.keep_max_minutes: Input should be less than"),
    (("mark", "stale_after_minutes"), 10, "refresh_minutes < lost_after_minutes < stale_after"),
    (("mark", "stale_after_minutes"), 61, "mark.stale_after_minutes: Input should be less than"),
    (("mark", "refresh_minutes"), "5", "mark.refresh_minutes: Input should be a valid integer"),
    (("job", "schedule"), "0 * * * *", "job.schedule: String should match pattern"),
    (("job", "nightly_time_utc"), "24:00", "job.nightly_time_utc: String should match pattern"),
    (("job", "decision_minutes"), 2.5, "job.decision_minutes: Input should be a valid integer"),
    (("job", "run_minutes"), FUNCTION_TIMEOUT_MINUTES, "job.run_minutes: Input should be less"),
    (("job", "run_minutes"), 3, "run_minutes must leave room"),
    (("job", "power_read_seconds"), True, "job.power_read_seconds: Input should be a valid int"),
    (("job", "call_timeout_seconds"), 120, "call_timeout_seconds must be shorter"),
    (("job", "retry", "attempts"), 4, "job.retry.attempts: Input should be less than or equal"),
    (("job", "retry", "backoff_base_seconds"), 9, "backoff_base_seconds must not exceed"),
    (("waits", "poll_first_seconds"), 31, "poll_first_seconds must not exceed"),
    (("waits", "prompt_minutes"), 0, "waits.prompt_minutes: Input should be greater than 0"),
    (("waits", "rebuild", "fleet_ready_minutes"), 60, "targets.rebuild_minutes: fleet_ready"),
    (("waits", "slow_checks", "log_store_minutes"), -1, "waits.slow_checks.log_store_minutes"),
    (("waits", "start", "host_minutes"), None, "waits.start.host_minutes: Input should be a"),
    (("waits", "status", "deadline_seconds"), 60, "waits.status.deadline_seconds: Input should"),
    (("waits", "status", "read_seconds"), 51, "read_seconds must not exceed deadline_seconds"),
    (("notices", "stopped_after_hours"), 0, "notices.stopped_after_hours: Input should be great"),
    (("notices", "repeat_every_hours"), MISSING, "notices.repeat_every_hours: Field required"),
    (("records", "expiry_days"), 29, "records.expiry_days: Input should be greater than or eq"),
    (("records", "expiry_dayz"), 90, "records.expiry_dayz: Extra inputs are not permitted"),
    (("targets", "rebuild_minutes"), 0, "targets.rebuild_minutes: Input should be greater"),
    (("costs", "stopped_lab_daily_usd", "low"), 6.00, "low must not exceed high"),
    (("costs", "registry_daily_usd"), 0.175, "costs.registry_daily_usd: Decimal input should"),
    (("costs", "registry_daily_usd"), -0.01, "costs.registry_daily_usd: Input should be greater"),
    (("costs", "registry_daily_usd"), "0.17", "an amount must be a JSON number"),
    (("budget",), {"amount_usd": 50}, "budget: Extra inputs are not permitted"),
]
"""One broken value per row, for every section: the key path, the value, and what the error says."""


def _with(data: dict[str, Any], path: tuple[str, ...], value: object) -> str:
    """The settings as JSON text, with ``value`` at ``path``, or the key taken out."""
    *parents, key = path
    section = data
    for part in parents:
        section = section[part]
    if value is MISSING:
        del section[key]
    else:
        section[key] = value
    return json.dumps(data)


def test_req_131_the_real_file_holds_the_agreed_settings(
    settings_data: dict[str, Any], lab_operations: LabOperations
) -> None:
    """The real file loads, with its nine sections and the values the requirements set,
    and the model reads its own values back.

    REQ-131.6: a 2-hour lease, keeps from 15 minutes to 24 hours, hourly on the hour,
    03:00 UTC. REQ-131.12: the mark refreshed every 5 minutes and stale after 15.
    REQ-131.17: run records expire after 90 days. REQ-130.5: the reminder after 48
    hours stopped, then every 24 hours, naming the stopped lab's daily cost.
    """
    assert list(settings_data) == SECTIONS
    lease = lab_operations.lease
    assert (lease.idle_minutes, lease.keep_min_minutes, lease.keep_max_minutes) == (120, 15, 1440)
    mark = lab_operations.mark
    assert (mark.refresh_minutes, mark.lost_after_minutes, mark.stale_after_minutes) == (5, 10, 15)
    assert lab_operations.job.schedule == "0 0 * * * *"
    assert lab_operations.job.nightly_time == time(3, 0, tzinfo=UTC)
    assert lab_operations.records.expiry_days == 90
    assert lab_operations.records.ttl_seconds == 7_776_000
    assert lab_operations.notices.stopped_after_hours == 48
    assert lab_operations.notices.repeat_every_hours == 24
    stopped = lab_operations.costs.stopped_lab_daily_usd
    assert (stopped.low, stopped.high) == (Decimal("4.00"), Decimal("5.50"))
    assert lab_operations.costs.registry_daily_usd == Decimal("0.17")
    assert LabOperations.model_validate(lab_operations.model_dump()) == lab_operations


def test_req_131_the_job_decides_and_ends_within_one_run(lab_operations: LabOperations) -> None:
    """The job's limits fit in one run, and its stops start in time.

    REQ-131.3: the decision within 2 minutes, the run within 25, before the host's
    30-minute timeout. REQ-131.4: a lapsed lease is stopped within the next hourly
    run's decision, 70 minutes at most; the nightly stop within 10 minutes of 03:00.
    REQ-131.11: at most 3 attempts, with a jittered wait of 1 to 8 seconds.
    """
    job = lab_operations.job
    assert (job.decision_minutes, job.run_minutes) == (2, 25)
    assert job.run_minutes < FUNCTION_TIMEOUT_MINUTES
    assert (job.power_read_seconds, job.call_timeout_seconds) == (30, 10)
    seconds, minutes, hours = job.schedule.split()[:3]
    assert (seconds, minutes, hours) == ("0", "0", "*")
    assert 60 + job.decision_minutes <= 70
    assert job.nightly_time.minute == 0
    assert job.decision_minutes <= 10
    retry = job.retry
    assert (retry.attempts, retry.backoff_base_seconds, retry.backoff_max_seconds) == (3, 1, 8)


def test_req_025_waits_and_targets_are_the_agreed_limits(lab_operations: LabOperations) -> None:
    """Each wait has the limit the requirements give it, and each fits its target.

    REQ-025.1: the rebuild's 60-minute target. REQ-025.2: the rebuild's steps after
    the apply, 15, 15, 20, 2, 2 and 15 minutes, each shorter than the target.
    REQ-025.3: the slow checks, 15, 15 and 5 minutes. REQ-131.2: start's 20-minute
    target, the cluster's 20 minutes and the host's 10. REQ-131.5: status's reads
    share a deadline under 60 seconds.
    """
    waits, targets = lab_operations.waits, lab_operations.targets
    rebuild = waits.rebuild.model_dump()
    assert list(rebuild.values()) == [15, 15, 20, 2, 2, 15]
    assert all(minutes < targets.rebuild_minutes for minutes in rebuild.values())
    assert list(waits.slow_checks.model_dump().values()) == [15, 15, 5]
    assert (waits.start.cluster_minutes, waits.start.host_minutes) == (20, 10)
    assert (targets.rebuild_minutes, targets.start_minutes, targets.teardown_minutes) == (
        60,
        20,
        30,
    )
    assert waits.status.read_seconds <= waits.status.deadline_seconds < 60
    assert (waits.poll_first_seconds, waits.poll_max_seconds, waits.prompt_minutes) == (5, 30, 30)


def test_req_131_lab_names_are_todays_and_differ(
    lab_operations: LabOperations, repo_root: Path
) -> None:
    """The file names the lab's resources as the lab root does today (REQ-131.6).

    The three groups differ, and none is the permanent layer's or the bootstrap's.
    Until the lab root reads these names from the file, each must still appear in
    it as a literal.
    """
    lab = lab_operations.lab
    named = {"env": lab.groups.env, "aks_nodes": lab.groups.aks_nodes}
    named |= {"cluster": lab.cluster, "host": lab.host}
    assert named == TODAYS_TERRAFORM_NAMES
    assert len(set(lab.groups.names())) == 3
    assert not NON_LAB_GROUPS.intersection(lab.groups.names())
    lab_root = "\n".join(
        path.read_text(encoding="utf-8")
        for path in sorted((repo_root / "infra" / "azure" / "lab").glob("*.tf"))
    )
    if SETTINGS_FILE.name not in lab_root:
        missing = [name for name in named.values() if f'"{name}"' not in lab_root]
        assert missing == []


@pytest.mark.parametrize(
    ("path", "value", "says"),
    BROKEN_VALUES,
    ids=[".".join(path) + f"={value!r}" for path, value, _ in BROKEN_VALUES],
)
def test_req_131_a_broken_value_is_refused_by_key(
    settings_data: dict[str, Any], path: tuple[str, ...], value: object, says: str
) -> None:
    """Each section refuses a broken, unknown or missing key, and names it (REQ-131.6).

    The error names the file and the key, and never repeats the value at fault.
    """
    with pytest.raises(LabSettingsError) as refused:
        LabOperations.from_json(_with(settings_data, path, value))
    message = str(refused.value)
    assert message.startswith(f"{SETTINGS_FILE} is invalid: ")
    assert says in message
    if isinstance(value, str):
        assert value not in message


def test_req_131_the_job_reads_its_three_sections_from_its_app_setting(
    settings_data: dict[str, Any], lab_operations: LabOperations
) -> None:
    """``LAB_SETTINGS`` carries the file's ``lab``, ``mark`` and ``job`` sections (REQ-131.6).

    It is compact JSON with sorted keys, like Terraform's ``jsonencode()``,
    and the job reads it back to the same settings. Missing, it stops start-up
    with an error that names it; with another section, it is refused.
    """
    job_settings = lab_operations.job_settings()
    value = job_settings.to_app_setting()
    assert json.loads(value) == {section: settings_data[section] for section in JOB_SECTIONS}
    assert value == json.dumps(json.loads(value), separators=(",", ":"), sort_keys=True)
    assert JobSettings.from_app_setting(value) == job_settings
    assert JobSettings.from_environ({APP_SETTING: value}) == job_settings
    with pytest.raises(SettingsError, match=APP_SETTING):
        JobSettings.from_environ({})
    widened = json.dumps({**json.loads(value), "lease": settings_data["lease"]})
    with pytest.raises(LabSettingsError, match="the app setting LAB_SETTINGS is invalid: lease"):
        JobSettings.from_app_setting(widened)


def test_req_131_a_file_that_cannot_be_read_is_named(tmp_path: Path, settings_text: str) -> None:
    """An absent, binary, malformed or ambiguous file is refused with its path (REQ-131.6)."""
    absent = tmp_path / "absent.json"
    with pytest.raises(LabSettingsError, match=f"^{absent} cannot be read: "):
        LabOperations.from_file(absent)
    binary = tmp_path / "binary.json"
    binary.write_bytes(b"\xff\xfe{}")
    with pytest.raises(LabSettingsError, match=f"^{binary} is not UTF-8 text$"):
        LabOperations.from_file(binary)
    cut = tmp_path / "cut.json"
    cut.write_text(settings_text[:-3], encoding="utf-8")
    with pytest.raises(LabSettingsError, match=f"^{cut} is not JSON: .* at line \\d+ column"):
        LabOperations.from_file(cut)
    twice = settings_text.replace('"records": {', '"records": {\n    "expiry_days": 30,', 1)
    with pytest.raises(LabSettingsError, match="gives the key 'expiry_days' twice"):
        LabOperations.from_json(twice)
    with pytest.raises(LabSettingsError, match="the top level: Input should be an object"):
        LabOperations.from_json("[]")


def test_req_131_the_settings_file_is_a_terraform_input(repo_root: Path) -> None:
    """A change to the settings file starts the Terraform checks and the plan (REQ-131.6).

    Until the owner lands it, the workflow's new copy is under ``guardrail-staging/``.
    No other pathspec of the list covers the file, so its own line is needed.
    """
    staged = repo_root / "guardrail-staging" / ".github" / "workflows" / "terraform.yml"
    landed = repo_root / ".github" / "workflows" / "terraform.yml"
    workflow = staged if staged.is_file() else landed
    inputs = listed_inputs(workflow.read_text(encoding="utf-8"))
    assert SETTINGS_FILE.as_posix() in inputs
    others = [spec for spec in inputs if spec != SETTINGS_FILE.as_posix()]
    assert uncovered([SETTINGS_FILE.as_posix()], others) == [SETTINGS_FILE.as_posix()]
