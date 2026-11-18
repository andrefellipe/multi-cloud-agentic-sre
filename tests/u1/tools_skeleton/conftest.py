"""Fixtures for the tests of tools/skeleton/verify.py (plan Step 38).

The verification's logic runs against ``FakeSources``: incident records built
from contract C3, and the metric, span, access review and Gateway answers a test
chooses. The AWS adapter runs against moto, an httpx mock of Rancher's Kubernetes
proxy, an in-process MCP server standing in for the Gateway, and a botocore
Stubber for the Gateway lookup. Nothing reaches a network.
"""

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from agents.contracts.incident import DenyReason, Incident, ReadErrorKind
from agents.investigator.gateway import GatewayError, ToolReply
from tools.skeleton import verify

BASE = datetime(2026, 11, 12, 23, 30, tzinfo=UTC)
INCIDENT_ID = "01KA0000000000000000000000"
POD_NAMES = ("checkout-5b6c7d8e9-r7t2m", "flagd-6d7e8f9a0-p3q8w", "payment-7c9d5f6b8-x2k4q")
GOOD_SPANS = (
    "invoke_agent skeleton",
    "execute_event_loop_cycle",
    "chat",
    verify.TOOL_SPAN,
    "skeleton_session",
)


def build_incident(
    *,
    base: datetime = BASE,
    record_after: float = 7.2,
    start_after: float | None = 41.0,
    status: str = "escalated",
    reason: str | None = "skeleton_read_done",
    ended: str | None = "read_ok",
    calls: Sequence[tuple[str, str]] = (("k8s_read", "allowed"),),
    read_ok: bool = True,
    pods: int = 3,
    suspect: bool = False,
    incident_id: str = INCIDENT_ID,
) -> Incident:
    """An incident record as the ledger keeps it (C3), at the stage a test needs."""
    recorded = base + timedelta(seconds=record_after)
    started = base + timedelta(seconds=start_after) if start_after is not None else None
    ended_at = (started or recorded) + timedelta(seconds=9)
    document: dict[str, Any] = {
        "incident_id": incident_id,
        "service": "payment",
        "status": status,
        "severity": "critical",
        "alerts": [
            {
                "idempotency_key": "f" * 64,
                "fingerprint": "a3f9c2e17b4d6085",
                "alertname": "PaymentErrorRatioHigh",
                "severity": "critical",
                "starts_at": base,
                "starts_at_suspect": suspect,
                "recorded_at": recorded,
            }
        ],
        "alert_count": 1,
        "timestamps": {
            "alert_fired": base,
            "alert_fired_suspect": suspect,
            "record_created": recorded,
            "session_requested": recorded,
            "session_started": started,
            "escalated": ended_at if status == "escalated" else None,
        },
        "escalation_reason": reason,
        "created_at": recorded,
    }
    if ended is not None:
        document["last_session"] = {
            "session_id": f"sre-lab-incident-{incident_id}",
            "ended_reason": ended,
            "ended_at": ended_at,
            "tool_calls": [
                {"tool": tool, "started_at": ended_at, "duration_ms": 850, "decision": decision}
                for tool, decision in calls
            ],
        }
        document["read_check"] = {
            "namespace": "otel-demo",
            "succeeded": read_ok,
            "item_count": pods if read_ok else None,
            "item_names": list(POD_NAMES[:pods]) if read_ok else [],
            "error_kind": None if read_ok else "unreachable",
            "completed_at": ended_at,
        }
    return Incident.model_validate(document)


@dataclass
class FakeTime:
    """A clock whose sleep moves both its wall time and its monotonic time."""

    current: datetime = BASE + timedelta(minutes=3)
    ticks: float = 0.0
    sleeps: list[float] = field(default_factory=list)

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.ticks += seconds
        self.current += timedelta(seconds=seconds)

    def monotonic(self) -> float:
        return self.ticks

    def now(self) -> datetime:
        return self.current

    def clock(self) -> verify.Clock:
        return verify.Clock(sleep=self.sleep, monotonic=self.monotonic, now=self.now)


def _next[T](readings: list[T]) -> T:
    """Each call takes the next reading; the last one repeats."""
    return readings.pop(0) if len(readings) > 1 else readings[0]


@dataclass
class FakeSources:
    """The evidence a test chooses, and a record of what the verification asked for."""

    incidents: list[Incident | None] = field(default_factory=lambda: [build_incident()])
    spans: list[list[str]] = field(default_factory=lambda: [list(GOOD_SPANS)])
    metrics: dict[str, list[list[float]]] = field(
        default_factory=lambda: {"AlertToSessionSeconds": [[41.0]], "SessionsEnded": [[1.0]]}
    )
    answers: dict[str, bool] | list[bool] | verify.VerifyError = field(default_factory=dict)
    """By review label, the answers that differ from the expected ones; or every answer."""
    tools: tuple[str, ...] | GatewayError = (verify.GATEWAY_TOOL,)
    unlisted: ToolReply | GatewayError = field(
        default_factory=lambda: GatewayError(
            ReadErrorKind.DENIED, "the tool is not in the catalogue", DenyReason.NOT_IN_CATALOGUE
        )
    )
    log_counts: list[int] = field(default_factory=lambda: [1])
    asked: list[tuple[Any, ...]] = field(default_factory=list)

    def find_incident(self, service: str, since: datetime) -> Incident | None:
        self.asked.append(("find_incident", service, since))
        return _next(self.incidents)

    def get_incident(self, incident_id: str) -> Incident | None:
        self.asked.append(("get_incident", incident_id))
        return _next(self.incidents)

    def span_names(self, incident_id: str, since: datetime) -> list[str]:
        self.asked.append(("span_names", incident_id, since))
        return list(_next(self.spans))

    def metric_values(
        self, metric: str, dimensions: dict[str, str], statistic: str, start: datetime
    ) -> list[float]:
        self.asked.append(("metric_values", metric, dict(dimensions), statistic, start))
        return list(_next(self.metrics.get(metric, [[]])))

    def answer_access_reviews(self, reviews: Sequence[verify.Review]) -> list[bool]:
        self.asked.append(("answer_access_reviews", tuple(reviews)))
        if isinstance(self.answers, verify.VerifyError):
            raise self.answers
        if isinstance(self.answers, list):
            return list(self.answers)
        overrides = self.answers
        return [overrides.get(review.label(), review.expect_allowed) for review in reviews]

    def gateway_tools(self) -> tuple[str, ...]:
        self.asked.append(("gateway_tools",))
        if isinstance(self.tools, GatewayError):
            raise self.tools
        return self.tools

    def call_unlisted_tool(self) -> ToolReply:
        self.asked.append(("call_unlisted_tool",))
        if isinstance(self.unlisted, GatewayError):
            raise self.unlisted
        return self.unlisted

    def gateway_log_entries(self, words: str, since: datetime) -> int:
        self.asked.append(("gateway_log_entries", words, since))
        return _next(self.log_counts)


@pytest.fixture
def fake_time() -> FakeTime:
    return FakeTime()


@pytest.fixture
def sources() -> FakeSources:
    return FakeSources()
