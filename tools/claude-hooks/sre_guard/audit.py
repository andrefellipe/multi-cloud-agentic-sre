"""The audit log: one JSON line per block (GC12, SD-9, REQ-006.1).

Each line holds the time, the tool type, the rule, and the MCP server and tool
when the call was an MCP call. Nothing else goes in: no command, argument,
path, file content, identity or token (BR5.3). The keys ``ts`` and ``rule`` are
the ones the retired ``guard-bash.sh`` wrote, so one reader handles the log's
older lines and the new ones; ``toolType``, ``mcpServer`` and ``mcpTool`` follow
the entity.

The line is written with one ``write`` to a file opened in append mode, so
lines from calls running at the same time never interleave. When the log cannot
be written the call stays blocked, and a note goes to standard error.
"""

import json
import os
from pathlib import Path
from typing import TextIO

from sre_guard.model import GuardAuditRecord

DEFAULT_AUDIT_LOG = "docs/evidence/hook-audit.jsonl"
"""Where blocks go before the policy, which names the log, has loaded."""

_OPEN_FLAGS = os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC


def audit_line(record: GuardAuditRecord) -> bytes:
    """Return the record as one compact JSON line, ending in a newline."""
    fields: dict[str, str] = {
        "ts": record.timestamp.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "toolType": record.tool_type.value,
        "rule": record.rule,
    }
    if record.mcp_server is not None:
        fields["mcpServer"] = record.mcp_server
    if record.mcp_tool is not None:
        fields["mcpTool"] = record.mcp_tool
    return (json.dumps(fields, separators=(",", ":")) + "\n").encode("ascii")


def append_record(log_path: Path, record: GuardAuditRecord, errors: TextIO) -> bool:
    """Append ``record`` to ``log_path``; on failure note it on ``errors`` and return False.

    The file is created when it is missing, but its folder is not, and a link in
    the file's place is refused rather than followed.
    """
    line = audit_line(record)
    try:
        handle = os.open(log_path, _OPEN_FLAGS, 0o644)
        try:
            written = os.write(handle, line)
        finally:
            os.close(handle)
        if written != len(line):
            raise OSError(0, "the line was written only in part")
    except OSError as error:
        reason = error.strerror or type(error).__name__
        errors.write(
            f"sre-guard: the audit log could not be written ({reason}); "
            f"the call is blocked all the same (rule {record.rule}).\n"
        )
        return False
    return True
