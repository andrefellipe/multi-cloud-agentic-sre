"""Fixtures shared by u1's tests.

No test reaches a network or a real account: the Azure services are in-memory
fakes (``tests/u1/fakes/``), and the clock moves only when a test moves it. The
fixture files are under ``fixtures/azure/``; every ID, address and value in them
is synthetic.
"""

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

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


@dataclass
class TelemetryCapture:
    """The JSON lines the components printed: Powertools log lines and embedded metrics."""

    read: Callable[[], str]
    lines: list[JSON] = field(default_factory=list)
    raw: str = ""

    def refresh(self) -> None:
        text = self.read()
        self.raw += text
        for line in text.splitlines():
            line = line.strip()
            if line.startswith("{"):
                self.lines.append(json.loads(line))

    def logs(self) -> list[JSON]:
        self.refresh()
        return [line for line in self.lines if "_aws" not in line]

    def metrics(self, name: str, **dimensions: str) -> list[float]:
        """The values emitted for one metric, optionally only those with these dimensions.

        Embedded metric format allows a single value or a list of values.
        """
        self.refresh()
        values: list[float] = []
        for line in self.lines:
            if (
                name in line
                and "_aws" in line
                and all(line.get(k) == v for k, v in dimensions.items())
            ):
                value = line[name]
                values.extend(float(v) for v in (value if isinstance(value, list) else [value]))
        return values

    def metric_dimensions(self) -> list[tuple[str, list[str]]]:
        """Each metric line's metric name and its dimension names, in order."""
        self.refresh()
        found = []
        for line in self.lines:
            if "_aws" in line:
                directive = line["_aws"]["CloudWatchMetrics"][0]
                for metric in directive["Metrics"]:
                    found.append((metric["Name"], list(directive["Dimensions"][0])))
        return found


@pytest.fixture
def telemetry(capsys: pytest.CaptureFixture[str]) -> TelemetryCapture:
    """What the components under test print to standard output, parsed."""
    return TelemetryCapture(read=lambda: capsys.readouterr().out)


@pytest.fixture
def azure_pipeline(fake_clock: FakeClock) -> AzurePipeline:
    """The Azure pipeline on in-memory fakes of Cosmos DB and Service Bus."""
    return build_azure_pipeline(fake_clock.now)
