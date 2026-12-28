"""Dispatch by tool type (GC3, SD-6, REQ-005.1).

- **Shell:** the policy's shell tools (``Bash``), and ``Monitor`` when it runs a
  ``command``. The command goes through the shell analyser, then each rule
  over every segment, in this order: the path rules (credential stores, then
  protected paths), the credential rule, the nested Claude Code rule, the
  persistence rule, the live-checkout rule, the verb families, the Azure
  read model and the AWS switch, then the allow-list rules (u3's lab tool,
  LSD-5). What ``uv run``, ``uvx`` or ``python -m uv`` starts is a segment of
  its own, nested in the launcher's, so every rule judges it, and it needs the
  identity verdicts its program needs. ``Monitor``'s WebSocket form is denied
  (``monitor-not-command``).
- **File edit:** ``Write``, ``Edit``, ``MultiEdit`` and ``NotebookEdit``, judged
  by the path they write (``file_path``, or ``notebook_path``).
- **Read tools:** ``Read``, ``Grep`` and ``Glob`` are known tools, also judged by
  the path they read against the credential stores (:data:`READ_TOOLS`).
- **MCP:** any name that starts with ``mcp__``, split as
  ``mcp__<server>__<tool>`` and judged against the allowlist (``rules_mcp``).
  The policy's MCP resource tools (``ListMcpResourcesTool``,
  ``ReadMcpResourceTool``) are MCP calls too: of the server their ``server``
  field names, with the resource tool's own name as the tool, against the same
  allowlist. A call that names no server reaches every server, so it is
  ``mcp-not-allowlisted``.
- **Known tools:** any other tool passes only if the policy's known-tools list
  names it (``unknown-tool`` otherwise). An ``Agent`` or ``Task`` call that asks
  to run remotely is denied (``remote-agent``), because a remote agent's own
  tool calls never reach this guard.

An allowed call can still need a session's identity verdict (SD-7): an ``az``
segment the Azure one, an ``aws`` segment (once AWS is on) the AWS one, and a
``gh`` segment or a git command that talks to the remote the GitHub one.
:meth:`Judge.assess` returns those providers with the decision, and ``main``
runs the identity gate.

Claude Code documents no field for a remote run, so :func:`asks_remote` looks
for one by name and value; see its docstring.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from sre_guard.commands import Command, UnreadableError, command_of, leading_words, values
from sre_guard.model import (
    TOOL_NAME,
    CommandSegment,
    GuardDecision,
    GuardPolicy,
    Outcome,
    Provider,
    ToolCallRequest,
    ToolType,
)
from sre_guard.paths import ProtectedSet
from sre_guard.reasons import (
    CREDENTIAL_SWITCH,
    GUARD_INPUT,
    LIVE_CHECKOUT,
    MCP_NOT_ALLOWLISTED,
    MONITOR_NOT_COMMAND,
    NESTED_AGENT,
    PERSISTENCE,
    REMOTE_AGENT,
    UNKNOWN_TOOL,
    UNPARSED_COMMAND,
    allow,
    block,
)
from sre_guard.rules_agents import starts_claude
from sre_guard.rules_allowlists import AllowListRules
from sre_guard.rules_aws import AwsRules
from sre_guard.rules_azure import AzureRules, is_ungated
from sre_guard.rules_checkout import CheckoutRules
from sre_guard.rules_credentials import GIT_VALUE_FLAGS, CredentialRules
from sre_guard.rules_mcp import McpRules
from sre_guard.rules_paths import PathRules
from sre_guard.rules_persistence import PersistenceRules
from sre_guard.rules_verbs import VerbRules
from sre_guard.shell import UnparsedCommandError, analyse, walk

PROVIDER_ORDER = (Provider.AZURE, Provider.AWS, Provider.GITHUB)
GH_UNGATED: tuple[list[str], ...] = ([], ["--version"], ["version"], ["--help"], ["-h"], ["help"])
"""Whole gh commands that call no GitHub API, so they need no identity check."""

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


@dataclass(frozen=True, slots=True)
class Assessment:
    """The decision on a call, and the providers whose verdicts an allowed call needs."""

    decision: GuardDecision
    providers: tuple[Provider, ...] = ()


def _request(
    call: HookCall,
    tool_type: ToolType,
    *,
    command: str | None = None,
    target_paths: tuple[str, ...] = (),
    mcp_server: str | None = None,
    mcp_server_source: str | None = None,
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
        mcp_server_source=mcp_server_source,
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
        self.credentials = CredentialRules(policy)
        self.persistence = PersistenceRules(home)
        self.checkout = CheckoutRules(self.protected, project_root, home)
        self.verbs = VerbRules(policy)
        self.azure = AzureRules(policy)
        self.aws = AwsRules(policy)
        self.allow_lists = AllowListRules(policy, project_root)
        self.mcp = McpRules(policy, project_root)
        self.remote_git = frozenset(name.casefold() for name in policy.remote_git_commands)

    def classify(self, call: HookCall) -> ToolCallRequest | GuardDecision:
        """Return the call as a request of one tool type, or the block that ends it here."""
        name = call.tool_name
        types = self.policy.tool_types
        if name.startswith("mcp__"):
            server, separator, tool = name[len("mcp__") :].partition("__")
            if not server or not separator or not tool:
                return block(GUARD_INPUT, ToolType.UNKNOWN)
            source = self.mcp.source(server)
            return _request(
                call, ToolType.MCP, mcp_server=server, mcp_server_source=source, mcp_tool=tool
            )
        if name in types.mcp_resource:
            return self._mcp_resource(call)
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

    def _mcp_resource(self, call: HookCall) -> ToolCallRequest | GuardDecision:
        """Return an MCP resource tool's call as an MCP call of the server it names."""
        name = call.tool_name
        server = call.tool_input.get("server")
        if server is None or server == "":
            # No server lists or reads the resources of every connected server.
            return block(MCP_NOT_ALLOWLISTED, ToolType.MCP, tool=name, mcp_tool=name)
        if not isinstance(server, str):
            return block(GUARD_INPUT, ToolType.MCP, mcp_tool=name)
        if TOOL_NAME.fullmatch(server) is None:
            # Not a name the allowlist could hold, such as a connector's display name.
            return block(MCP_NOT_ALLOWLISTED, ToolType.MCP, tool=name, mcp_tool=name)
        source = self.mcp.source(server)
        return _request(
            call, ToolType.MCP, mcp_server=server, mcp_server_source=source, mcp_tool=name
        )

    def judge(self, call: HookCall) -> GuardDecision:
        """Return the guard's decision on ``call``, before any identity check."""
        return self.assess(call).decision

    def assess(self, call: HookCall) -> Assessment:
        """Return the decision on ``call`` and the providers whose verdicts it needs."""
        classified = self.classify(call)
        if isinstance(classified, GuardDecision):
            return Assessment(classified)
        request = classified
        if request.tool_type is ToolType.SHELL:
            return self._shell(request)
        if request.tool_type is ToolType.FILE_EDIT:
            finding = self.paths.check_edit(request.target_paths, request.cwd)
            if finding is None:
                return Assessment(allow(ToolType.FILE_EDIT))
            return Assessment(block(finding.rule, ToolType.FILE_EDIT, pattern=finding.pattern))
        if request.tool_type is ToolType.MCP:
            return self._mcp(request)
        if call.tool_name in READ_TOOLS:
            return Assessment(self._read(call, READ_TOOLS[call.tool_name]))
        return Assessment(allow(ToolType.OTHER))

    def _mcp(self, request: ToolCallRequest) -> Assessment:
        server, tool = request.mcp_server or "", request.mcp_tool or ""
        verdict = self.mcp.check(server, tool)
        if verdict.rule is not None:
            decision = block(
                verdict.rule,
                ToolType.MCP,
                tool=request.tool_name,
                mcp_server=server,
                mcp_tool=tool,
            )
            return Assessment(decision)
        allowed = GuardDecision(Outcome.ALLOW, ToolType.MCP, mcp_server=server, mcp_tool=tool)
        providers = () if verdict.provider is None else (verdict.provider,)
        return Assessment(allowed, providers)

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

    def _shell(self, request: ToolCallRequest) -> Assessment:
        try:
            segments = analyse(
                request.command or "",
                cwd=request.cwd,
                home=self.home,
                env=self.env,
                limits=self.policy.limits,
            )
            finding = self.paths.check_shell(segments)
            if finding is not None:
                return Assessment(block(finding.rule, ToolType.SHELL, pattern=finding.pattern))
            all_segments = list(walk(segments))
            commands = [command_of(segment) for segment in all_segments]
            if any(self.credentials.check(command) for command in commands):
                return Assessment(block(CREDENTIAL_SWITCH, ToolType.SHELL))
            if any(starts_claude(command) for command in commands):
                return Assessment(block(NESTED_AGENT, ToolType.SHELL))
            if any(self.persistence.check(command) for command in commands):
                return Assessment(block(PERSISTENCE, ToolType.SHELL))
            if any(self.checkout.check(command) for command in commands):
                return Assessment(block(LIVE_CHECKOUT, ToolType.SHELL))
            for check in (self.verbs.check, self._cloud, self.allow_lists.check):
                for command in commands:
                    rule = check(command)
                    if rule is not None:
                        return Assessment(block(rule, ToolType.SHELL))
            providers = self._providers(all_segments)
        except (UnparsedCommandError, UnreadableError):
            return Assessment(block(UNPARSED_COMMAND, ToolType.SHELL))
        return Assessment(allow(ToolType.SHELL), providers)

    def _cloud(self, command: Command) -> str | None:
        if command.name == "az":
            return self.azure.check(command)
        if command.name == "aws":
            return self.aws.check(command)
        return None

    def _providers(self, segments: Sequence[CommandSegment]) -> tuple[Provider, ...]:
        """Return the providers whose verdicts the allowed segments need (BR4.1, BR4.5)."""
        needed: set[Provider] = set()
        for segment in segments:
            command = command_of(segment)
            if command.name == "az" and not is_ungated(command):
                needed.add(Provider.AZURE)
            elif command.name == "aws" and self.policy.aws_enabled:
                needed.add(Provider.AWS)
            elif command.name == "gh" and not self._gh_ungated(command):
                needed.add(Provider.GITHUB)
            elif command.name == "git":
                words = leading_words(command.args, 1, GIT_VALUE_FLAGS)
                if words and words[0] in self.remote_git:
                    needed.add(Provider.GITHUB)
        return tuple(provider for provider in PROVIDER_ORDER if provider in needed)

    @staticmethod
    def _gh_ungated(command: Command) -> bool:
        try:
            return values(command.args) in GH_UNGATED
        except UnreadableError:
            return False
