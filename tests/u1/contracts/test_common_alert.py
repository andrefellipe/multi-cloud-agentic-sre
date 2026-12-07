"""Tests of the Azure Monitor normalization in agents/contracts/ (plan Steps 20 and 21).

The notifications are the synthetic fixtures in fixtures/azure/, written from the
documented common alert schema (assumption A-01: no notification from the lab has
been recorded yet).
"""

import copy
import hashlib
import json
from datetime import UTC, datetime
from typing import Any

import pytest
from pydantic import ValidationError

from agents.contracts.alert import (
    AlertRecord,
    AlertStatus,
    CommonAlert,
    CommonAlertNotification,
    derive_fingerprint,
    idempotency_key,
)
from agents.contracts.common import format_instant
from agents.contracts.incident import EscalationReason, SessionEndReason
from agents.contracts.session import SessionKind, SessionStartRequest
from tests.u1.fakes import notifications

RECEIVED_AT = datetime(2026, 12, 7, 10, 0, 30, tzinfo=UTC)


def read(body: dict[str, Any]) -> AlertRecord:
    notification = CommonAlertNotification.model_validate(body)
    return AlertRecord.from_common_alert(CommonAlert.from_notification(notification), RECEIVED_AT)


def test_req_030_fired_notification_normalizes_to_the_kept_fields() -> None:
    """REQ-030, REQ-121.1: a fired notification becomes one alert record (BR1.4, A-01).

    The five labels, the start time at millisecond precision and the status are
    kept; the annotation, the expression and the extra label are not.
    """
    record = read(notifications.load("alert-fired.json"))

    assert record.status is AlertStatus.FIRING
    assert (record.alertname, record.severity, record.service, record.cluster, record.cloud) == (
        "PaymentErrorRatioHigh",
        "critical",
        "payment",
        "aks-sre-lab",
        "azure",
    )
    assert format_instant(record.starts_at) == "2026-12-07T10:00:00.123Z"
    assert not record.starts_at_suspect
    assert record.truncated_labels == ()
    stored = record.model_dump_json()
    assert "annotation" not in stored.lower()
    assert "otel-demo" not in stored
    assert "synthetic_expression" not in stored


def test_req_032_fingerprint_is_the_hash_of_the_rule_and_the_sorted_labels() -> None:
    """REQ-032: the derived fingerprint is sha256 of the rule's ID and the sorted labels (BR2.1)."""
    body = notifications.load("alert-fired.json")
    context = body["data"]["alertContext"]
    material = json.dumps(
        [context["ruleGroup"].lower(), sorted(context["labels"].items())],
        ensure_ascii=False,
        separators=(",", ":"),
    )

    record = read(body)

    assert record.fingerprint == hashlib.sha256(material.encode()).hexdigest()
    shuffled = dict(reversed(list(context["labels"].items())))
    assert derive_fingerprint(context["ruleGroup"], shuffled) == record.fingerprint
    other_rule = context["ruleGroup"].replace("demo-fault", "another-group")
    assert derive_fingerprint(other_rule, context["labels"]) != record.fingerprint
    relabelled = {**context["labels"], "service": "checkout"}
    assert derive_fingerprint(context["ruleGroup"], relabelled) != record.fingerprint


def test_req_032_fired_and_resolved_share_the_fingerprint_but_not_the_key() -> None:
    """REQ-032, REQ-031: one alert's two notifications share a fingerprint (BR2.1, BR3.5).

    The resolved fixture writes the rule group in another case, as Azure may; the
    resolved notification repeats the start time, so the firing key can be
    computed from it.
    """
    fired = read(notifications.load("alert-fired.json"))
    resolved = read(notifications.load("alert-resolved.json"))

    assert resolved.status is AlertStatus.RESOLVED
    assert resolved.fingerprint == fired.fingerprint
    assert resolved.starts_at == fired.starts_at
    assert resolved.idempotency_key != fired.idempotency_key
    firing_key = idempotency_key(resolved.fingerprint, resolved.starts_at, AlertStatus.FIRING)
    assert firing_key == fired.idempotency_key


def test_req_140_alert_without_a_needed_label_is_refused() -> None:
    """REQ-140.1, REQ-033: an alert lacking a label of BR8.7 is invalid, not guessed (BR1.3).

    The malformed fixture has an empty ``service`` and no ``cloud``; the
    notification itself is readable, so only the alert is refused.
    """
    notification = CommonAlertNotification.model_validate(
        notifications.load("alert-malformed.json")
    )

    with pytest.raises(ValidationError) as refusal:
        CommonAlert.from_notification(notification)

    missing = {error["loc"][-1] for error in refusal.value.errors()}
    assert missing == {"service", "cloud"}


@pytest.mark.parametrize(
    "damage",
    [
        lambda body: body.update(schemaId="Microsoft.Insights/activityLogs"),
        lambda body: body["data"].pop("alertContext"),
        lambda body: body.pop("data"),
        lambda body: body["data"].update(essentials="not an object"),
    ],
    ids=["other-schema", "no-context", "no-data", "essentials-not-an-object"],
)
def test_req_140_notification_outside_the_common_schema_is_refused(damage: Any) -> None:
    """REQ-140.1, REQ-033: a notification the intake cannot read fails as a whole (BR1.2)."""
    body = copy.deepcopy(notifications.load("alert-fired.json"))
    damage(body)

    with pytest.raises(ValidationError):
        CommonAlertNotification.model_validate(body)


@pytest.mark.parametrize(
    "damage",
    [
        lambda data: data["essentials"].pop("firedDateTime"),
        lambda data: data["essentials"].update(firedDateTime="2026-12-07T10:00:00"),
        lambda data: data["essentials"].update(monitorCondition="Acknowledged"),
        lambda data: data["alertContext"].pop("ruleGroup"),
        lambda data: data["alertContext"].update(labels=["not", "a", "map"]),
    ],
    ids=["no-start", "start-without-offset", "unknown-condition", "no-rule", "labels-not-a-map"],
)
def test_req_140_alert_without_start_condition_or_rule_is_refused(damage: Any) -> None:
    """REQ-140.1: no start time, condition or rule ID means no key, so the alert is invalid (BR1.3).

    A start time without an offset is refused, never read as local time (REQ-121.1).
    """
    body = copy.deepcopy(notifications.load("alert-fired.json"))
    damage(body["data"])
    notification = CommonAlertNotification.model_validate(body)

    with pytest.raises(ValidationError):
        CommonAlert.from_notification(notification)


def test_req_030_alert_rule_id_identifies_the_rule_when_there_is_no_rule_group() -> None:
    """REQ-030: without a rule group, ``alertRuleId`` is the rule's ID (BR2.1, BR1.4).

    Both spellings Azure uses are read, and a label longer than 256 characters
    is cut and named.
    """
    rule = "/subscriptions/00000000-0000-0000-0000-000000000000/providers/example/rules/R1"
    bodies = []
    for spelling in ("alertRuleId", "alertRuleID"):
        body = notifications.notification(extra_labels={"cluster": "c" * 300})
        del body["data"]["alertContext"]["ruleGroup"]
        body["data"]["essentials"][spelling] = rule
        bodies.append(body)

    first, second = (read(body) for body in bodies)

    labels = bodies[0]["data"]["alertContext"]["labels"]
    assert first.fingerprint == second.fingerprint == derive_fingerprint(rule, labels)
    assert first.cluster == "c" * 256
    assert first.truncated_labels == ("cluster",)


def test_req_034_session_start_request_carries_the_service_partition_key() -> None:
    """REQ-034: C4 carries the incident's ``service``, and both enums know ``model_unavailable``.

    PD-1: the starter and the session read the incident by its partition key. A
    request written before the field existed still validates.
    """
    request = SessionStartRequest(
        schema_version=1,
        incident_id="01JCX8Z3T6Q4M2N7P5R9S1V3W5",
        service="payment",
        kind=SessionKind.INCIDENT,
        requested_at=RECEIVED_AT,
    )

    sent = json.loads(request.model_dump_json())

    assert sent["service"] == "payment"
    assert SessionStartRequest.model_validate(sent) == request
    del sent["service"]
    assert SessionStartRequest.model_validate(sent).service is None
    with pytest.raises(ValidationError):
        SessionStartRequest.model_validate({**sent, "service": ""})
    assert EscalationReason("model_unavailable") is EscalationReason.MODEL_UNAVAILABLE
    assert SessionEndReason("model_unavailable") is SessionEndReason.MODEL_UNAVAILABLE
