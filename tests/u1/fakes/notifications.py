"""Azure Monitor notifications for the tests, built from the synthetic fixtures.

No notification from the lab has been recorded yet (assumption A-01), so the
fixtures under ``tests/u1/fixtures/azure`` are written from the documented
common alert schema, with placeholder IDs only.
"""

from __future__ import annotations

import copy
import json
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from agents.contracts.alert import AlertRecord, CommonAlert, CommonAlertNotification
from agents.contracts.common import format_instant

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "azure"
RULE_GROUP = (
    "/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/rg-example"
    "/providers/Microsoft.AlertsManagement/prometheusRuleGroups/demo-fault"
)


def load(name: str) -> dict[str, Any]:
    """One fixture file, parsed."""
    loaded: dict[str, Any] = json.loads((FIXTURES / name).read_text(encoding="utf-8"))
    return loaded


def notification(
    *,
    service: str = "payment",
    severity: str = "critical",
    alertname: str = "PaymentErrorRatioHigh",
    fired_at: datetime | None = None,
    resolved: bool = False,
    extra_labels: dict[str, str] | None = None,
) -> dict[str, Any]:
    """A common-schema notification for one alert, from the fired or resolved fixture."""
    body = copy.deepcopy(load("alert-resolved.json" if resolved else "alert-fired.json"))
    essentials = body["data"]["essentials"]
    context = body["data"]["alertContext"]
    essentials["alertRule"] = alertname
    context["ruleGroup"] = RULE_GROUP
    context["labels"].update({"alertname": alertname, "severity": severity, "service": service})
    context["labels"].update(extra_labels or {})
    if fired_at is not None:
        essentials["firedDateTime"] = format_instant(fired_at)
    return body


def record(body: dict[str, Any], received_at: datetime) -> AlertRecord:
    """The alert record the intake consumer builds from a notification."""
    alert = CommonAlert.from_notification(CommonAlertNotification.model_validate(body))
    return AlertRecord.from_common_alert(alert, received_at)


def burst() -> list[dict[str, Any]]:
    """The 200 notifications of the burst fixture, in arrival order, late joiner last."""
    plan = load("burst.json")
    start = datetime.fromisoformat(plan["started_at"])
    sent: list[dict[str, Any]] = []
    for group in plan["services"]:
        for index in range(group["alerts"]):
            sent.append(
                notification(
                    service=group["service"],
                    severity=group["severity"],
                    alertname=f"Synthetic{index:02d}",
                    fired_at=start + timedelta(milliseconds=len(sent)),
                )
            )
    late = plan["late_joiner"]
    sent.append(
        notification(
            service=late["service"],
            severity=late["severity"],
            alertname="SyntheticLate",
            fired_at=start + timedelta(minutes=late["minutes_after_start"]),
        )
    )
    return sent
