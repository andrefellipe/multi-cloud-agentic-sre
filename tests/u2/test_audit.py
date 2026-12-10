"""Tests for the audit log: the line's shape, appending, and a write that fails.

Each block appends exactly one line with the time, the tool type, the rule and,
for MCP calls, the server and tool; nothing else (BR5.3, REQ-006.1).
"""

import io
import json
import os
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sre_guard import audit
from sre_guard.audit import DEFAULT_AUDIT_LOG, append_record, audit_line
from sre_guard.model import GuardAuditRecord, ToolType

NOW = datetime(2026, 1, 2, 3, 4, 5, 678_000, tzinfo=UTC)


def test_shell_line_holds_time_tool_type_and_rule_only() -> None:
    """A shell block's line has the time, the tool type and the rule only (REQ-006.1)."""
    line = audit_line(GuardAuditRecord(NOW, ToolType.SHELL, "protected-path-shell"))
    assert line == (
        b'{"ts":"2026-01-02T03:04:05Z","toolType":"shell","rule":"protected-path-shell"}\n'
    )


def test_mcp_line_adds_server_and_tool() -> None:
    """An MCP block's line adds the server and the tool (REQ-006.1)."""
    record = GuardAuditRecord(NOW, ToolType.MCP, "mcp-not-allowlisted", "aws-mcp", "call_aws")
    assert json.loads(audit_line(record)) == {
        "ts": "2026-01-02T03:04:05Z",
        "toolType": "mcp",
        "rule": "mcp-not-allowlisted",
        "mcpServer": "aws-mcp",
        "mcpTool": "call_aws",
    }


@pytest.mark.parametrize("tool_type", list(ToolType))
def test_every_tool_type_gives_one_ascii_line(tool_type: ToolType) -> None:
    """Each line is one line of ASCII JSON, whatever the tool type (REQ-006.1)."""
    server = "context7" if tool_type is ToolType.MCP else None
    line = audit_line(GuardAuditRecord(NOW, tool_type, "guard-failure", server, server))
    assert line.endswith(b"\n")
    assert line.count(b"\n") == 1
    fields = json.loads(line)
    assert set(fields) <= {"ts", "toolType", "rule", "mcpServer", "mcpTool"}
    assert fields["toolType"] == tool_type.value


def test_lines_are_appended_after_existing_ones(project: Path) -> None:
    """Blocks append to the log the old guard already writes, keeping its lines (REQ-006.1)."""
    log = project / DEFAULT_AUDIT_LOG
    log.write_text('{"ts":"2026-01-01T00:00:00Z","event":"blocked","rule":"az"}\n', "utf-8")
    errors = io.StringIO()
    assert append_record(log, GuardAuditRecord(NOW, ToolType.FILE_EDIT, "protected-path"), errors)
    assert append_record(log, GuardAuditRecord(NOW, ToolType.SHELL, "credential-store"), errors)
    lines = log.read_text("utf-8").splitlines()
    assert len(lines) == 3
    assert json.loads(lines[1])["rule"] == "protected-path"
    assert json.loads(lines[2])["toolType"] == "shell"
    assert errors.getvalue() == ""


def test_req_006_missing_log_file_is_created(tmp_path: Path) -> None:
    log = tmp_path / "hook-audit.jsonl"
    assert append_record(log, GuardAuditRecord(NOW, ToolType.SHELL, "guard-input"), io.StringIO())
    assert log.read_bytes().startswith(b'{"ts":')


def test_missing_folder_fails_without_raising(tmp_path: Path) -> None:
    """A failed write leaves a note on standard error and raises nothing (REQ-006.1, BR5.1)."""
    errors = io.StringIO()
    log = tmp_path / "missing" / "hook-audit.jsonl"
    assert not append_record(log, GuardAuditRecord(NOW, ToolType.SHELL, "guard-input"), errors)
    assert "audit log could not be written" in errors.getvalue()
    assert "rule guard-input" in errors.getvalue()
    assert not log.parent.exists()


def test_req_006_link_in_place_of_the_log_is_not_followed(tmp_path: Path) -> None:
    """A symbolic link in the log's place is refused, so the line cannot land elsewhere."""
    elsewhere = tmp_path / "elsewhere.txt"
    elsewhere.write_text("", "utf-8")
    log = tmp_path / "hook-audit.jsonl"
    log.symlink_to(elsewhere)
    errors = io.StringIO()
    assert not append_record(log, GuardAuditRecord(NOW, ToolType.SHELL, "guard-input"), errors)
    assert elsewhere.read_text("utf-8") == ""
    assert "could not be written" in errors.getvalue()


@pytest.mark.skipif(os.geteuid() == 0, reason="root writes to read-only files")
def test_req_006_read_only_log_fails_without_raising(tmp_path: Path) -> None:
    log = tmp_path / "hook-audit.jsonl"
    log.write_text("", "utf-8")
    log.chmod(0o444)
    errors = io.StringIO()
    assert not append_record(log, GuardAuditRecord(NOW, ToolType.SHELL, "guard-input"), errors)
    assert "could not be written" in errors.getvalue()


def test_short_write_counts_as_a_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A line written only in part is reported, not taken as written (REQ-006.1)."""

    def short_write(handle: int, data: bytes) -> int:
        return min(5, len(data))

    monkeypatch.setattr(audit.os, "write", short_write)
    errors = io.StringIO()
    log = tmp_path / "hook-audit.jsonl"
    assert not append_record(log, GuardAuditRecord(NOW, ToolType.SHELL, "guard-input"), errors)
    assert "written only in part" in errors.getvalue()
