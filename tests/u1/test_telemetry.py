"""The pipeline's logs and metrics through OpenTelemetry (OD-2, OD-3, ADR-0024).

These run the real OpenTelemetry SDK with in-memory readers and exporters, so
they check what reaches an exporter. The Azure Monitor distro itself is never
called: :func:`configure_export` is checked for the options it passes it.
"""

from __future__ import annotations

import logging
import os
import re
import threading
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest
from azure.identity import ManagedIdentityCredential
from opentelemetry.instrumentation.logging.handler import LoggingHandler
from opentelemetry.sdk._logs import LoggerProvider
from opentelemetry.sdk._logs.export import InMemoryLogRecordExporter, SimpleLogRecordProcessor
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import (
    HistogramDataPoint,
    InMemoryMetricReader,
    MetricExporter,
    MetricExportResult,
    MetricsData,
)
from opentelemetry.sdk.resources import Resource

import agents.telemetry
from agents.telemetry import (
    CLIENT_ID_SETTING,
    CONNECTION_STRING_SETTING,
    INSTRUMENTED_LIBRARIES,
    LOGGER_NAME,
    METRIC_NAMES,
    METRICS_NAMESPACE,
    NAMESPACE_OPT_IN_SETTING,
    SESSION_SERVICE_NAME,
    Telemetry,
    configure_export,
    export_through_host,
    flush,
    metric_views,
)

CONNECTION = "InstrumentationKey=00000000-0000-0000-0000-000000000000;IngestionEndpoint=https://ingest.example.test/"
CLIENT_ID = "11111111-1111-1111-1111-111111111111"
SETTINGS = {CONNECTION_STRING_SETTING: CONNECTION, CLIENT_ID_SETTING: CLIENT_ID}
AGENTS = Path(agents.telemetry.__file__).resolve().parent
RECORDED = re.compile(r"\.(?:count|_count|seconds)\(\s*\"([A-Za-z]+)\"")
"""A metric recorded by its literal name: ``.count("X"``, ``._count("X"``, ``.seconds("X"``."""


@pytest.fixture
def reader(monkeypatch: pytest.MonkeyPatch) -> InMemoryMetricReader:
    """A real meter provider with the metric views behind :class:`Telemetry`, read in memory."""
    reader = InMemoryMetricReader()
    meter = MeterProvider(metric_readers=[reader], views=metric_views()).get_meter(
        METRICS_NAMESPACE
    )
    monkeypatch.setattr(agents.telemetry, "_meter", meter)
    monkeypatch.setattr(agents.telemetry, "_counters", {})
    monkeypatch.setattr(agents.telemetry, "_histograms", {})
    return reader


@pytest.fixture
def exported_logs() -> InMemoryLogRecordExporter:
    """A real logger provider on the ``sre`` logger, exporting in memory."""
    exporter = InMemoryLogRecordExporter()
    provider = LoggerProvider()
    provider.add_log_record_processor(SimpleLogRecordProcessor(exporter))
    logging.getLogger(LOGGER_NAME).addHandler(LoggingHandler(logger_provider=provider))
    return exporter


def points(reader: InMemoryMetricReader) -> dict[str, tuple[str, list[Any]]]:
    """Each metric's scope name and data points, by metric name."""
    data = reader.get_metrics_data()
    assert data is not None
    found: dict[str, tuple[str, list[Any]]] = {}
    for resource in data.resource_metrics:
        for scope in resource.scope_metrics:
            for metric in scope.metrics:
                found[metric.name] = (scope.scope.name, list(metric.data.data_points))
    return found


class Distro:
    """Stands in for ``configure_azure_monitor`` and keeps what it was called with."""

    def __init__(self, error: Exception | None = None) -> None:
        self.calls: list[dict[str, Any]] = []
        self.error = error

    def __call__(self, **options: Any) -> None:
        self.calls.append(options)
        if self.error is not None:
            raise self.error


@pytest.fixture
def distro(monkeypatch: pytest.MonkeyPatch) -> Distro:
    fake = Distro()
    monkeypatch.setattr("azure.monitor.opentelemetry.configure_azure_monitor", fake)
    return fake


class Exported(MetricExporter):
    """Stands in for the Azure Monitor metric exporter and keeps each batch."""

    def __init__(self, **options: Any) -> None:
        super().__init__()
        self.options = options
        self.batches: list[MetricsData] = []
        created.append(self)

    def export(
        self, metrics_data: MetricsData, timeout_millis: float = 10_000, **_: Any
    ) -> MetricExportResult:
        self.batches.append(metrics_data)
        return MetricExportResult.SUCCESS

    def force_flush(self, timeout_millis: float = 10_000) -> bool:
        return True

    def shutdown(self, timeout_millis: float = 30_000, **_: Any) -> None:
        return None


created: list[Exported] = []


def exported_names(batches: Sequence[MetricsData]) -> set[tuple[str, str]]:
    return {
        (scope.scope.name, metric.name)
        for batch in batches
        for resource in batch.resource_metrics
        for scope in resource.scope_metrics
        for metric in scope.metrics
    }


def exported_roles(batches: Sequence[MetricsData]) -> set[str]:
    return {
        str(resource.resource.attributes.get("service.name"))
        for batch in batches
        for resource in batch.resource_metrics
    }


class Provider:
    """A meter or logger provider whose flush can be made slow, failing or refused."""

    def __init__(self, answer: bool = True, error: Exception | None = None) -> None:
        self.budgets: list[int] = []
        self.answer = answer
        self.error = error
        self.release = threading.Event()
        self.release.set()

    def force_flush(self, timeout_millis: int) -> bool:
        self.budgets.append(timeout_millis)
        self.release.wait(5)
        if self.error is not None:
            raise self.error
        return self.answer


def providers(monkeypatch: pytest.MonkeyPatch, meters: Any, loggers: Any) -> None:
    monkeypatch.setattr(agents.telemetry.metrics, "get_meter_provider", lambda: meters)
    monkeypatch.setattr(agents.telemetry, "get_logger_provider", lambda: loggers)


# Metrics ---------------------------------------------------------------------------


def test_req_140_counts_are_counters_in_the_namespace_by_component_and_reason(
    reader: InMemoryMetricReader,
) -> None:
    """REQ-140.4, OD-3: a count is a counter of the meter ``SreLab/Skeleton``.

    Its attributes are ``component`` and, when given, ``reason``; nothing else.
    Two counts of the same series are summed before export.
    """
    intake = Telemetry("intake")
    intake.count("AlertsReceived")
    intake.count("AlertsReceived")
    intake.count("AlertsDeadLettered", reason="malformed")

    found = points(reader)

    scope, (received,) = found["AlertsReceived"]
    assert scope == METRICS_NAMESPACE
    assert (received.value, dict(received.attributes)) == (2, {"component": "intake"})
    _, (dead,) = found["AlertsDeadLettered"]
    assert dict(dead.attributes) == {"component": "intake", "reason": "malformed"}


def test_req_120_seconds_are_histograms_with_their_minimum_and_maximum(
    reader: InMemoryMetricReader,
) -> None:
    """REQ-120.6, OD-3: a duration is a histogram in seconds.

    Application Insights keeps a histogram's sum, count, minimum and maximum, so
    the dashboard's maximum of ``AlertToRecordSeconds`` reads the slowest one.
    """
    intake = Telemetry("intake")
    intake.seconds("AlertToRecordSeconds", 25.0)
    intake.seconds("AlertToRecordSeconds", 10.0)

    scope, (point,) = points(reader)["AlertToRecordSeconds"]

    assert scope == METRICS_NAMESPACE
    assert isinstance(point, HistogramDataPoint)
    assert (point.count, point.sum, point.min, point.max) == (2, 35.0, 10.0, 25.0)
    assert dict(point.attributes) == {"component": "intake"}


# Logs ------------------------------------------------------------------------------


def test_req_103_a_log_record_carries_only_the_allow_listed_fields_that_are_set(
    exported_logs: InMemoryLogRecordExporter,
) -> None:
    """REQ-103.2, OD-2: the exported record is the fixed message, its level and its fields.

    A field left unset is not on the record, and the logger is the component's.
    """
    Telemetry("intake").log(
        "incident recorded",
        outcome="created",
        incident_id="01JCXSYNTHETIC0000000000AB",
        duration_ms=12,
    )
    Telemetry("intake").log("duplicate dropped", level="WARNING", reason=None, attempt=2)

    first, second = (record.log_record for record in exported_logs.get_finished_logs())

    assert (first.body, first.severity_text) == ("incident recorded", "INFO")
    assert dict(first.attributes or {}) == {
        "component": "intake",
        "outcome": "created",
        "incident_id": "01JCXSYNTHETIC0000000000AB",
        "duration_ms": 12,
    }
    assert (second.severity_text, dict(second.attributes or {})) == (
        "WARN",
        {"component": "intake", "attempt": 2},
    )


def test_req_103_component_records_never_reach_the_root_logger() -> None:
    """REQ-103.2, ADR-0024: ``sre`` records are exported once, never through the root logger.

    In a function app the root logger is the Functions host's path, and in the
    session it is the host's export; a record there would be sent twice.
    """
    seen: list[str] = []

    class Seen(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            seen.append(record.name)

    handler = Seen()
    logging.getLogger().addHandler(handler)
    try:
        Telemetry("notifier").log("notice sent", outcome="sent")
    finally:
        logging.getLogger().removeHandler(handler)

    assert seen == []
    assert logging.getLogger(LOGGER_NAME).propagate is False


# Export set-up ---------------------------------------------------------------------


def test_req_103_export_is_set_up_for_metrics_and_sre_logs_signed_in_as_the_app(
    distro: Distro,
) -> None:
    """REQ-103.2, REQ-140.4, ADR-0024: the distro exports metrics and ``sre`` logs, with Entra.

    It signs in as the user-assigned identity named by ``AZURE_CLIENT_ID``, and
    tracing, library instrumentation, performance counters and live metrics are
    off. The namespace is written on the metrics. A second call sets nothing up.
    """
    assert configure_export(SETTINGS) is True
    assert configure_export(SETTINGS) is True

    (options,) = distro.calls
    assert options["connection_string"] == CONNECTION
    assert isinstance(options["credential"], ManagedIdentityCredential)
    assert options["logger_name"] == LOGGER_NAME
    assert options["disable_tracing"] is True
    assert options["enable_live_metrics"] is False
    assert options["enable_performance_counters"] is False
    assert options["instrumentation_options"] == {
        name: {"enabled": False} for name in INSTRUMENTED_LIBRARIES
    }
    assert "resource" not in options
    assert {(view._instrument_name, view._name) for view in options["views"]} == {
        (name, name) for name in METRIC_NAMES
    }
    assert os.environ[NAMESPACE_OPT_IN_SETTING] == "true"


def test_req_140_every_metric_the_code_records_by_name_has_a_view() -> None:
    """REQ-140.4, OD-3: the list of names is exactly what the agents record.

    The SDK lowercases an instrument's name, so a name missing from the list
    would reach Application Insights in lower case, and one left in the list
    after its last use would hide that the code stopped recording it.
    Names passed through a variable are checked by the tests' capture instead.
    """
    recorded = {
        name
        for path in AGENTS.rglob("*.py")
        for name in RECORDED.findall(path.read_text(encoding="utf-8"))
    }

    assert recorded == METRIC_NAMES


def test_req_140_without_its_view_a_metric_is_exported_in_lower_case() -> None:
    """Why :data:`METRIC_NAMES` exists: the SDK's own name for an instrument is lower case."""
    reader = InMemoryMetricReader()
    meter = MeterProvider(metric_readers=[reader], views=metric_views()).get_meter(
        METRICS_NAMESPACE
    )
    meter.create_counter("AlertsReceived").add(1)
    meter.create_counter("NotListedHere").add(1)

    assert set(points(reader)) == {"AlertsReceived", "notlistedhere"}


def test_req_103_every_library_the_distro_instruments_is_turned_off() -> None:
    """ADR-0024: the list covers every library the installed distro would instrument.

    A distro upgrade that adds one fails here, rather than exporting its spans
    or metrics unasked.
    """
    from azure.monitor.opentelemetry._constants import _ALL_SUPPORTED_INSTRUMENTED_LIBRARIES

    assert set(_ALL_SUPPORTED_INSTRUMENTED_LIBRARIES) <= set(INSTRUMENTED_LIBRARIES)


def test_req_103_the_read_server_names_its_role(distro: Distro) -> None:
    """ADR-0024: a process Azure does not name passes its role name as ``service.name``."""
    assert configure_export(SETTINGS, service_name="read-server") is True

    (options,) = distro.calls
    assert options["resource"].attributes["service.name"] == "read-server"


@pytest.mark.parametrize(
    ("settings", "missing"),
    [
        ({}, f"{CONNECTION_STRING_SETTING}, {CLIENT_ID_SETTING}"),
        ({CONNECTION_STRING_SETTING: CONNECTION}, CLIENT_ID_SETTING),
        ({CONNECTION_STRING_SETTING: " ", CLIENT_ID_SETTING: CLIENT_ID}, CONNECTION_STRING_SETTING),
    ],
)
def test_req_140_without_its_settings_a_component_runs_and_says_why_nothing_is_exported(
    distro: Distro, caplog: pytest.LogCaptureFixture, settings: dict[str, str], missing: str
) -> None:
    """REQ-140.4: a missing setting is logged by name, and nothing is set up or raised."""
    with caplog.at_level(logging.WARNING, logger="agents.telemetry"):
        assert configure_export(settings) is False

    assert distro.calls == []
    assert f"telemetry is not exported: {missing} not set" in caplog.text
    assert CONNECTION not in caplog.text


def test_req_140_a_distro_that_refuses_is_logged_and_tried_again_at_the_next_call(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """REQ-140.4: a set-up error is logged by its class, never raised, and not remembered."""
    refusing = Distro(ValueError(f"bad connection string {CONNECTION}"))
    monkeypatch.setattr("azure.monitor.opentelemetry.configure_azure_monitor", refusing)

    with caplog.at_level(logging.ERROR, logger="agents.telemetry"):
        assert configure_export(SETTINGS) is False
        assert configure_export(SETTINGS) is False

    assert len(refusing.calls) == 2
    assert "telemetry export could not be set up: ValueError" in caplog.text
    assert CONNECTION not in caplog.text


def test_req_103_the_session_sends_sre_logs_through_its_hosts_provider(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """REQ-103.2, ADR-0024: the session adds one handler on the host's logger provider.

    Called twice, it still adds one. Without a connection string its metrics
    are not exported, and the namespace is written for when they are.
    """
    exporter = InMemoryLogRecordExporter()
    provider = LoggerProvider()
    provider.add_log_record_processor(SimpleLogRecordProcessor(exporter))
    monkeypatch.setattr(agents.telemetry, "get_logger_provider", lambda: provider)

    export_through_host(None)
    export_through_host(None)
    Telemetry("session").log("session ended", reason="read_ok")

    sre = logging.getLogger(LOGGER_NAME)
    assert len([h for h in sre.handlers if isinstance(h, LoggingHandler)]) == 1
    (record,) = exporter.get_finished_logs()
    assert dict(record.log_record.attributes or {}) == {"component": "session", "reason": "read_ok"}
    assert agents.telemetry._own_meter_provider is None
    assert os.environ[NAMESPACE_OPT_IN_SETTING] == "true"


def test_req_140_the_session_exports_its_metrics_under_their_own_names(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """REQ-140.4, REQ-120.6, ADR-0024: the session's own meter provider keeps OD-3's names.

    The host's provider has no views, so the session builds one of its own with
    a connection string: signed in as the agent's identity, with no client ID,
    in the namespace ``SreLab/Skeleton``. A second call builds nothing, and a
    flush exports what the session counted.
    """
    created.clear()
    monkeypatch.setattr("azure.monitor.opentelemetry.exporter.AzureMonitorMetricExporter", Exported)

    export_through_host(CONNECTION)
    export_through_host(CONNECTION)
    Telemetry("session").count("SessionsStarted")
    Telemetry("session").seconds("AlertToSessionSeconds", 40.0)
    assert flush() is True

    (exporter,) = created
    assert exporter.options["connection_string"] == CONNECTION
    credential = exporter.options["credential"]
    assert isinstance(credential, ManagedIdentityCredential)
    assert exported_names(exporter.batches) == {
        (METRICS_NAMESPACE, "SessionsStarted"),
        (METRICS_NAMESPACE, "AlertToSessionSeconds"),
    }
    assert exported_roles(exporter.batches) == {SESSION_SERVICE_NAME}


def test_req_140_the_sessions_metrics_share_the_hosts_role(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """REQ-140.4, ADR-0024: the session's metrics take the resource of the host's logger provider.

    So its metrics and its logs come under one role, the agent's, and not
    under ``session`` beside the host's own name.
    """
    created.clear()
    monkeypatch.setattr("azure.monitor.opentelemetry.exporter.AzureMonitorMetricExporter", Exported)
    host = LoggerProvider(resource=Resource.create({"service.name": "sre-skeleton"}))
    monkeypatch.setattr(agents.telemetry, "get_logger_provider", lambda: host)

    export_through_host(CONNECTION)
    Telemetry("session").count("SessionsEnded", reason="read_ok")
    assert flush() is True

    (exporter,) = created
    assert exported_roles(exporter.batches) == {"sre-skeleton"}
    assert exported_names(exporter.batches) == {(METRICS_NAMESPACE, "SessionsEnded")}
    host.shutdown()


def test_req_140_a_session_exporter_that_cannot_be_built_is_logged(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """REQ-140.4: the session runs on without metrics export, and says why by class."""

    def refuse(**_: Any) -> None:
        raise ValueError(f"bad connection string {CONNECTION}")

    monkeypatch.setattr("azure.monitor.opentelemetry.exporter.AzureMonitorMetricExporter", refuse)

    with caplog.at_level(logging.ERROR, logger="agents.telemetry"):
        export_through_host(CONNECTION)

    assert agents.telemetry._own_meter_provider is None
    assert "session metrics export could not be set up: ValueError" in caplog.text
    assert CONNECTION not in caplog.text


# Flush -----------------------------------------------------------------------------


def test_req_140_flush_exports_metrics_then_logs_within_the_time_allowed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """REQ-140.4, ADR-0024: both providers are flushed, each within what is left of 2 s."""
    meters, loggers = Provider(), Provider()
    providers(monkeypatch, meters, loggers)

    assert flush() is True

    assert len(meters.budgets) == 1
    assert len(loggers.budgets) == 1
    assert 0 <= loggers.budgets[0] <= meters.budgets[0] <= 2_000


def test_req_140_a_flush_that_fails_or_times_out_is_logged_and_never_raised(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """REQ-140.4: an export error or refusal is logged by its class, and the caller goes on."""
    providers(
        monkeypatch, Provider(error=ConnectionError("ingestion down")), Provider(answer=False)
    )

    with caplog.at_level(logging.WARNING, logger="agents.telemetry"):
        assert flush() is True

    assert "telemetry flush failed: ConnectionError" in caplog.text
    assert "telemetry flush timed out: Provider" in caplog.text


def test_req_140_a_slow_export_holds_the_caller_no_longer_than_the_limit(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """REQ-140.4, ADR-0024: an ingestion endpoint that hangs cannot hold an invocation."""
    slow = Provider()
    slow.release.clear()
    providers(monkeypatch, slow, Provider())

    with caplog.at_level(logging.WARNING, logger="agents.telemetry"):
        finished = flush(timeout_seconds=0.05)
    slow.release.set()

    assert finished is False
    assert "telemetry flush did not finish in 0.1 s" in caplog.text


def test_req_140_providers_that_cannot_flush_are_skipped(monkeypatch: pytest.MonkeyPatch) -> None:
    """With no SDK provider installed (no export set up), flushing does nothing and succeeds."""
    providers(monkeypatch, object(), object())

    assert flush() is True
