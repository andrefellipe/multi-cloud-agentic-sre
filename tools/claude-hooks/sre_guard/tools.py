"""Dispatch by tool type (GC3, SD-6, REQ-005.1).

- **Shell:** the policy's shell tools (``Bash``), and ``Monitor`` when it runs a
  ``command``. The command goes through the shell analyser and the path rules.
  ``Monitor``'s WebSocket form is denied (``monitor-not-command``).
- **File edit:** ``Write``, ``Edit``, ``MultiEdit`` and ``NotebookEdit``, judged
  by the path they write (``file_path``, or ``notebook_path``).
- **Read tools:** ``Read``, ``Grep`` and ``Glob`` are known tools, also judged by
  the path they read against the credential stores (:data:`READ_TOOLS`).
- **MCP:** any name that starts with ``mcp__``, split as
  ``mcp__<server>__<tool>``. The allowlist comes with the next PR, so until then
  every MCP call is denied (``mcp-not-allowlisted``).
- **Known tools:** any other tool passes only if the policy's known-tools list
  names it (``unknown-tool`` otherwise). An ``Agent`` or ``Task`` call that asks
  to run remotely is denied (``remote-agent``), because a remote agent's own
  tool calls never reach this guard.

Claude Code documents no field for a remote run, so :func:`asks_remote` looks
for one by name and value; see its docstring.
"""

from collections.abc import Mapping
from dataclasses import dataclass

from sre_guard.model import GuardDecision, GuardPolicy, ToolCallRequest, ToolType
from sre_guard.paths import ProtectedSet
from sre_guard.reasons import (
    GUARD_INPUT,
    MCP_NOT_ALLOWLISTED,
    MONITOR_NOT_COMMAND,
    REMOTE_AGENT,
    UNKNOWN_TOOL,
    UNPARSED_COMMAND,
    allow,
    block,
)
from sre_guard.rules_paths import PathRules
from sre_guard.shell import UnparsedCommandError, analyse

PATH_FIELDS = ("file_path", "notebook_path")
"""The fields that name the file a file-edit tool writes."""


@dataclass(frozen=True, slots=True)
class ReadTool:
    """How a read tool names what it reads, for the credential-store rule (BR1.5)."""

    path_field: str
    required: bool
    recursive: bool
    pattern_field: str | None = None


READ_TOOLS = {
    "Read": ReadTool("file_path", required=True, recursive=False),
    "Grep": ReadTool("path", required=False, recursive=True),
    "Glob": ReadTool("path", required=False, recursive=False, pattern_field="pattern"),
}
"""The read tools judged by path against the credential stores. A missing or
empty optional path means the working directory, as Claude Code reads it."""

REMOTE_KEYS = frozenset({"remote", "run_remotely", "remote_session"})
REMOTE_VALUE_KEYS = frozenset(
    {"isolation", "mode", "location", "environment", "execution", "target", "runtime", "where"}
)


@dataclass(frozen=True, slots=True)
class HookCall:
    """One tool call as the hook input gives it, after its fields were checked (SD-14)."""

    session_id: str
    tool_name: str
    cwd: str
    tool_input: Mapping[str, object]
    agent_id: str | None = None


def _request(
    call: HookCall,
    tool_type: ToolType,
    *,
    command: str | None = None,
    target_paths: tuple[str, ...] = (),
    mcp_server: str | None = None,
    mcp_tool: str | None = None,
) -> ToolCallRequest:
    return ToolCallRequest(
        session_id=call.session_id,
        tool_name=call.tool_name,
        tool_type=tool_type,
        cwd=call.cwd,
        command=command,
        target_paths=target_paths,
        mcp_server=mcp_server,
        mcp_tool=mcp_tool,
        agent_id=call.agent_id,
    )


def asks_remote(tool_input: Mapping[str, object]) -> bool:
    """Return True if an agent call seems to ask for a remote run.

    True when a field named ``remote``, ``run_remotely`` or ``remote_session`` is
    set to anything but false, null or empty, or when a field such as
    ``isolation``, ``mode`` or ``environment`` holds text containing ``remote``
    or ``cloud``. The prompt and the description are never read.
    """
    for key, value in tool_input.items():
        name = key.casefold()
        if name in REMOTE_KEYS and value not in (False, None, "", 0):
            return True
        if name in REMOTE_VALUE_KEYS and isinstance(value, str):
            text = value.casefold()
            if "remote" in text or "cloud" in text:
                return True
    return False


class Judge:
    """Judges tool calls against one policy, one project root and one home directory."""

    def __init__(
        self, policy: GuardPolicy, *, project_root: str, home: str, env: Mapping[str, str]
    ) -> None:
        self.policy = policy
        self.home = home
        self.env = env
        self.protected = ProtectedSet(policy.protected_paths, project_root, home)
        self.paths = PathRules(policy, self.protected, home)

    def classify(self, call: HookCall) -> ToolCallRequest | GuardDecision:
        """Return the call as a request of one tool type, or the block that ends it here."""
        name = call.tool_name
        types = self.policy.tool_types
        if name.startswith("mcp__"):
            server, separator, tool = name[len("mcp__") :].partition("__")
            if not server or not separator or not tool:
                return block(GUARD_INPUT, ToolType.UNKNOWN)
            return _request(call, ToolType.MCP, mcp_server=server, mcp_tool=tool)
        if name in types.monitor and "ws" in call.tool_input:
            return block(MONITOR_NOT_COMMAND, ToolType.OTHER)
        if name in types.shell or name in types.monitor:
            command = call.tool_input.get("command")
            if not isinstance(command, str):
                return block(GUARD_INPUT, ToolType.SHELL)
            return _request(call, ToolType.SHELL, command=command)
        if name in types.file_edit:
            paths = tuple(
                value for key in PATH_FIELDS if isinstance(value := call.tool_input.get(key), str)
            )
            if not paths or any(not path or "\x00" in path for path in paths):
                return block(GUARD_INPUT, ToolType.FILE_EDIT)
            return _request(call, ToolType.FILE_EDIT, target_paths=paths)
        if name in types.known_tools:
            if name in types.local_only_tools and asks_remote(call.tool_input):
                return block(REMOTE_AGENT, ToolType.OTHER)
            return _request(call, ToolType.OTHER)
        return block(UNKNOWN_TOOL, ToolType.UNKNOWN, tool=name)

    def judge(self, call: HookCall) -> GuardDecision:
        """Return the guard's decision on ``call``."""
        classified = self.classify(call)
        if isinstance(classified, GuardDecision):
            return classified
        request = classified
        if request.tool_type is ToolType.SHELL:
            return self._shell(request)
        if request.tool_type is ToolType.FILE_EDIT:
            finding = self.paths.check_edit(request.target_paths, request.cwd)
            if finding is None:
                return allow(ToolType.FILE_EDIT)
            return block(finding.rule, ToolType.FILE_EDIT, pattern=finding.pattern)
        if request.tool_type is ToolType.MCP:
            return block(
                MCP_NOT_ALLOWLISTED,
                ToolType.MCP,
                tool=request.tool_name,
                mcp_server=request.mcp_server,
                mcp_tool=request.mcp_tool,
            )
        if call.tool_name in READ_TOOLS:
            return self._read(call, READ_TOOLS[call.tool_name])
        return allow(ToolType.OTHER)

    def _read(self, call: HookCall, spec: ReadTool) -> GuardDecision:
        path = call.tool_input.get(spec.path_field)
        if path is None or path == "":
            if spec.required:
                return block(GUARD_INPUT, ToolType.OTHER)
            path = call.cwd
        pattern: str | None = None
        if spec.pattern_field is not None:
            raw = call.tool_input.get(spec.pattern_field)
            if isinstance(raw, str):
                pattern = raw or None
            elif raw is not None:
                return block(GUARD_INPUT, ToolType.OTHER)
        if not isinstance(path, str) or "\x00" in path or "\x00" in (pattern or ""):
            return block(GUARD_INPUT, ToolType.OTHER)
        finding = self.paths.check_read(path, call.cwd, recursive=spec.recursive, pattern=pattern)
        if finding is None:
            return allow(ToolType.OTHER)
        return block(finding.rule, ToolType.OTHER, pattern=finding.pattern)

    def _shell(self, request: ToolCallRequest) -> GuardDecision:
        try:
            segments = analyse(
                request.command or "",
                cwd=request.cwd,
                home=self.home,
                env=self.env,
                limits=self.policy.limits,
            )
        except UnparsedCommandError:
            return block(UNPARSED_COMMAND, ToolType.SHELL)
        finding = self.paths.check_shell(segments)
        if finding is None:
            return allow(ToolType.SHELL)
        return block(finding.rule, ToolType.SHELL, pattern=finding.pattern)
