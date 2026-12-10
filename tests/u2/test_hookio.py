"""Tests for the hook's input checks and deny output (SD-14, BR5.4, REQ-005.1)."""

import io
import json

import pytest
from sre_guard.hookio import (
    MAX_INPUT_BYTES,
    HookInputError,
    deny_output,
    parse_call,
    read_input,
)
from sre_guard.model import ToolType
from sre_guard.reasons import PROTECTED_PATH, allow, block

from tests.u2.support import SESSION, hook_input


def _payload(**changes: object) -> bytes:
    data = json.loads(hook_input("Bash", "/home/example/project", command="ls"))
    for key, value in changes.items():
        if value is None:
            data.pop(key, None)
        else:
            data[key] = value
    return json.dumps(data).encode("utf-8")


def test_req_005_1_reads_up_to_one_mebibyte() -> None:
    """Input above 1 MiB is refused (SD-14, REQ-005.1)."""
    assert read_input(io.BytesIO(b"x" * MAX_INPUT_BYTES)) == b"x" * MAX_INPUT_BYTES
    with pytest.raises(HookInputError, match="1 MiB"):
        read_input(io.BytesIO(b"x" * (MAX_INPUT_BYTES + 1)))


def test_req_005_1_parses_a_valid_call() -> None:
    call = parse_call(_payload(agent_id="agent-0001", agent_type="general-purpose"))
    assert call.session_id == SESSION
    assert call.tool_name == "Bash"
    assert call.cwd == "/home/example/project"
    assert call.tool_input == {"command": "ls"}
    assert call.agent_id == "agent-0001"
    assert parse_call(_payload()).agent_id is None


@pytest.mark.parametrize(
    "raw",
    [
        b"",
        b"not json",
        b"\xff\xfe",
        b"[]",
        b"null",
        b"[" * 100_000,
    ],
)
def test_req_005_1_malformed_input_is_refused(raw: bytes) -> None:
    """Input that is not one JSON object blocks as guard-input (BR5.1, REQ-005.1)."""
    with pytest.raises(HookInputError):
        parse_call(raw)


@pytest.mark.parametrize(
    "changes",
    [
        {"hook_event_name": None},
        {"hook_event_name": "PostToolUse"},
        {"session_id": None},
        {"session_id": "abc123"},
        {"session_id": 7},
        {"session_id": SESSION + "0"},
        {"tool_name": None},
        {"tool_name": "Bash Tool"},
        {"tool_name": "mcp__a/b__c"},
        {"tool_name": "x" * 201},
        {"tool_name": ""},
        {"cwd": None},
        {"cwd": "relative/dir"},
        {"cwd": ""},
        {"cwd": "/a\x00b"},
        {"cwd": "/" + "a" * 5000},
        {"cwd": ["/"]},
        {"tool_input": None},
        {"tool_input": ["ls"]},
        {"tool_input": "ls"},
        {"agent_id": 5},
        {"agent_id": ""},
    ],
)
def test_req_005_1_fields_in_the_wrong_shape_are_refused(changes: dict[str, object]) -> None:
    """Each field the guard uses is checked before use (SD-14, REQ-005.1)."""
    with pytest.raises(HookInputError):
        parse_call(_payload(**changes))


def test_req_005_1_deny_output_is_claude_codes_json_deny() -> None:
    """A block prints the documented deny, with the rule's fixed reason (BR5.4, REQ-005.1)."""
    decision = block(PROTECTED_PATH, ToolType.FILE_EDIT, pattern=".mcp.json")
    raw = deny_output(decision)
    assert raw.endswith(b"\n")
    assert raw.count(b"\n") == 1
    assert json.loads(raw) == {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": decision.reason,
        }
    }


def test_req_005_1_an_allow_has_no_output() -> None:
    """The guard never writes an explicit allow (SD-2, REQ-005.1)."""
    with pytest.raises(ValueError, match="only a block"):
        deny_output(allow(ToolType.SHELL))
