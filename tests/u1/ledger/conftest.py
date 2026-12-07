"""Fixtures for the ledger's tests (plan Step 23): the in-memory Cosmos container,
the fake clock, and no sleeping."""

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

import pytest

from agents.contracts.alert import AlertRecord
from agents.contracts.settings import SkeletonSettings
from agents.ledger.cosmos import CosmosLedgerStore
from agents.ledger.ledger import AppliedAlert, IncidentLedger
from tests.u1.fakes import notifications
from tests.u1.fakes.cosmos import FakeContainer


@dataclass
class RecordingMetrics:
    """A MetricSink that remembers every count."""

    counts: dict[str, int] = field(default_factory=dict)

    def count(self, metric: str, value: int = 1, *, reason: str | None = None) -> None:
        self.counts[metric] = self.counts.get(metric, 0) + value


@dataclass
class LedgerUnderTest:
    ledger: IncidentLedger
    container: FakeContainer
    metrics: RecordingMetrics
    sleeps: list[float]
    clock: Any

    def alert(
        self,
        service: str = "payment",
        *,
        severity: str = "critical",
        alertname: str = "PaymentErrorRatioHigh",
        resolved: bool = False,
        seconds_ago: float = 25,
    ) -> AlertRecord:
        """An alert that started ``seconds_ago`` before the fake clock's present."""
        body = notifications.notification(
            service=service,
            severity=severity,
            alertname=alertname,
            resolved=resolved,
            fired_at=self.clock.now() - timedelta(seconds=seconds_ago),
        )
        return notifications.record(body, self.clock.now())

    def apply(self, alert: AlertRecord) -> AppliedAlert:
        return self.ledger.apply_alert(alert, self.clock.now())

    def markers(self) -> dict[str, str]:
        return {
            marker["service"]: marker["incident_id"]
            for marker in self.container.documents("open_incident_marker")
        }


@pytest.fixture
def make_ledger(fake_clock: Any) -> Callable[..., LedgerUnderTest]:
    """Build a ledger on a new in-memory container, with the fake clock and a recording sleep."""

    def make(settings: SkeletonSettings | None = None) -> LedgerUnderTest:
        container = FakeContainer(fake_clock.now)
        metrics = RecordingMetrics()
        sleeps: list[float] = []
        ledger = IncidentLedger(
            CosmosLedgerStore(container),
            settings,
            metrics=metrics,
            clock=fake_clock.now,
            sleep=sleeps.append,
        )
        return LedgerUnderTest(ledger, container, metrics, sleeps, fake_clock)

    return make
