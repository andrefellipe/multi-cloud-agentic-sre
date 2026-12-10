"""The hook's input and its deny output (GC2, SD-14, BR5.4).

Claude Code gives the guard one JSON object on standard input per tool call.
The guard reads at most 1 MiB of it, parses it, and checks the fields it uses
before anything else looks at them:

- ``hook_event_name`` is ``PreToolUse``;
- ``session_id`` is in the UUID format;
- ``tool_name`` uses letters, digits, ``_``, ``-`` and ``.`` only;
- ``cwd`` is an absolute path;
- ``tool_input`` is an object;
- ``agent_id``, when present, is short text.

Other fields, such as ``transcript_path``, are ignored. Any failure is a
:class:`HookInputError`, which the guard turns into a ``guard-input`` block.

A block is written as Claude Code's JSON deny, with the rule's fixed reason;
an allow writes nothing, so Claude Code's own permission rules still apply.
"""

import json
import os
from typing import BinaryIO

from sre_guard.model import SESSION_ID, TOOL_NAME, GuardDecision
from sre_guard.tools import HookCall

MAX_INPUT_BYTES = 1024 * 1024
"""The largest hook input the guard reads (SD-14)."""

MAX_TEXT_FIELD = 4096
"""The longest ``cwd`` or ``agent_id`` the guard accepts."""

HOOK_EVENT = "PreToolUse"


class HookInputError(Exception):
    """The hook input is too large, not JSON, or lacks a field in the right shape."""


def read_input(stream: BinaryIO) -> bytes:
    """Read the whole hook input, refusing more than :data:`MAX_INPUT_BYTES`."""
    data = stream.read(MAX_INPUT_BYTES + 1)
    if len(data) > MAX_INPUT_BYTES:
        raise HookInputError("the hook input is larger than 1 MiB")
    return data


def _text(value: object, what: str) -> str:
    if not isinstance(value, str) or not value or len(value) > MAX_TEXT_FIELD:
        raise HookInputError(f"{what} is not text of the right length")
    if "\x00" in value:
        raise HookInputError(f"{what} holds a NUL character")
    return value


def parse_call(raw: bytes) -> HookCall:
    """Parse and check the hook input; return the call it describes."""
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError) as error:
        raise HookInputError("the hook input is not JSON") from error
    if not isinstance(data, dict):
        raise HookInputError("the hook input is not a JSON object")
    if data.get("hook_event_name") != HOOK_EVENT:
        raise HookInputError("the hook event is not PreToolUse")
    session_id = data.get("session_id")
    if not isinstance(session_id, str) or SESSION_ID.fullmatch(session_id) is None:
        raise HookInputError("the session ID is not in the UUID format")
    tool_name = data.get("tool_name")
    if not isinstance(tool_name, str) or TOOL_NAME.fullmatch(tool_name) is None:
        raise HookInputError("the tool name has characters outside the allowed set")
    cwd = _text(data.get("cwd"), "cwd")
    if not os.path.isabs(cwd):
        raise HookInputError("cwd is not an absolute path")
    tool_input = data.get("tool_input")
    if not isinstance(tool_input, dict):
        raise HookInputError("tool_input is not an object")
    agent_id = data.get("agent_id")
    if agent_id is not None:
        agent_id = _text(agent_id, "agent_id")
    return HookCall(session_id, tool_name, cwd, tool_input, agent_id)


def deny_output(decision: GuardDecision) -> bytes:
    """Return Claude Code's JSON deny for a block, as one line."""
    if not decision.blocked or decision.reason is None:
        raise ValueError("only a block with a reason has a deny output")
    payload = {
        "hookSpecificOutput": {
            "hookEventName": HOOK_EVENT,
            "permissionDecision": "deny",
            "permissionDecisionReason": decision.reason,
        }
    }
    return (json.dumps(payload, ensure_ascii=True, separators=(",", ":")) + "\n").encode("ascii")
