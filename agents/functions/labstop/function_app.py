"""The lab stop job's function app (u3, LO6): one timer function, every hour on the hour.

- ``lab_stop``: on the schedule named by ``LAB_STOP_SCHEDULE`` (``0 0 * * * *``,
  UTC). The host holds a lease for the timer, and the app runs at most one
  instance, so two runs never overlap (LSC-2, REQ-131.7). The timer has no retry
  policy: a failed run waits for the next hour (BR3.8).

Each invocation builds its clients afresh, signed in with the app's own
user-assigned managed identity; nothing is kept between runs (LPD-6, REQ-152.2).
The run reads its limits from ``LAB_SETTINGS`` (the settings file's ``lab``,
``mark`` and ``job`` sections) and the stale-session limit from u1's
``SRE_STALE_SESSION_MINUTES``.

A run that fails ends the invocation as failed, so the host's invocation record
shows it and AR-1 tells you (LRD-8). The failure raised carries only a code, with
no chained cause, so the host logs no SDK text, which would carry request
addresses with the subscription in them (LSD-7). The ``azure`` loggers are kept
at WARNING for the same reason.

App settings: ``LAB_STOP_SCHEDULE``, ``LAB_SETTINGS``, ``AZURE_CLIENT_ID``,
``AZURE_SUBSCRIPTION_ID``, ``COSMOS_ENDPOINT``; optional ``COSMOS_DATABASE``,
``COSMOS_CONTAINER``, ``LAB_LEASE_CONTAINER``, ``LAB_RUNS_CONTAINER`` and
``SRE_STALE_SESSION_MINUTES``; and those every app has, the telemetry's included.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Callable, Mapping
from typing import Final

import azure.functions as func

from agents import azure
from agents.contracts.lab_operations import SCHEDULE_APP_SETTING, JobSettings
from agents.contracts.settings import SettingsError, SkeletonSettings
from agents.functions.runtime import flushed, start_telemetry
from agents.labstop.client import connect
from agents.labstop.run import LabStopRun, LabStopRunFailedError
from agents.telemetry import Telemetry

COMPONENT: Final = "labstop"
SCHEDULE: Final = f"%{SCHEDULE_APP_SETTING}%"
"""The timer's schedule, read from the app setting ``LAB_STOP_SCHEDULE``."""
QUIET_LOGGERS: Final = ("azure",)
"""The Azure SDK's loggers, whose request lines carry addresses (LSD-7)."""

app = func.FunctionApp()
start_telemetry()


class LabStopFailedError(Exception):
    """The invocation's failure: a code, never the cause's text."""


def build_run(environ: Mapping[str, str]) -> LabStopRun:
    """The run's settings, identity and client, built afresh for each invocation (LPD-6)."""
    settings = JobSettings.from_environ(environ)
    stale_session_minutes = SkeletonSettings.from_environ(environ).stale_session_minutes
    client = connect(environ, settings, azure.managed_identity(environ))
    return LabStopRun(
        client,
        settings,
        stale_session_minutes=stale_session_minutes,
        telemetry=Telemetry(COMPONENT),
    )


def run_once(
    environ: Mapping[str, str], build: Callable[[Mapping[str, str]], LabStopRun] | None = None
) -> None:
    """One invocation: build, run, and end as failed with only a code when the run failed."""
    for name in QUIET_LOGGERS:
        logging.getLogger(name).setLevel(logging.WARNING)
    telemetry = Telemetry(COMPONENT)
    code: str | None = None
    try:
        run = (build or build_run)(environ)
    except Exception as error:
        telemetry.count("StartupErrors")
        telemetry.log(
            # A SettingsError's text names the variable and never its value.
            str(error) if isinstance(error, SettingsError) else "start-up failed",
            level="ERROR",
            outcome="failed",
            reason="startup_failed",
            error_class=type(error).__name__,
        )
        code = "startup-failed"
    else:
        try:
            run.run()
        except LabStopRunFailedError as failure:
            code = failure.code
        except Exception as error:
            telemetry.log(
                "lab stop run failed",
                level="ERROR",
                outcome="failed",
                reason="run_failed",
                error_class=type(error).__name__,
            )
            code = "run-failed"
    if code is not None:
        raise LabStopFailedError(code)


@app.timer_trigger(arg_name="timer", schedule=SCHEDULE, run_on_startup=False)
def lab_stop(timer: func.TimerRequest) -> None:
    with flushed():
        run_once(os.environ)
