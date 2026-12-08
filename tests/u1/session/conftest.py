"""Fixtures for the session's tests (plan Steps 31 and 32).

Nothing here reaches a network or an account:

- Claude on Foundry is a scripted ``httpx2`` mock transport under the real
  ``AsyncAnthropicFoundry`` client and Agent Framework, answering with the
  synthetic recordings in ``tests/u1/fixtures/azure/foundry/``;
- the tool gateway is a scripted ``httpx`` mock transport under the real gateway
  client, answering with ``tests/u1/fixtures/azure/gateway/``;
- the identity is :class:`FakeCredential`, which hands out made-up tokens and
  remembers the scopes asked for;
- the incident store is the in-memory Cosmos DB container of
  ``tests/u1/fakes/``, opened through the real consumer and ledger.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx
import httpx2
import pytest
from azure.core.credentials import AccessToken
from azure.core.exceptions import ClientAuthenticationError
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from agents.investigator.k8s_read import K8sRead
from agents.investigator.skeleton import SkeletonInvestigator
from agents.investigator.tool_gateway import GatewayClient, gateway_token
from agents.session.app import foundry_client
from agents.session.session import SkeletonSession
from agents.session.settings import SessionSettings
from agents.telemetry import Telemetry
from tests.u1.fakes import notifications
from tests.u1.fakes.pipeline import AzurePipeline

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "azure"
GATEWAY_URL = "https://gateway.example.test/k8s-tools/mcp"
GATEWAY_AUDIENCE = "api://00000000-0000-4000-8000-000000000001"
ENVIRON = {
    "SKELETON_MODEL_ID": "claude-haiku-5-5",
    "CLAUDE_FOUNDRY_RESOURCE": "fdy-sre-lab-synthetic",
    "GATEWAY_URL": GATEWAY_URL,
    "GATEWAY_AUDIENCE": GATEWAY_AUDIENCE,
    "COSMOS_ENDPOINT": "https://cosmos-sre-lab-synthetic.documents.azure.com:443/",
}
"""The hosted agent's settings, all synthetic: no real resource is named."""


def fixture(folder: str, name: str) -> str:
    return (FIXTURES / folder / name).read_text(encoding="utf-8")


@dataclass
class FakeCredential:
    """A managed identity that hands out made-up tokens, or fails when told to."""

    fail: bool = False
    scopes: list[str] = field(default_factory=list)

    def get_token(self, *scopes: str, **_: Any) -> AccessToken:
        self.scopes.extend(scopes)
        if self.fail:
            raise ClientAuthenticationError("the identity endpoint gave no token")
        return AccessToken(f"synthetic-token-{len(self.scopes)}", 4_102_444_800)


Answer = tuple[int, str] | Exception | float
"""A status and a fixture's name; or an error to raise; or, for the gateway, seconds to stall."""


@dataclass
class Foundry:
    """Claude on Foundry, scripted: each model call takes the next answer."""

    answers: list[Answer] = field(default_factory=list)
    requests: list[httpx2.Request] = field(default_factory=list)

    def handle(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        answer = self.answers.pop(0) if self.answers else (200, "end-turn-no-call.json")
        if isinstance(answer, Exception):
            raise answer
        assert isinstance(answer, tuple), "Foundry answers with a status and a fixture"
        status, name = answer
        headers = {"content-type": "application/json", "retry-after-ms": "1"}
        return httpx2.Response(status, text=fixture("foundry", name), headers=headers)

    def bodies(self) -> list[dict[str, Any]]:
        return [json.loads(request.content) for request in self.requests]


@dataclass
class Gateway:
    """The tool gateway, scripted: each call takes the next answer (status, fixture)."""

    answers: list[Answer] = field(default_factory=list)
    requests: list[httpx.Request] = field(default_factory=list)

    async def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        answer = self.answers.pop(0) if self.answers else (200, "tools-call-listed.json")
        if isinstance(answer, Exception):
            raise answer
        if isinstance(answer, float):
            await asyncio.sleep(answer)
            answer = (200, "tools-call-listed.json")
        status, name = answer
        return httpx.Response(
            status,
            text=fixture("gateway", name),
            headers={"content-type": "application/json"},
        )

    def bodies(self) -> list[dict[str, Any]]:
        return [json.loads(request.content) for request in self.requests]


@dataclass
class RecordingMetrics:
    """The session's metrics, kept in memory: counts by (metric, reason), and durations."""

    counts: dict[tuple[str, str | None], int] = field(default_factory=dict)
    durations: dict[str, list[float]] = field(default_factory=dict)

    def count(self, metric: str, value: int = 1, *, reason: str | None = None) -> None:
        self.counts[(metric, reason)] = self.counts.get((metric, reason), 0) + value

    def seconds(self, metric: str, value: float) -> None:
        self.durations.setdefault(metric, []).append(value)


def open_incident(pipeline: AzurePipeline, service: str = "payment") -> dict[str, Any]:
    """Record a critical alert through the consumer, and return its session start (C4)."""
    fired_at = pipeline.clock() - timedelta(seconds=25)
    pipeline.deliver(notifications.notification(service=service, fired_at=fired_at))
    (request,) = [r for r in pipeline.requests() if r["service"] == service]
    return request


@dataclass
class SessionUnderTest:
    session: SkeletonSession
    pipeline: AzurePipeline
    foundry: Foundry
    gateway: Gateway
    credential: FakeCredential
    metrics: RecordingMetrics
    pauses: list[float]

    def open_incident(self, service: str = "payment") -> dict[str, Any]:
        return open_incident(self.pipeline, service)


@pytest.fixture
def make_session(azure_pipeline: AzurePipeline, fake_clock: Any) -> Callable[..., SessionUnderTest]:
    """Build the session on the in-memory store, with Foundry and the gateway scripted."""

    def make(
        foundry: list[Answer] | None = None,
        gateway: list[Answer] | None = None,
        *,
        credential: FakeCredential | None = None,
        time_limit_seconds: float = 180.0,
        read: Callable[[str, str], K8sRead] | None = None,
    ) -> SessionUnderTest:
        settings = SessionSettings.from_environ(ENVIRON)
        identity = credential or FakeCredential()
        model = Foundry(list(foundry or []))
        tools = Gateway(list(gateway or []))
        pauses: list[float] = []

        async def pause(seconds: float) -> None:
            pauses.append(seconds)

        client = foundry_client(
            settings,
            identity,
            http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(model.handle)),
        )
        caller = GatewayClient(
            GATEWAY_URL,
            gateway_token(identity, GATEWAY_AUDIENCE),
            transport=httpx.MockTransport(tools.handle),
        )

        def new_read(incident_id: str, session_id: str) -> K8sRead:
            return K8sRead(
                caller=caller,
                namespace=settings.skeleton.demo_namespace,
                incident_id=incident_id,
                session_id=session_id,
                clock=fake_clock.now,
                pause=pause,
            )

        investigator = SkeletonInvestigator(
            client=lambda: client,
            model=settings.model_id,
            read=read or new_read,
            step_cap=settings.skeleton.skeleton_step_cap,
            time_limit_seconds=time_limit_seconds,
        )
        metrics = RecordingMetrics()
        session = SkeletonSession(
            azure_pipeline.ledger,
            investigator,
            metrics=metrics,
            telemetry=Telemetry("session"),
            clock=fake_clock.now,
        )
        return SessionUnderTest(session, azure_pipeline, model, tools, identity, metrics, pauses)

    return make


_EXPORTER = InMemorySpanExporter()
_EXPORTING: set[int] = set()


@pytest.fixture
def spans() -> Iterator[InMemorySpanExporter]:
    """The spans the session finishes, from an in-memory exporter on the global provider.

    OpenTelemetry lets a process set its tracer provider once; later tests reuse it,
    whoever set it, and the exporter is added to it once.
    """
    provider = trace.get_tracer_provider()
    if not isinstance(provider, TracerProvider):
        provider = TracerProvider()
        trace.set_tracer_provider(provider)
    if id(provider) not in _EXPORTING:
        provider.add_span_processor(SimpleSpanProcessor(_EXPORTER))
        _EXPORTING.add(id(provider))
    _EXPORTER.clear()
    yield _EXPORTER
    _EXPORTER.clear()
