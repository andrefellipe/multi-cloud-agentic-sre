"""The lab stop job's function app, ``agents/functions/labstop/`` (plan Step 25).

One timer function on the schedule the app setting ``LAB_STOP_SCHEDULE`` names,
with a host whose function timeout is longer than the run and whose requests and
exceptions are never sampled away. Each invocation builds its client afresh with
the app's managed identity, and a failed run ends the invocation as failed with
only a code. Nothing here reaches Azure.
"""

from __future__ import annotations

import ast
import json
import logging
from collections.abc import Mapping
from functools import cache
from pathlib import Path
from typing import Any

import pytest
from azure.identity import ManagedIdentityCredential

from agents.contracts.lab_operations import (
    FUNCTION_TIMEOUT_MINUTES,
    SCHEDULE_APP_SETTING,
    JobSettings,
)
from agents.functions import runtime
from agents.functions.labstop import function_app
from agents.labstop.client import LabStopClient
from agents.labstop.run import LabStopRun, LabStopRunFailedError
from tests.u3.labstop_fakes import REPO_ROOT, job_settings

APP = REPO_ROOT / "agents/functions/labstop"
ENVIRON = {
    "AZURE_CLIENT_ID": "44444444-4444-4444-4444-444444444444",
    "AZURE_SUBSCRIPTION_ID": "00000000-0000-0000-0000-000000000000",
    "COSMOS_ENDPOINT": "https://cosmos-example.documents.invalid:443/",
}


def environ() -> dict[str, str]:
    return {**ENVIRON, "LAB_SETTINGS": job_settings().to_app_setting()}


@cache
def indexed() -> tuple[Any, ...]:
    """The app's functions, indexed once, as the worker indexes them: a second indexing of
    the same app is refused."""
    return tuple(function_app.app.get_functions())


class StubRun:
    """Stands in for a run: it succeeds, or raises what it was given."""

    def __init__(self, error: Exception | None = None) -> None:
        self.error = error
        self.ran = 0

    def run(self) -> None:
        self.ran += 1
        if self.error is not None:
            raise self.error


def builder(run: StubRun) -> Any:
    def build(env: Mapping[str, str]) -> Any:
        return run

    return build


def test_req_131_app_has_one_timer_function_on_the_schedule_setting() -> None:
    """REQ-131.7, REQ-131.6: one function, ``lab_stop``, a timer on ``%LAB_STOP_SCHEDULE%``,
    not run at start-up, so there is one timer and no second run."""
    (function,) = indexed()
    assert function.get_function_name() == "lab_stop"
    (binding,) = function.get_bindings()
    assert binding.get_dict_repr() == {
        "direction": binding.get_dict_repr()["direction"],
        "type": "timerTrigger",
        "name": "timer",
        "schedule": f"%{SCHEDULE_APP_SETTING}%",
        "runOnStartup": False,
    }
    assert SCHEDULE_APP_SETTING == "LAB_STOP_SCHEDULE"


def test_req_131_host_outlasts_the_run_and_never_samples_a_run_away() -> None:
    """REQ-131.3, REQ-131.14, LOD-3, LPD-5: the function timeout, 30 minutes, is longer than
    the run's 25, and requests and exceptions are kept out of sampling, so AR-1 and AR-2
    see every invocation."""
    host = json.loads((APP / "host.json").read_text(encoding="utf-8"))
    assert host["version"] == "2.0"
    assert host["extensionBundle"] == {
        "id": "Microsoft.Azure.Functions.ExtensionBundle",
        "version": "[4.0.0, 5.0.0)",
    }
    assert host["functionTimeout"] == f"00:{FUNCTION_TIMEOUT_MINUTES}:00" == "00:30:00"
    assert job_settings().job.run_minutes < FUNCTION_TIMEOUT_MINUTES
    sampling = host["logging"]["applicationInsights"]["samplingSettings"]
    assert set(sampling["excludedTypes"].split(";")) == {"Request", "Exception"}
    assert set(host) == {"version", "extensionBundle", "functionTimeout", "logging"}


def test_req_131_app_starts_its_telemetry_export_when_it_is_loaded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """REQ-131.14, ADR-0024: the module's only top-level call is ``start_telemetry()``, which
    calls ``configure_export`` with the app's site name as its role."""
    tree = ast.parse((APP / "function_app.py").read_text(encoding="utf-8"))
    calls = [
        statement.value.func.id
        for statement in tree.body
        if isinstance(statement, ast.Expr)
        and isinstance(statement.value, ast.Call)
        and isinstance(statement.value.func, ast.Name)
    ]
    assert calls == ["start_telemetry"]
    seen: list[tuple[Mapping[str, str], str | None]] = []

    def configure_export(env: Mapping[str, str], *, service_name: str | None = None) -> bool:
        seen.append((env, service_name))
        return True

    monkeypatch.setattr(runtime, "configure_export", configure_export)
    assert runtime.start_telemetry({"WEBSITE_SITE_NAME": "func-sre-labstop"})
    assert seen[0][1] == "func-sre-labstop"


def test_req_152_each_run_is_built_with_the_app_identity_and_its_settings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """REQ-152.2, LPD-6: the run reads its settings from the app settings, and signs in with
    the app's user-assigned managed identity, never a key; it is built afresh each time."""
    seen: list[tuple[JobSettings, Any]] = []

    def connect(env: Mapping[str, str], settings: JobSettings, credential: Any) -> Any:
        seen.append((settings, credential))
        return object()

    monkeypatch.setattr(function_app, "connect", connect)
    first = function_app.build_run(environ())
    second = function_app.build_run({**environ(), "SRE_STALE_SESSION_MINUTES": "20"})
    assert isinstance(first, LabStopRun)
    assert first is not second
    settings, credential = seen[0]
    assert settings == job_settings()
    assert isinstance(credential, ManagedIdentityCredential)
    assert second._stale_session.total_seconds() == 20 * 60
    assert first._stale_session.total_seconds() == 15 * 60


def test_req_152_the_real_client_is_built_without_a_call_to_azure() -> None:
    """REQ-152.2, LPD-6: building the run makes no call; the clients connect at their first
    operation."""
    run = function_app.build_run(environ())
    assert isinstance(run._client, LabStopClient)


def test_req_131_a_run_that_succeeds_ends_the_invocation_normally() -> None:
    """REQ-131.15, LRD-8: a run whose decision is not failed ends normally, and the Azure
    SDK's loggers stay at WARNING, so their request lines never reach the logs."""
    run = StubRun()
    function_app.run_once(environ(), builder(run))
    assert run.ran == 1
    assert logging.getLogger("azure").level == logging.WARNING


@pytest.mark.parametrize(
    ("error", "code"),
    [
        (LabStopRunFailedError("lab-unreadable"), "lab-unreadable"),
        (LabStopRunFailedError("record-write-failed"), "record-write-failed"),
        (RuntimeError("/subscriptions/00000000-0000-0000-0000-000000000000 failed"), "run-failed"),
    ],
)
def test_req_103_a_failed_run_fails_the_invocation_with_its_code_only(
    error: Exception, code: str, caplog: pytest.LogCaptureFixture
) -> None:
    """REQ-103.5, REQ-131.15, LSD-7: the invocation fails with a fresh error that carries
    only the code, with no cause and no context, so the host logs no SDK text."""
    with pytest.raises(function_app.LabStopFailedError) as failed:
        function_app.run_once(environ(), builder(StubRun(error)))
    assert str(failed.value) == code
    assert failed.value.__cause__ is None
    assert failed.value.__context__ is None
    assert "subscriptions" not in caplog.text


def test_req_152_a_missing_setting_fails_at_start_naming_the_setting_only(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """REQ-152.2, LRD-8: a missing or invalid setting stops the invocation as failed; the
    log names the setting, never a value, and StartupErrors is counted."""
    caplog.set_level(logging.INFO, logger="sre")
    with pytest.raises(function_app.LabStopFailedError) as failed:
        function_app.run_once({**ENVIRON})
    assert str(failed.value) == "startup-failed"
    assert failed.value.__context__ is None
    assert "LAB_SETTINGS" in caplog.text

    with pytest.raises(function_app.LabStopFailedError):
        function_app.run_once({**environ(), "AZURE_SUBSCRIPTION_ID": ""})
    assert "AZURE_SUBSCRIPTION_ID" in caplog.text
    assert ENVIRON["COSMOS_ENDPOINT"] not in caplog.text


def test_req_131_the_timer_runs_once_and_exports_its_telemetry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """REQ-131.14, ADR-0024: the timer function runs one run on the process's settings and
    exports its telemetry when it ends, failed or not."""
    flushed: list[int] = []
    run = StubRun(LabStopRunFailedError("stop-failed"))
    monkeypatch.setattr(runtime, "flush", lambda: flushed.append(1))
    monkeypatch.setattr(function_app, "build_run", builder(run))
    (function,) = indexed()
    with pytest.raises(function_app.LabStopFailedError, match="stop-failed"):
        function.get_user_function()(object())
    assert (run.ran, flushed) == (1, [1])


def test_req_112_app_folder_holds_only_what_the_package_ships(repo_root: Path) -> None:
    """REQ-112.2: the package holds the app's ``function_app.py`` and ``host.json``; the
    folder holds nothing else the package would leave behind."""
    assert sorted(path.name for path in APP.iterdir() if path.name != "__pycache__") == [
        "__init__.py",
        "function_app.py",
        "host.json",
    ]
    assert repo_root == REPO_ROOT
