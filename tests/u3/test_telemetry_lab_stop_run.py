"""The stop job's event, ``Telemetry.lab_stop_run`` (LOD-3; plan Step 19).

The event is a trace through the ``sre`` logger: the fixed message
``lab-stop-run``, ``component`` and LOD-3's ten attributes under LOD-3's names,
only those that are set. The alert rule AR-4 reads ``labState`` and
``hoursStopped`` from it, so a code outside its set, or any other keyword, is
refused before anything is written.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from typing import Any

import pytest
from opentelemetry.instrumentation.logging.handler import LoggingHandler
from opentelemetry.sdk._logs import LoggerProvider
from opentelemetry.sdk._logs.export import InMemoryLogRecordExporter, SimpleLogRecordProcessor

from agents.telemetry import LAB_STOP_RUN_MESSAGE, LOGGER_NAME, Telemetry

LOD_3_ATTRIBUTES = {
    "decision",
    "trigger",
    "durationSeconds",
    "errorCode",
    "stoppedCount",
    "stillBillingCount",
    "nightlyDue",
    "staleInProgressMark",
    "labState",
    "hoursStopped",
}
"""LOD-3's attributes; with ``component``, the only ones an event carries."""


@pytest.fixture
def exported_logs() -> Iterator[InMemoryLogRecordExporter]:
    """A real logger provider on the ``sre`` logger, exporting in memory, removed afterwards."""
    exporter = InMemoryLogRecordExporter()  # type: ignore[no-untyped-call]  # SDK leaves it bare
    provider = LoggerProvider()
    provider.add_log_record_processor(SimpleLogRecordProcessor(exporter))
    handler = LoggingHandler(logger_provider=provider)
    logging.getLogger(LOGGER_NAME).addHandler(handler)
    yield exporter
    logging.getLogger(LOGGER_NAME).removeHandler(handler)


def stopped_run(**changes: Any) -> dict[str, Any]:
    """The arguments of a nightly run that stopped the lab, with ``changes`` applied."""
    arguments: dict[str, Any] = {
        "decision": "stopped",
        "trigger": "nightly",
        "duration_seconds": 312.25,
        "stopped_count": 2,
        "still_billing_count": 5,
        "nightly_due": False,
        "stale_in_progress_mark": False,
        "lab_state": "stopped",
        "hours_stopped": 0.0,
    }
    arguments.update(changes)
    return arguments


def test_req_131_event_is_the_fixed_message_with_lod_3_attributes(
    exported_logs: InMemoryLogRecordExporter,
) -> None:
    """REQ-131.14, REQ-130.5: one ``lab-stop-run`` trace, with LOD-3's names and values.

    AR-4 matches the message and reads ``labState`` and ``hoursStopped``.
    """
    Telemetry("labstop").lab_stop_run(**stopped_run())

    (exported,) = exported_logs.get_finished_logs()
    record = exported.log_record
    assert (record.body, record.severity_text) == (LAB_STOP_RUN_MESSAGE, "INFO")
    assert LAB_STOP_RUN_MESSAGE == "lab-stop-run"
    assert dict(record.attributes or {}) == {
        "component": "labstop",
        "decision": "stopped",
        "trigger": "nightly",
        "durationSeconds": 312.25,
        "stoppedCount": 2,
        "stillBillingCount": 5,
        "nightlyDue": False,
        "staleInProgressMark": False,
        "labState": "stopped",
        "hoursStopped": 0.0,
    }
    assert set(record.attributes or {}) - {"component"} <= LOD_3_ATTRIBUTES


def test_req_131_failed_run_is_written_at_error_with_only_the_set_attributes(
    exported_logs: InMemoryLogRecordExporter,
) -> None:
    """REQ-131.14, LRD-8: a failed run's event carries its code, at ERROR; what was not
    known is left out, such as the trigger of a run that could not read the records."""
    Telemetry("labstop").lab_stop_run(
        decision="failed",
        lab_state="unknown",
        duration_seconds=1,
        stopped_count=0,
        still_billing_count=0,
        stale_in_progress_mark=False,
        error_code="records-unreadable",
    )
    Telemetry("labstop").lab_stop_run(
        **stopped_run(error_code="record-write-failed", hours_stopped=None)
    )

    first, second = (exported.log_record for exported in exported_logs.get_finished_logs())
    assert first.severity_text == "ERROR"
    assert dict(first.attributes or {}) == {
        "component": "labstop",
        "decision": "failed",
        "durationSeconds": 1.0,
        "errorCode": "records-unreadable",
        "stoppedCount": 0,
        "stillBillingCount": 0,
        "staleInProgressMark": False,
        "labState": "unknown",
    }
    assert second.severity_text == "INFO"
    assert dict(second.attributes or {})["errorCode"] == "record-write-failed"
    assert "hoursStopped" not in dict(second.attributes or {})


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"decision": "stop"}, "decision 'stop' is not one of"),
        ({"lab_state": "halted"}, "lab_state 'halted' is not one of"),
        ({"trigger": "weekly"}, "trigger 'weekly' is not one of"),
        ({"error_code": "AuthorizationFailed"}, "error_code 'AuthorizationFailed' is not one"),
        ({"stopped_count": -1}, "stopped_count must be a count"),
        ({"still_billing_count": 2.0}, "still_billing_count must be a count"),
        ({"stopped_count": True}, "stopped_count must be a count"),
        ({"duration_seconds": -1.0}, "duration_seconds must be a number of at least 0"),
        ({"hours_stopped": "48"}, "hours_stopped must be a number of at least 0"),
        ({"duration_seconds": False}, "duration_seconds must be a number of at least 0"),
        ({"nightly_due": "true"}, "nightly_due must be true or false"),
        ({"stale_in_progress_mark": 1}, "stale_in_progress_mark must be true or false"),
    ],
)
def test_req_103_event_refuses_a_code_outside_its_set(
    exported_logs: InMemoryLogRecordExporter, changes: dict[str, Any], message: str
) -> None:
    """REQ-103.5, REQ-131.14: each code is checked against its set, each count and time
    against its type, and nothing is written when one is wrong."""
    with pytest.raises(ValueError, match=message):
        Telemetry("labstop").lab_stop_run(**stopped_run(**changes))
    assert exported_logs.get_finished_logs() == ()


@pytest.mark.parametrize(
    "extra",
    [
        {"resource_id": "/subscriptions/00000000-0000-0000-0000-000000000000"},
        {"message": "AuthorizationFailed: the client does not have authorization"},
        {"incident_id": "01JCXSYNTHETIC0000000000AB"},
        {"record_id": "2026-12-28T03:00:04.123Z"},
    ],
)
def test_req_103_event_takes_no_other_keyword(
    exported_logs: InMemoryLogRecordExporter, extra: dict[str, str]
) -> None:
    """REQ-103.5, LSD-7: LOD-3's ten attributes only, so no ID, address or SDK message,
    nor the record's name, can reach the event."""
    method: Any = Telemetry("labstop").lab_stop_run
    with pytest.raises(TypeError, match="unexpected keyword argument"):
        method(**stopped_run(**extra))
    assert exported_logs.get_finished_logs() == ()
