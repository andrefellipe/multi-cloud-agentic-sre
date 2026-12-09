"""Tests of the contract models in agents/contracts/ (plan Step 20).

The alert notifications are built by tests/u1/fakes/notifications.py from the
synthetic fixtures in fixtures/azure/ (assumption A-01). How a notification is
read, and refused, is in test_common_alert.py.
"""

import hashlib
import json
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from agents.contracts.alert import AlertStatus, idempotency_key
from agents.contracts.dead_letter import DeadLetterItem
from agents.contracts.incident import (
    TERMINAL_STATUSES,
    Incident,
    IncidentStatus,
    highest_severity,
    is_transition_allowed,
    severity_rank,
)
from agents.contracts.schema_export import CONTRACT_MODELS, export_schemas, main
from agents.contracts.session import SessionStartRequest
from agents.contracts.settings import SkeletonSettings
from tests.u1.fakes import notifications

RECEIVED_AT = datetime(2026, 11, 12, 23, 32, 30, tzinfo=UTC)
FIRED_AT = datetime(2026, 11, 12, 23, 32, 4, 587000, tzinfo=UTC)


def incident_document(**changes: Any) -> dict[str, Any]:
    """A valid incident, as stored, with ``changes`` applied."""
    document: dict[str, Any] = {
        "incident_id": "01JCX8Z3T6Q4M2N7P5R9S1V3W5",
        "service": "payment",
        "status": "open",
        "severity": "critical",
        "alerts": [
            {
                "idempotency_key": "0" * 64,
                "fingerprint": "a3f9c2e17b4d6085",
                "alertname": "PaymentErrorRatioHigh",
                "severity": "critical",
                "starts_at": "2026-11-12T23:32:04.587Z",
                "recorded_at": "2026-11-12T23:32:30.000Z",
            }
        ],
        "alert_count": 1,
        "timestamps": {
            "alert_fired": "2026-11-12T23:32:04.587Z",
            "record_created": "2026-11-12T23:32:30.000Z",
        },
        "created_at": "2026-11-12T23:32:30.000Z",
    }
    document.update(changes)
    return document


def test_req_030_records_refuse_values_outside_their_enums() -> None:
    """REQ-030, REQ-140: an incident or a dead-letter item outside its enums or bounds is refused.

    The alert notification's own refusals (BR1.2, BR1.3) are in test_common_alert.py.
    """
    with pytest.raises(ValidationError):
        Incident.model_validate(incident_document(status="closed"))
    with pytest.raises(ValidationError):
        Incident.model_validate(incident_document(alert_count=0))
    with pytest.raises(ValidationError):
        DeadLetterItem.model_validate(
            {
                "dead_letter_id": "01JCX8Z3T6Q4M2N7P5R9S1V3W6",
                "kind": "alert",
                "reason": "lost",
                "original": "{}",
                "first_failed_at": "2026-11-12T23:32:30.000Z",
                "attempts": 1,
            }
        )


def test_req_030_unknown_fields_are_ignored() -> None:
    """REQ-030: every contract ignores fields it does not know (contract design Q2).

    An incident and a session start drop a field from a later unit. The alert
    notification's own unknown fields are in test_common_alert.py.
    """
    incident = Incident.model_validate(incident_document(triage_reason="from a later unit"))
    assert "triage_reason" not in incident.model_dump()
    request = SessionStartRequest.model_validate(
        {
            "schema_version": 1,
            "incident_id": incident.incident_id,
            "kind": "incident",
            "requested_at": "2026-11-12T23:32:31.000Z",
            "trace_context": "00-0af7651916cd43dd8448eb211c80319c-b7ad6b7169203331-01",
        }
    )
    assert "trace_context" not in request.model_dump()


def test_req_121_records_carry_schema_version_1_and_utc_millisecond_instants() -> None:
    """REQ-121.1, contract design Q2: schema_version is 1, and instants are UTC to the millisecond.

    A session start without schema_version, or with another version, is refused.
    An instant in another offset is stored in UTC, cut to milliseconds, and
    written as ``YYYY-MM-DDTHH:MM:SS.mmmZ``. An instant without an offset is refused.
    """
    request = SessionStartRequest.model_validate(
        {
            "schema_version": 1,
            "incident_id": "01JCX8Z3T6Q4M2N7P5R9S1V3W5",
            "kind": "incident",
            "requested_at": "2026-11-12T20:32:04.5879-03:00",
        }
    )

    assert request.requested_at == datetime(2026, 11, 12, 23, 32, 4, 587000, tzinfo=UTC)
    assert json.loads(request.model_dump_json())["requested_at"] == "2026-11-12T23:32:04.587Z"
    assert request.attempt == 1
    for version in (None, 2):
        document = {**request.model_dump(mode="json"), "schema_version": version}
        if version is None:
            del document["schema_version"]
        with pytest.raises(ValidationError):
            SessionStartRequest.model_validate(document)
    assert Incident.model_validate(incident_document()).schema_version == 1
    with pytest.raises(ValidationError):
        Incident.model_validate(incident_document(schema_version=2))
    with pytest.raises(ValidationError):
        Incident.model_validate(incident_document(created_at="2026-11-12T23:32:30"))
    with pytest.raises(ValidationError):
        SessionStartRequest.model_validate({**request.model_dump(mode="json"), "kind": "verifier"})


def test_req_032_alert_record_cuts_long_labels_and_derives_its_key() -> None:
    """REQ-030, REQ-032, REQ-121: one alert as the intake keeps it (BR1.4, BR1.7, BR2.1).

    Labels longer than 256 characters are cut and named; the status comes from
    the monitor condition; an implausible start time is flagged; and the key
    depends on the fingerprint, the start instant and the status only.
    """
    body = notifications.notification(
        alertname="A" * 257, service="s" * 300, fired_at=FIRED_AT, extra_labels={"team": "pay"}
    )

    record = notifications.record(body, RECEIVED_AT)

    assert record.service == "s" * 256
    assert record.alertname == "A" * 256
    assert record.truncated_labels == ("alertname", "service")
    assert record.status is AlertStatus.FIRING
    assert record.starts_at == FIRED_AT
    assert record.starts_at_suspect is False
    resolved = notifications.record(
        notifications.notification(fired_at=FIRED_AT, resolved=True), RECEIVED_AT
    )
    assert resolved.status is AlertStatus.RESOLVED
    assert resolved.idempotency_key != record.idempotency_key

    material = json.dumps(
        [record.fingerprint, "2026-11-12T23:32:04.587Z", "firing"], separators=(",", ":")
    )
    assert record.idempotency_key == hashlib.sha256(material.encode()).hexdigest()
    assert record.key_prefix == record.idempotency_key[:12]
    same_instant = datetime(2026, 11, 12, 20, 32, 4, 587900, tzinfo=timezone(timedelta(hours=-3)))
    assert (
        idempotency_key(record.fingerprint, same_instant, AlertStatus.FIRING)
        == record.idempotency_key
    )
    assert (
        idempotency_key(record.fingerprint + "0", same_instant, AlertStatus.FIRING)
        != record.idempotency_key
    )

    def suspect(fired_at: str) -> bool:
        changed = notifications.notification(fired_at=datetime.fromisoformat(fired_at))
        return notifications.record(changed, RECEIVED_AT).starts_at_suspect

    assert suspect("2026-11-12T23:36:30+00:00") is False
    assert suspect("2026-11-12T23:37:31+00:00") is True
    assert suspect("1999-12-31T23:59:59+00:00") is True


def test_req_035_severities_rank_critical_warning_info_then_any_other() -> None:
    """REQ-035: an incident's severity is the highest of its alerts' (BR3.4).

    The default order is critical, warning, info. A value not in it, compared
    exactly as written, ranks below info; on a tie the current severity stays.
    """
    order = SkeletonSettings().severity_order

    assert [
        severity_rank(s, order) for s in ("critical", "warning", "info", "page", "Critical")
    ] == [
        0,
        1,
        2,
        3,
        3,
    ]
    assert highest_severity("info", "warning", order) == "warning"
    assert highest_severity("critical", "warning", order) == "critical"
    assert highest_severity("page", "info", order) == "info"
    assert highest_severity("page", "ticket", order) == "page"
    assert SkeletonSettings().session_severities == ("critical", "warning")


def test_req_031_state_machine_holds_exactly_the_table_and_terminal_is_final() -> None:
    """REQ-031: the incident state machine of functional-spec.md, and nothing else (BR3.6, BR3.7).

    Every row of the table is allowed, every other change is refused, and the
    four terminal statuses have no way out.
    """
    s = IncidentStatus
    non_terminal = (s.OPEN, s.TRIAGED, s.INVESTIGATING, s.PR_OPEN, s.AWAITING_MERGE, s.VERIFYING)
    expected = {
        (None, s.OPEN),
        (s.OPEN, s.INVESTIGATING),
        (s.INVESTIGATING, s.ESCALATED),
        (s.OPEN, s.TRIAGED),
        (s.OPEN, s.CLOSED_NO_ACTION),
        (s.TRIAGED, s.INVESTIGATING),
        (s.INVESTIGATING, s.PR_OPEN),
        (s.PR_OPEN, s.AWAITING_MERGE),
        (s.PR_OPEN, s.ESCALATED),
        (s.AWAITING_MERGE, s.VERIFYING),
        (s.AWAITING_MERGE, s.NOT_REMEDIATED),
        (s.VERIFYING, s.RECOVERED),
        (s.VERIFYING, s.ESCALATED),
    } | {(status, s.ESCALATED) for status in non_terminal}

    allowed = {
        (before, after)
        for before in (None, *IncidentStatus)
        for after in IncidentStatus
        if is_transition_allowed(before, after)
    }

    assert allowed == expected
    terminal = {s.ESCALATED, s.RECOVERED, s.NOT_REMEDIATED, s.CLOSED_NO_ACTION}
    assert terminal == TERMINAL_STATUSES
    assert not [(before, after) for before, after in allowed if before in TERMINAL_STATUSES]
    assert Incident.model_validate(incident_document(status="escalated")).is_terminal
    assert not Incident.model_validate(incident_document(status="investigating")).is_terminal


def test_contracts_export_as_json_schema_with_their_required_fields(tmp_path: Path) -> None:
    """Contract design Q1: the JSON Schema is exported from the models, never written by hand.

    Each contract becomes one file, with the required fields its contract names,
    and the --check mode finds a file that no longer matches its model.
    """
    written = export_schemas(tmp_path)

    assert sorted(path.name for path in written) == sorted(
        f"{name}.schema.json" for name in CONTRACT_MODELS
    )
    c1 = json.loads((tmp_path / "c1-alert-notification.schema.json").read_text(encoding="utf-8"))
    assert c1["required"] == ["schemaId", "data"]
    assert c1["properties"]["schemaId"]["const"] == "azureMonitorCommonAlertSchema"
    assert c1["$defs"]["CommonAlertData"]["required"] == ["essentials", "alertContext"]
    c4 = json.loads((tmp_path / "c4-session-start-request.schema.json").read_text(encoding="utf-8"))
    assert c4["required"] == ["schema_version", "incident_id", "kind", "requested_at"]
    c3 = json.loads((tmp_path / "c3-incident.schema.json").read_text(encoding="utf-8"))
    assert c3["properties"]["alerts"]["maxItems"] == 100
    assert main([str(tmp_path), "--check"]) == 0
    (tmp_path / "c3-incident.schema.json").write_text("{}\n", encoding="utf-8")
    assert main([str(tmp_path), "--check"]) == 1
