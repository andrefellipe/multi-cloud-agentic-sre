"""Fixtures shared by u1's tests.

No test reaches a network or a real account: the Azure services are in-memory
fakes (``tests/u1/fakes/``), and the clock moves only when a test moves it. The
fixture files are under ``fixtures/azure/``; every ID, address and value in them
is synthetic.
"""

import json
import logging
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

import agents.telemetry
from tests.u1.fakes.pipeline import AzurePipeline
from tests.u1.fakes.pipeline import build as build_azure_pipeline

JSON = dict[str, Any]


@dataclass
class FakeClock:
    """A UTC clock that moves only when a test moves it, at millisecond precision."""

    current: datetime = field(
        default_factory=lambda: datetime(2026, 11, 12, 23, 32, 30, tzinfo=UTC)
    )

    def now(self) -> datetime:
        return self.current

    def advance(self, **delta: float) -> datetime:
        self.current += timedelta(**delta)
        return self.current


@pytest.fixture
def fake_clock() -> FakeClock:
    return FakeClock()


_STANDARD_RECORD_FIELDS = frozenset(logging.LogRecord("", 0, "", 0, "", None, None).__dict__)
"""What every log record carries; anything else on a record came from ``extra``."""


class _RecordCapture(logging.Handler):
    """Keeps each ``sre`` record as its message, level and the fields it was given."""

    def __init__(self, records: list[JSON]) -> None:
        super().__init__(level=logging.NOTSET)
        self._records = records

    def emit(self, record: logging.LogRecord) -> None:
        fields = {k: v for k, v in record.__dict__.items() if k not in _STANDARD_RECORD_FIELDS}
        self._records.append(
            {"message": record.getMessage(), "level": record.levelname, "logger": record.name}
            | fields
        )


@dataclass
class _InstrumentCapture:
    """Stands in for one counter or histogram and keeps every measurement, in order."""

    name: str
    measurements: list[tuple[str, float, dict[str, str]]]

    def add(self, value: float, attributes: dict[str, str]) -> None:
        # A name missing from the list would be exported in lower case (ADR-0024).
        assert self.name in agents.telemetry.METRIC_NAMES, f"{self.name} not in METRIC_NAMES"
        self.measurements.append((self.name, float(value), dict(attributes)))

    record = add


@dataclass
class TelemetryCapture:
    """What the components recorded: their ``sre`` log records and each measurement.

    The OpenTelemetry SDK sums a counter's measurements before any reader sees
    them, so the capture stands in for the instruments and keeps each one; how
    they are exported is tested on the real SDK in ``tests/u1/test_telemetry.py``.
    """

    records: list[JSON] = field(default_factory=list)
    measurements: list[tuple[str, float, dict[str, str]]] = field(default_factory=list)

    def logs(self) -> list[JSON]:
        return list(self.records)

    @property
    def raw(self) -> str:
        """Everything recorded, as one text, for checks that a value never got in."""
        return json.dumps([self.records, self.measurements], default=str)

    def metrics(self, name: str, **dimensions: str) -> list[float]:
        """The values recorded for one metric, optionally only those with these dimensions."""
        return [
            value
            for metric, value, attributes in self.measurements
            if metric == name and all(attributes.get(k) == v for k, v in dimensions.items())
        ]

    def dimensions(self, name: str) -> list[dict[str, str]]:
        """The attributes of each measurement of one metric, in order."""
        return [attributes for metric, _, attributes in self.measurements if metric == name]


@pytest.fixture
def telemetry(monkeypatch: pytest.MonkeyPatch) -> Iterator[TelemetryCapture]:
    """What the components under test log and count, through :mod:`agents.telemetry`."""
    capture = TelemetryCapture()
    monkeypatch.setattr(
        agents.telemetry, "_counter", lambda name: _InstrumentCapture(name, capture.measurements)
    )
    monkeypatch.setattr(
        agents.telemetry, "_histogram", lambda name: _InstrumentCapture(name, capture.measurements)
    )
    handler = _RecordCapture(capture.records)
    sre = logging.getLogger(agents.telemetry.LOGGER_NAME)
    sre.addHandler(handler)
    try:
        yield capture
    finally:
        sre.removeHandler(handler)


@pytest.fixture(autouse=True)
def _telemetry_kept_to_the_test(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Undoes what a test's telemetry setup leaves in the process.

    The handlers it put on the ``sre`` logger, the namespace setting it wrote
    into the environment (set, then removed, so that the teardown removes
    whatever the test wrote), the flag that says export is set up, and a meter
    provider the session's setup built, which is shut down.
    """
    monkeypatch.setenv(agents.telemetry.NAMESPACE_OPT_IN_SETTING, "unset")
    monkeypatch.delenv(agents.telemetry.NAMESPACE_OPT_IN_SETTING)
    monkeypatch.setattr(agents.telemetry, "_configured", False)
    monkeypatch.setattr(agents.telemetry, "_meter", agents.telemetry._meter)
    monkeypatch.setattr(agents.telemetry, "_own_meter_provider", None)
    monkeypatch.setattr(agents.telemetry, "_counters", {})
    monkeypatch.setattr(agents.telemetry, "_histograms", {})
    sre = logging.getLogger(agents.telemetry.LOGGER_NAME)
    handlers = list(sre.handlers)
    try:
        yield
    finally:
        sre.handlers[:] = handlers
        built = agents.telemetry._own_meter_provider
        shutdown = getattr(built, "shutdown", None)
        if shutdown is not None:
            shutdown()


@pytest.fixture
def azure_pipeline(fake_clock: FakeClock) -> AzurePipeline:
    """The Azure pipeline on in-memory fakes of Cosmos DB and Service Bus."""
    return build_azure_pipeline(fake_clock.now)
