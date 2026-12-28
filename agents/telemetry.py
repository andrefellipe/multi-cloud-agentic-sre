"""Structured logs (OD-2) and metrics (OD-3) for the pipeline's components (ADR-0024).

Both are written through OpenTelemetry and exported to Application Insights by
whichever setup the process has:

- the function apps and the read server call :func:`configure_export` at start;
  it sets up the Azure Monitor distro, signed in as the app's own identity, for
  metrics and these logs only;
- the session calls :func:`export_through_host` once its host has set up
  telemetry: its records leave through the host's logger provider, and its
  metrics through a small meter provider of its own.

**Logs.** Each component logs to ``sre.<component>``. A record carries the
fixed message written in the code, its level, ``component`` and only the fields
of OD-2's allow-list that are set: ``incident_id``, ``key_prefix``,
``session_id``, ``outcome``, ``reason``, ``error_class``, ``duration_ms`` and
``attempt``. :meth:`Telemetry.log` accepts nothing else, so a message body, a
label, a URL or a secret cannot reach a record by accident (REQ-103.2). The
lab stop job's one event per run, ``lab-stop-run``, goes the same way through
:meth:`Telemetry.lab_stop_run`, which takes LOD-3's ten attributes and nothing
else (u3, REQ-131.14). The ``sre`` logger does not hand its records to the root
logger: they are exported once, and other libraries' log lines keep the path
they have.

**Metrics.** Counters and histograms from the meter ``SreLab/Skeleton``, with
the attribute ``component`` and, where OD-3 lists it, ``reason``; never an
incident ID. Every name is in :data:`METRIC_NAMES`: the SDK lowercases an
instrument's name, and only a view per name exports it as OD-3 writes it. They
are kept in memory and exported every minute, so a function invocation ends
with :func:`flush`.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from collections.abc import Mapping
from typing import Final, Literal, Protocol

from opentelemetry import metrics
from opentelemetry._logs import get_logger_provider
from opentelemetry.instrumentation.logging.handler import LoggingHandler
from opentelemetry.metrics import Counter, Histogram, Meter, MeterProvider
from opentelemetry.sdk.metrics.view import View

from agents.labstop.model import (
    DECISIONS,
    EVENT_ERRORS,
    LAB_STATES,
    TRIGGERS,
    Decision,
    EventError,
    LabState,
    Trigger,
)

METRICS_NAMESPACE: Final = "SreLab/Skeleton"
METRIC_NAMES: Final = frozenset(
    {
        "AlertToRecordSeconds",
        "AlertToSessionSeconds",
        "AlertsDeadLettered",
        "AlertsDuplicate",
        "AlertsReceived",
        "EnqueueFailures",
        "IncidentsCreated",
        "IntakeErrors",
        "LedgerConflicts",
        "LedgerWriteFailures",
        "LedgerWrites",
        "NoticeFailures",
        "NoticesSent",
        "NotificationsEnqueued",
        "NotificationsRejected",
        "SessionStartFailures",
        "SessionsEnded",
        "SessionsStarted",
        "StaleSessionsReleased",
        "StartupErrors",
        "SweepErrors",
        "WebhookCallsRefused",
        "WebhookKeyErrors",
    }
)
"""Every metric the components record. One that is not here is exported in lower case."""
SESSION_SERVICE_NAME: Final = "session"
"""The session's role when its host's logger provider carries no resource."""
LOGGER_NAME: Final = "sre"
"""The logger every component's records go through, and the only one exported."""
LAB_STOP_RUN_MESSAGE: Final = "lab-stop-run"
"""The stop job's event: a trace whose message the alert rule AR-4 matches (LOD-3)."""

CONNECTION_STRING_SETTING: Final = "APPLICATIONINSIGHTS_CONNECTION_STRING"
CLIENT_ID_SETTING: Final = "AZURE_CLIENT_ID"
NAMESPACE_OPT_IN_SETTING: Final = "APPLICATIONINSIGHTS_METRIC_NAMESPACE_OPT_IN"
"""The exporter writes a metric's namespace, the meter's name, only when this is ``true``."""

INSTRUMENTED_LIBRARIES: Final = (
    "azure_sdk",
    "django",
    "fastapi",
    "flask",
    "httpx",
    "httpx2",
    "psycopg2",
    "requests",
    "urllib",
    "urllib3",
)
"""Every library the distro instruments unless told not to; all of them are off."""

FLUSH_TIMEOUT_SECONDS: Final = 2.0

Level = Literal["INFO", "WARNING", "ERROR"]
_LEVELS: Final = {"INFO": logging.INFO, "WARNING": logging.WARNING, "ERROR": logging.ERROR}

_internal = logging.getLogger(__name__)
"""This module's own problems: never through ``sre``, whose export may be what failed."""

_sre = logging.getLogger(LOGGER_NAME)
_sre.setLevel(logging.INFO)
_sre.propagate = False

_meter: Meter = metrics.get_meter(METRICS_NAMESPACE)
_own_meter_provider: MeterProvider | None = None
"""The session's metrics-only provider, once :func:`export_through_host` has built it."""
_instruments_lock = threading.Lock()
_counters: dict[str, Counter] = {}
_histograms: dict[str, Histogram] = {}
_configure_lock = threading.Lock()
_configured = False


def metric_views() -> list[View]:
    """One view per metric of :data:`METRIC_NAMES`, exporting it under its own name."""
    return [
        View(instrument_name=name, meter_name=METRICS_NAMESPACE, name=name)
        for name in sorted(METRIC_NAMES)
    ]


class MetricSink(Protocol):
    """Where a library counts its metrics, such as the ledger's LedgerWrites."""

    def count(self, metric: str, value: int = 1, *, reason: str | None = None) -> None: ...


def _one_of(name: str, value: str, allowed: frozenset[str]) -> None:
    if value not in allowed:
        raise ValueError(f"{name} {value!r} is not one of {sorted(allowed)}")


def _counter(name: str) -> Counter:
    with _instruments_lock:
        if name not in _counters:
            _counters[name] = _meter.create_counter(name, unit="1")
        return _counters[name]


def _histogram(name: str) -> Histogram:
    with _instruments_lock:
        if name not in _histograms:
            _histograms[name] = _meter.create_histogram(name, unit="s")
        return _histograms[name]


class Telemetry:
    """The logs and metrics of one component: ``webhook``, ``intake``, ``ledger``..."""

    def __init__(self, component: str) -> None:
        self.component = component
        self._logger = logging.getLogger(f"{LOGGER_NAME}.{component}")

    def log(
        self,
        message: str,
        *,
        level: Level = "INFO",
        outcome: str | None = None,
        reason: str | None = None,
        incident_id: str | None = None,
        key_prefix: str | None = None,
        session_id: str | None = None,
        error_class: str | None = None,
        duration_ms: int | None = None,
        attempt: int | None = None,
    ) -> None:
        """Write one log record with only the allow-listed fields that are set."""
        fields = {
            "outcome": outcome,
            "reason": reason,
            "incident_id": incident_id,
            "key_prefix": key_prefix,
            "session_id": session_id,
            "error_class": error_class,
            "duration_ms": duration_ms,
            "attempt": attempt,
        }
        extra: dict[str, str | int] = {"component": self.component}
        extra.update({name: value for name, value in fields.items() if value is not None})
        self._logger.log(_LEVELS[level], message, extra=extra)

    def lab_stop_run(
        self,
        *,
        decision: Decision,
        lab_state: LabState,
        duration_seconds: float,
        stopped_count: int,
        still_billing_count: int,
        stale_in_progress_mark: bool,
        trigger: Trigger | None = None,
        error_code: EventError | None = None,
        nightly_due: bool | None = None,
        hours_stopped: float | None = None,
    ) -> None:
        """Write the stop job's one event per run, ``lab-stop-run`` (LOD-3, REQ-131.14).

        It carries ``component`` and LOD-3's ten attributes under LOD-3's names,
        only those that are set, and nothing else: no resource ID, no address,
        no SDK message (LSD-7). Each code must be one of its set, so a typo
        cannot reach the alert rules' queries. A failed run is written at ERROR.
        """
        _one_of("decision", decision, DECISIONS)
        _one_of("lab_state", lab_state, LAB_STATES)
        if trigger is not None:
            _one_of("trigger", trigger, TRIGGERS)
        if error_code is not None:
            _one_of("error_code", error_code, EVENT_ERRORS)
        for name, count in (
            ("stopped_count", stopped_count),
            ("still_billing_count", still_billing_count),
        ):
            if type(count) is not int or count < 0:
                raise ValueError(f"{name} must be a count, not {count!r}")
        for name, number in (
            ("duration_seconds", duration_seconds),
            ("hours_stopped", hours_stopped),
        ):
            if number is not None and (
                isinstance(number, bool) or not isinstance(number, int | float) or number < 0
            ):
                raise ValueError(f"{name} must be a number of at least 0, not {number!r}")
        for name, flag in (
            ("stale_in_progress_mark", stale_in_progress_mark),
            ("nightly_due", nightly_due),
        ):
            if flag is not None and not isinstance(flag, bool):
                raise ValueError(f"{name} must be true or false, not {flag!r}")
        attributes: dict[str, str | int | float | bool | None] = {
            "decision": decision,
            "trigger": trigger,
            "durationSeconds": float(duration_seconds),
            "errorCode": error_code,
            "stoppedCount": stopped_count,
            "stillBillingCount": still_billing_count,
            "nightlyDue": nightly_due,
            "staleInProgressMark": stale_in_progress_mark,
            "labState": lab_state,
            "hoursStopped": None if hours_stopped is None else float(hours_stopped),
        }
        extra: dict[str, str | int | float | bool] = {"component": self.component}
        extra.update({name: value for name, value in attributes.items() if value is not None})
        level = logging.ERROR if decision == "failed" else logging.INFO
        self._logger.log(level, LAB_STOP_RUN_MESSAGE, extra=extra)

    def count(self, metric: str, value: int = 1, *, reason: str | None = None) -> None:
        """Count ``value`` occurrences of ``metric``, by ``reason`` when one is given."""
        _counter(metric).add(value, self._attributes(reason))

    def seconds(self, metric: str, value: float) -> None:
        """Record a duration in seconds, such as AlertToRecordSeconds."""
        _histogram(metric).record(value, self._attributes(None))

    def _attributes(self, reason: str | None) -> dict[str, str]:
        attributes = {"component": self.component}
        if reason is not None:
            attributes["reason"] = reason
        return attributes


def configure_export(
    environ: Mapping[str, str] | None = None, *, service_name: str | None = None
) -> bool:
    """Export metrics and the ``sre`` logs to Application Insights: function apps, read server.

    Reads ``APPLICATIONINSIGHTS_CONNECTION_STRING`` and signs in as the
    user-assigned identity named by ``AZURE_CLIENT_ID``: the lab's Application
    Insights takes Entra sign-ins only. Tracing, library instrumentation,
    performance counters and live metrics stay off (ADR-0024). ``service_name``
    names the role where Azure does not: the read server, and each function
    app, which passes its site name.

    Never raises: without the settings, or if the distro refuses, it logs why
    and returns False, and the component runs without exporting. Only the first
    successful call in a process sets anything up.
    """
    global _configured
    environ = os.environ if environ is None else environ
    connection_string = environ.get(CONNECTION_STRING_SETTING, "").strip()
    client_id = environ.get(CLIENT_ID_SETTING, "").strip()
    missing = [
        name
        for name, value in (
            (CONNECTION_STRING_SETTING, connection_string),
            (CLIENT_ID_SETTING, client_id),
        )
        if not value
    ]
    if missing:
        _internal.warning("telemetry is not exported: %s not set", ", ".join(missing))
        return False
    with _configure_lock:
        if _configured:
            return True
        os.environ[NAMESPACE_OPT_IN_SETTING] = "true"
        try:
            from azure.identity import ManagedIdentityCredential
            from azure.monitor.opentelemetry import configure_azure_monitor
            from opentelemetry.sdk.resources import SERVICE_NAME, Resource

            options: dict[str, object] = {
                "connection_string": connection_string,
                "credential": ManagedIdentityCredential(client_id=client_id),
                "logger_name": LOGGER_NAME,
                "disable_tracing": True,
                "enable_live_metrics": False,
                "enable_performance_counters": False,
                "instrumentation_options": {
                    name: {"enabled": False} for name in INSTRUMENTED_LIBRARIES
                },
                "views": metric_views(),
            }
            if service_name:
                options["resource"] = Resource.create({SERVICE_NAME: service_name})
            configure_azure_monitor(**options)
        except Exception as error:
            _internal.error("telemetry export could not be set up: %s", type(error).__name__)
            return False
        _configured = True
        return True


def export_through_host(connection_string: str | None) -> None:
    """The session: export its logs through its host, and its metrics on its own.

    The ``sre`` logs go through the logger provider the host installed. The
    host builds its meter provider with no views, which would export the
    metrics in lower case, so with a connection string the session builds a
    metrics-only provider of its own, with :func:`metric_views`, signed in as
    the agent's identity, as the host is (ADR-0023). It takes the resource of
    the host's logger provider, so the session's metrics and logs share the
    host's role; a host with none leaves the role ``session``. Without a
    connection string, its metrics are not exported. Call it after the host has
    set up telemetry; a second call adds nothing.
    """
    global _meter, _own_meter_provider
    os.environ[NAMESPACE_OPT_IN_SETTING] = "true"
    host_loggers = get_logger_provider()
    if not any(isinstance(handler, LoggingHandler) for handler in _sre.handlers):
        _sre.addHandler(LoggingHandler(logger_provider=host_loggers))
    if not connection_string or _own_meter_provider is not None:
        return
    try:
        from azure.identity import ManagedIdentityCredential
        from azure.monitor.opentelemetry.exporter import AzureMonitorMetricExporter
        from opentelemetry.sdk.metrics import MeterProvider as SdkMeterProvider
        from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
        from opentelemetry.sdk.resources import SERVICE_NAME, Resource

        host_resource = getattr(host_loggers, "resource", None)
        resource = (
            host_resource
            if isinstance(host_resource, Resource)
            else Resource.create({SERVICE_NAME: SESSION_SERVICE_NAME})
        )
        exporter = AzureMonitorMetricExporter(
            connection_string=connection_string, credential=ManagedIdentityCredential()
        )
        provider = SdkMeterProvider(
            metric_readers=[PeriodicExportingMetricReader(exporter)],
            views=metric_views(),
            resource=resource,
        )
    except Exception as error:
        _internal.error("session metrics export could not be set up: %s", type(error).__name__)
        return
    with _instruments_lock:
        _own_meter_provider = provider
        _meter = provider.get_meter(METRICS_NAMESPACE)
        _counters.clear()
        _histograms.clear()


def _flush_providers(deadline: float) -> None:
    meters = _own_meter_provider or metrics.get_meter_provider()
    for provider in (meters, get_logger_provider()):
        force_flush = getattr(provider, "force_flush", None)
        if force_flush is None:
            continue
        remaining_millis = max(int((deadline - time.monotonic()) * 1000), 0)
        try:
            if force_flush(remaining_millis) is False:
                _internal.warning("telemetry flush timed out: %s", type(provider).__name__)
        except Exception as error:
            _internal.warning("telemetry flush failed: %s", type(error).__name__)


def flush(timeout_seconds: float = FLUSH_TIMEOUT_SECONDS) -> bool:
    """Export what is held in memory, waiting at most ``timeout_seconds``.

    Runs the export in its own thread, so a slow ingestion endpoint cannot hold
    the caller longer than the timeout. Never raises; returns False when the
    export did not finish in time, which it logs.
    """
    deadline = time.monotonic() + timeout_seconds
    worker = threading.Thread(
        target=_flush_providers, args=(deadline,), name="telemetry-flush", daemon=True
    )
    worker.start()
    worker.join(timeout_seconds)
    if worker.is_alive():
        _internal.warning("telemetry flush did not finish in %.1f s", timeout_seconds)
        return False
    return True
