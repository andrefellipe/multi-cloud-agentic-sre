"""The Azure pipeline in memory: the incident container and the two queues, wired
to the real ledger, consumer, sweep and starter with a fake clock and no sleeping."""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from agents.contracts.incident import Incident
from agents.intake.consumer import ConsumerSettings, IntakeConsumer
from agents.ledger.cosmos import CosmosLedgerStore
from agents.ledger.ledger import IncidentLedger
from agents.sweep.sweep import RecoverySweep
from agents.telemetry import Telemetry
from tests.u1.fakes.cosmos import FakeContainer
from tests.u1.fakes.service_bus import FakeMessage, FakeQueue


@dataclass
class AzurePipeline:
    clock: Callable[[], datetime]
    container: FakeContainer
    alerts: FakeQueue
    session_starts: FakeQueue
    ledger: IncidentLedger
    consumer: IntakeConsumer
    sweep: RecoverySweep
    sleeps: list[float] = field(default_factory=list)

    def consume(self, message: FakeMessage) -> dict[str, int]:
        """The pipeline app's Service Bus function, for :meth:`FakeQueue.run`."""
        return self.consumer.handle(
            message.get_body(), queue=self.alerts.name, delivery_count=message.delivery_count
        )

    def deliver(self, *bodies: dict[str, Any] | str) -> list[BaseException | None]:
        """Enqueue notifications as the webhook does, then run the consumer over the queue."""
        for body in bodies:
            self.alerts.send(body if isinstance(body, str) else json.dumps(body))
        return self.alerts.run(self.consume)

    def incidents(self) -> list[Incident]:
        """Every incident, oldest first (incident IDs are ULIDs)."""
        found = [Incident.model_validate(d) for d in self.container.documents("incident")]
        return sorted(found, key=lambda incident: incident.incident_id)

    def requests(self) -> list[dict[str, Any]]:
        """The session starts waiting on the queue, parsed."""
        return [json.loads(body) for body in self.session_starts.bodies()]


def build(clock: Callable[[], datetime]) -> AzurePipeline:
    container = FakeContainer(clock)
    alerts = FakeQueue("alerts", clock)
    session_starts = FakeQueue("session-starts", clock)
    sleeps: list[float] = []
    ledger = IncidentLedger(
        CosmosLedgerStore(container),
        metrics=Telemetry("ledger"),
        clock=clock,
        sleep=sleeps.append,
    )
    consumer = IntakeConsumer(ConsumerSettings(), ledger, session_starts, clock=clock)
    sweep = RecoverySweep(ledger, session_starts)
    return AzurePipeline(clock, container, alerts, session_starts, ledger, consumer, sweep, sleeps)
