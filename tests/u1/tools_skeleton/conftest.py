"""Fixtures for the tests of tools/skeleton/verify.py (plan Step 34).

The verification's logic runs against ``FakeSources``: incident records built
from contract C3, and the span, access review, gateway and Azure Resource
Manager answers a test chooses. The Azure adapter runs against an in-memory
Cosmos DB container, a fake Key Vault, and one httpx mock transport that stands
in for Log Analytics, Azure Resource Manager, Rancher, the tool gateway and the
read server. Nothing reaches a network.

Every ID and address here is a placeholder: the zero-filled subscription, made-up
object IDs and the reserved ``.test`` domain.
"""

import json
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from agents.contracts.incident import Incident
from tools.skeleton import verify

BASE = datetime(2026, 12, 9, 10, 30, tzinfo=UTC)
INCIDENT_ID = "01KA0000000000000000000000"
POD_NAMES = ("checkout-5b6c7d8e9-r7t2m", "flagd-6d7e8f9a0-p3q8w", "payment-7c9d5f6b8-x2k4q")
GOOD_SPANS = (
    "POST /responses",
    verify.SESSION_SPAN,
    "chat claude-haiku-5-5",
    verify.TOOL_SPAN,
    "chat claude-haiku-5-5",
)

SUBSCRIPTION = "/subscriptions/00000000-0000-0000-0000-000000000000"
GATEWAY_OID = "11111111-2222-3333-4444-555555555555"
AGENT_OID = "66666666-7777-8888-9999-aaaaaaaaaaaa"
OTHER_OID = "bbbbbbbb-cccc-dddd-eeee-ffffffffffff"
WORKSPACE = "12345678-0000-0000-0000-000000000000"
PERMANENT_OUTPUT: dict[str, str] = {
    "cosmos_endpoint": "https://cosmos-sre-lab-test.documents.azure.com:443/",
    "cosmos_database": "sre",
    "cosmos_container": "incidents",
    "log_analytics_workspace": WORKSPACE,
    "key_vault_url": "https://kv-sre-lab-test.vault.azure.net/",
    "key_vault_id": (
        f"{SUBSCRIPTION}/resourceGroups/rg-sre-lab/providers/Microsoft.KeyVault/vaults/kv-test"
    ),
    "rancher_token_secret_name": "rancher-agent-token",
    "rancher_url": "https://rancher.lab.example.test",
    "gateway_url": "https://apim-sre-lab-test.azure-api.net/tools/mcp",
    "gateway_principal_id": GATEWAY_OID,
    "tool_catalogue_id": (
        f"{SUBSCRIPTION}/resourceGroups/rg-sre-lab/providers/Microsoft.ApiManagement"
        "/service/apim-sre-lab-test/namedValues/tool-catalogue"
    ),
    "agent_principal_id": AGENT_OID,
}
LAB_OUTPUT: dict[str, str] = {
    "read_server_url": "https://ca-read-server.test.eastus2.azurecontainerapps.io/mcp",
    "read_server_resource_id": (
        f"{SUBSCRIPTION}/resourceGroups/rg-sre-lab-env/providers/Microsoft.App"
        "/containerApps/ca-read-server"
    ),
    "rancher_cluster_name": "aks-sre-lab",
}
PRIVATE_VALUES = (
    "rancher.lab.example.test",
    "00000000-0000-0000-0000-000000000000",
    GATEWAY_OID,
    AGENT_OID,
    WORKSPACE,
)
"""What no line the verification prints may hold."""


def azure_settings(**changes: str) -> verify.Azure:
    return verify.Azure.from_outputs([PERMANENT_OUTPUT, LAB_OUTPUT, changes])


def write_outputs(folder: Path, **changes: Any) -> tuple[Path, Path]:
    """The two layers' verify_configuration outputs, as Terraform writes them."""
    permanent = folder / "permanent.json"
    lab = folder / "lab.json"
    permanent.write_text(json.dumps({**PERMANENT_OUTPUT, **changes}), encoding="utf-8")
    lab.write_text(json.dumps(LAB_OUTPUT), encoding="utf-8")
    return permanent, lab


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
    return Incident.model_validate(
        incident_document(
            base=base,
            record_after=record_after,
            start_after=start_after,
            status=status,
            reason=reason,
            ended=ended,
            calls=calls,
            read_ok=read_ok,
            pods=pods,
            suspect=suspect,
            incident_id=incident_id,
        )
    )


def incident_document(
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
) -> dict[str, Any]:
    """The incident's fields, before the ledger adds its own (``id``, ``item_type``)."""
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
    return document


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


def _raise_or[T](value: T | verify.VerifyError) -> T:
    if isinstance(value, verify.VerifyError):
        raise value
    return value


@dataclass
class FakeSources:
    """The evidence a test chooses, and a record of what the verification asked for."""

    incidents: list[Incident | None] = field(default_factory=lambda: [build_incident()])
    spans: list[list[str]] = field(default_factory=lambda: [list(GOOD_SPANS)])
    answers: dict[str, bool] | list[bool] | verify.VerifyError = field(default_factory=dict)
    """By review label, the answers that differ from the expected ones; or every answer."""
    tools: tuple[str, ...] | verify.VerifyError = verify.CATALOGUE
    unlisted: verify.GatewayAnswer = field(
        default_factory=lambda: verify.GatewayAnswer(403, "not_in_catalogue")
    )
    denials: list[int] = field(default_factory=lambda: [1])
    direct_status: int = 401
    admission: verify.Admission = field(
        default_factory=lambda: verify.Admission(True, "Return401", (GATEWAY_OID,))
    )
    vault_roles: int | verify.VerifyError = 0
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

    def answer_access_reviews(self, reviews: Sequence[verify.Review]) -> list[bool]:
        self.asked.append(("answer_access_reviews", tuple(reviews)))
        answers = _raise_or(self.answers)
        if isinstance(answers, list):
            return list(answers)
        return [answers.get(review.label(), review.expect_allowed) for review in reviews]

    def catalogue(self) -> tuple[str, ...]:
        self.asked.append(("catalogue",))
        return _raise_or(self.tools)

    def call_unlisted_tool(self, probe_id: str) -> verify.GatewayAnswer:
        self.asked.append(("call_unlisted_tool", probe_id))
        return self.unlisted

    def gateway_denials(self, probe_id: str, since: datetime) -> int:
        self.asked.append(("gateway_denials", probe_id, since))
        return _next(self.denials)

    def direct_call_status(self) -> int:
        self.asked.append(("direct_call_status",))
        return self.direct_status

    def read_server_admission(self) -> verify.Admission:
        self.asked.append(("read_server_admission",))
        return self.admission

    def agent_vault_roles(self) -> int:
        self.asked.append(("agent_vault_roles",))
        return _raise_or(self.vault_roles)


@pytest.fixture
def fake_time() -> FakeTime:
    return FakeTime()


@pytest.fixture
def sources() -> FakeSources:
    return FakeSources()
