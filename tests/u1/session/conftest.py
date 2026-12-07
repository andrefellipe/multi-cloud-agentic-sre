"""Fixtures for the skeleton session's tests (plan Step 35).

The model is the ScriptedModel and the Gateway the StubGateway
(``tests/u1/session/scripted.py``); the incident table is moto
(tests/u1/conftest.py), and the clock is fake.
"""

from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from agents.investigator.gateway import GatewayError, ToolReply
from agents.investigator.k8s_read import K8sRead
from agents.investigator.skeleton import SkeletonInvestigator
from agents.ledger.dynamodb import DynamoLedgerStore
from agents.ledger.ledger import IncidentLedger
from agents.session.session import SkeletonSession
from agents.telemetry import Telemetry
from tests.u1.session.scripted import (
    CLUSTER_ID,
    GATEWAY_TOOL,
    NAMESPACE,
    ScriptedModel,
    StubGateway,
    Turn,
)

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"


@pytest.fixture
def pod_listing() -> ToolReply:
    """rancher-ai-mcp's answer for the pods of otel-demo, recorded from the lab: three pods."""
    text = (FIXTURES / "gateway" / "list-pods-otel-demo.json").read_text(encoding="utf-8")
    return ToolReply(is_error=False, text=text)


@dataclass
class RecordingMetrics:
    """The session's metrics, kept in memory: counts by (metric, reason), and durations."""

    counts: dict[tuple[str, str | None], int] = field(default_factory=dict)
    durations: dict[str, list[float]] = field(default_factory=dict)

    def count(self, metric: str, value: int = 1, *, reason: str | None = None) -> None:
        self.counts[(metric, reason)] = self.counts.get((metric, reason), 0) + value

    def seconds(self, metric: str, value: float) -> None:
        self.durations.setdefault(metric, []).append(value)


@dataclass
class Deferred:
    """A background runner that keeps the work until the test runs it."""

    work: list[Callable[[], None]] = field(default_factory=list)

    def __call__(self, work: Callable[[], None]) -> None:
        self.work.append(work)

    def run_all(self) -> None:
        while self.work:
            self.work.pop(0)()


@dataclass
class SessionUnderTest:
    session: SkeletonSession
    model: ScriptedModel
    gateway: StubGateway
    ledger: IncidentLedger
    metrics: RecordingMetrics
    pauses: list[float]
    deferred: Deferred | None


@pytest.fixture
def make_session(pipeline: Any, fake_clock: Any) -> Callable[..., SessionUnderTest]:
    """Build the session on the moto table, with the scripted model and the stub Gateway.

    The background work runs at once, unless ``defer`` is set; then the test runs it.
    """

    def make(
        turns: list[Turn | Exception],
        replies: list[ToolReply | GatewayError] | None = None,
        *,
        defer: bool = False,
        read: Callable[[], K8sRead] | None = None,
    ) -> SessionUnderTest:
        model = ScriptedModel(turns)
        gateway = StubGateway(list(replies or []))
        pauses: list[float] = []

        async def pause(seconds: float) -> None:
            pauses.append(seconds)

        def new_read() -> K8sRead:
            return K8sRead(
                caller=gateway,
                gateway_tool=GATEWAY_TOOL,
                cluster_id=CLUSTER_ID,
                namespace=NAMESPACE,
                clock=fake_clock.now,
                pause=pause,
            )

        ledger = IncidentLedger(
            DynamoLedgerStore(pipeline.dynamodb, pipeline.table_name),
            clock=fake_clock.now,
            sleep=lambda _: None,
        )
        investigator = SkeletonInvestigator(model=lambda: model, read=read or new_read, step_cap=3)
        metrics = RecordingMetrics()
        deferred = Deferred() if defer else None
        session = SkeletonSession(
            ledger,
            investigator,
            metrics=metrics,
            background=deferred if deferred is not None else (lambda work: work()),
            telemetry=Telemetry("session"),
            clock=fake_clock.now,
        )
        return SessionUnderTest(session, model, gateway, ledger, metrics, pauses, deferred)

    return make


_EXPORTER = InMemorySpanExporter()


@pytest.fixture
def spans() -> Iterator[InMemorySpanExporter]:
    """The spans the session finishes, from an in-memory exporter on the global provider.

    OpenTelemetry lets a process set its tracer provider once; later tests reuse it.
    """
    if not isinstance(trace.get_tracer_provider(), TracerProvider):
        provider = TracerProvider()
        provider.add_span_processor(SimpleSpanProcessor(_EXPORTER))
        trace.set_tracer_provider(provider)
    _EXPORTER.clear()
    yield _EXPORTER
    _EXPORTER.clear()
