"""Tests for dispatch by tool type (SD-6, REQ-005.1).

Every tool call reaches the guard (the catch-all matcher); a tool type the
guard does not know, or an input it cannot read, is blocked.
"""

from pathlib import Path

import pytest
from sre_guard.model import GuardDecision, Outcome, ToolCallRequest, ToolType
from sre_guard.reasons import (
    GUARD_INPUT,
    MCP_NOT_ALLOWLISTED,
    MONITOR_NOT_COMMAND,
    PROTECTED_PATH_SHELL,
    REMOTE_AGENT,
    UNKNOWN_TOOL,
    UNPARSED_COMMAND,
)
from sre_guard.tools import HookCall, Judge, asks_remote

from tests.u2.support import SESSION, bash, call


def test_req_005_1_mcp_calls_are_split_and_denied(judge: Judge, project: Path) -> None:
    """Every MCP call is denied until the allowlist arrives (BR2.6, REQ-005.1)."""
    decision = judge.judge(call("mcp__example-server__read_item", project, id="1"))
    assert decision.outcome is Outcome.BLOCK
    assert decision.rule == MCP_NOT_ALLOWLISTED
    assert decision.tool_type is ToolType.MCP
    assert decision.mcp_server == "example-server"
    assert decision.mcp_tool == "read_item"
    assert decision.reason is not None
    assert "mcp__example-server__read_item" in decision.reason


@pytest.mark.parametrize("name", ["mcp__", "mcp__server", "mcp__server__", "mcp____tool"])
def test_req_005_1_malformed_mcp_names_are_input_errors(
    judge: Judge, project: Path, name: str
) -> None:
    assert judge.judge(call(name, project)).rule == GUARD_INPUT


def test_req_005_1_mcp_tool_names_keep_later_separators(judge: Judge, project: Path) -> None:
    request = judge.classify(call("mcp__srv__a__b", project))
    assert isinstance(request, ToolCallRequest)
    assert request.mcp_server == "srv"
    assert request.mcp_tool == "a__b"


def test_req_005_1_shell_tools_are_analysed(judge: Judge, project: Path) -> None:
    request = judge.classify(bash("ls", project))
    assert isinstance(request, ToolCallRequest)
    assert request.tool_type is ToolType.SHELL
    assert request.command == "ls"
    assert judge.judge(bash("ls", project)).outcome is Outcome.ALLOW


def test_req_005_1_unparsed_command_is_blocked(judge: Judge, project: Path) -> None:
    """A command the analyser cannot split is blocked (BR5.2, REQ-005.1)."""
    decision = judge.judge(bash("echo $'\\x2emcp.json'", project))
    assert decision.rule == UNPARSED_COMMAND
    assert decision.tool_type is ToolType.SHELL


@pytest.mark.parametrize("tool_input", [{}, {"command": 3}, {"command": None}])
def test_req_005_1_shell_without_a_command_is_an_input_error(
    judge: Judge, project: Path, tool_input: dict[str, object]
) -> None:
    decision = judge.judge(call("Bash", project, **tool_input))
    assert decision.rule == GUARD_INPUT
    assert decision.tool_type is ToolType.SHELL


def test_req_005_1_monitor_commands_are_shell(judge: Judge, project: Path) -> None:
    """Monitor's command form is judged as a shell command (SD-6, REQ-005.1)."""
    allowed = judge.judge(call("Monitor", project, command="tail -f src/app.log", timeout_ms=1))
    blocked = judge.judge(call("Monitor", project, command="tail -f x > .mcp.json"))
    assert allowed.outcome is Outcome.ALLOW
    assert blocked.rule == PROTECTED_PATH_SHELL


def test_req_005_1_monitor_websocket_is_denied(judge: Judge, project: Path) -> None:
    decision = judge.judge(call("Monitor", project, ws="wss://example.invalid/feed"))
    assert decision.rule == MONITOR_NOT_COMMAND


@pytest.mark.parametrize(
    "tool_input",
    [{}, {"file_path": ""}, {"file_path": 3}, {"file_path": "a\x00b"}, {"path": "a"}],
)
def test_req_005_1_file_edit_without_a_path_is_an_input_error(
    judge: Judge, project: Path, tool_input: dict[str, object]
) -> None:
    decision = judge.judge(call("Write", project, **tool_input))
    assert decision.rule == GUARD_INPUT
    assert decision.tool_type is ToolType.FILE_EDIT


def test_req_005_1_file_edit_request_keeps_its_paths(judge: Judge, project: Path) -> None:
    request = judge.classify(call("Edit", project, file_path="src/app.py", old_string="a"))
    assert isinstance(request, ToolCallRequest)
    assert request.tool_type is ToolType.FILE_EDIT
    assert request.target_paths == ("src/app.py",)


KNOWN_TOOL_INPUTS: dict[str, dict[str, object]] = {
    "Read": {"file_path": "src/app.py"},
    "Glob": {"pattern": "**/*.py"},
    "Grep": {"pattern": "def main"},
    "WebFetch": {"url": "https://example.com", "prompt": "summarise"},
    "WebSearch": {"query": "example"},
    "TodoWrite": {"todos": []},
    "Skill": {"skill": "example"},
    "Agent": {"prompt": "look at the code"},
    "TaskCreate": {"subject": "example", "description": "example"},
    "TaskGet": {"taskId": "1"},
    "TaskList": {},
    "TaskUpdate": {"taskId": "1", "status": "completed"},
    "SubagentHandback": {"message": "example report"},
    "ReportFindings": {"findings": []},
    "WaitForMcpServers": {"servers": ["context7"]},
}


@pytest.mark.parametrize("name", list(KNOWN_TOOL_INPUTS))
def test_req_005_1_known_tools_are_allowed(judge: Judge, project: Path, name: str) -> None:
    decision = judge.judge(call(name, project, **KNOWN_TOOL_INPUTS[name]))
    assert decision.outcome is Outcome.ALLOW
    assert decision.tool_type is ToolType.OTHER


@pytest.mark.parametrize(
    "name",
    [
        "PowerShell",
        "bash",
        "NewTool",
        "read",
        "SendMessage",
        "EnterWorktree",
        "ExitWorktree",
        "Workflow",
        "CronCreate",
        "ScheduleWakeup",
        "RemoteTrigger",
        "PushNotification",
        "Artifact",
        "SendUserFile",
        "REPL",
        "TaskOutput",
        "SendToProject",
    ],
)
def test_req_005_1_unknown_tools_are_denied(judge: Judge, project: Path, name: str) -> None:
    """A tool not on the known-tools list is denied (SD-6, REQ-005.1)."""
    decision = judge.judge(call(name, project, command="x"))
    assert decision.rule == UNKNOWN_TOOL
    assert decision.tool_type is ToolType.UNKNOWN
    assert decision.reason is not None
    assert f"The tool {name} is not on" in decision.reason


@pytest.mark.parametrize("name", ["Agent", "Task"])
def test_req_005_1_remote_agents_are_denied(judge: Judge, project: Path, name: str) -> None:
    """An agent run remotely would escape the guard, so it is denied (REQ-005.1)."""
    decision = judge.judge(call(name, project, prompt="x", isolation="remote"))
    assert decision.rule == REMOTE_AGENT
    local = judge.judge(call(name, project, prompt="check the remote branch", isolation="worktree"))
    assert local.outcome is Outcome.ALLOW


@pytest.mark.parametrize(
    ("tool_input", "expected"),
    [
        ({"remote": True}, True),
        ({"Remote": "yes"}, True),
        ({"run_remotely": 1}, True),
        ({"remote_session": {"id": "x"}}, True),
        ({"mode": "Cloud"}, True),
        ({"environment": "remote-sandbox"}, True),
        ({"remote": False}, False),
        ({"remote": None}, False),
        ({"remote": ""}, False),
        ({"remote": 0}, False),
        ({"mode": "local"}, False),
        ({"environment": 5}, False),
        ({"prompt": "deploy to the cloud remotely"}, False),
        ({"description": "remote"}, False),
    ],
)
def test_req_005_1_asks_remote(tool_input: dict[str, object], expected: bool) -> None:
    assert asks_remote(tool_input) is expected


def test_req_005_1_remote_check_applies_only_to_local_only_tools(
    judge: Judge, project: Path
) -> None:
    assert judge.judge(call("WebFetch", project, url="x", remote=True)).outcome is Outcome.ALLOW


def test_req_005_1_classify_carries_the_call_fields(judge: Judge, project: Path) -> None:
    hook_call = HookCall(SESSION, "Read", str(project), {"file_path": "x"}, agent_id="agent-1")
    request = judge.classify(hook_call)
    assert isinstance(request, ToolCallRequest)
    assert request.session_id == SESSION
    assert request.cwd == str(project)
    assert request.agent_id == "agent-1"


def test_req_005_1_classify_returns_blocks_directly(judge: Judge, project: Path) -> None:
    assert isinstance(judge.classify(call("NewTool", project)), GuardDecision)
