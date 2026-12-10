"""The guard's rules and the fixed reason each one gives the agent (BR5.4).

A reason names the rule and how a human can proceed. Its only variable part is
the protected pattern from the policy or the tool's name, which the input check
has limited to letters, digits, ``_``, ``-`` and ``.``; it never repeats a
command's arguments, a file's content or a secret.
"""

from sre_guard.model import GuardDecision, Outcome, ToolType

PROTECTED_PATH = "protected-path"
PROTECTED_PATH_SHELL = "protected-path-shell"
CREDENTIAL_STORE = "credential-store"
UNPARSED_COMMAND = "unparsed-command"
MCP_NOT_ALLOWLISTED = "mcp-not-allowlisted"
UNKNOWN_TOOL = "unknown-tool"
REMOTE_AGENT = "remote-agent"
MONITOR_NOT_COMMAND = "monitor-not-command"
GUARD_INPUT = "guard-input"
GUARD_POLICY = "guard-policy"
GUARD_RUNTIME = "guard-runtime"
GUARD_DEADLINE = "guard-deadline"
GUARD_FAILURE = "guard-failure"

JUDGED_RULES = (
    PROTECTED_PATH,
    PROTECTED_PATH_SHELL,
    CREDENTIAL_STORE,
    UNPARSED_COMMAND,
    MCP_NOT_ALLOWLISTED,
    UNKNOWN_TOOL,
    REMOTE_AGENT,
    MONITOR_NOT_COMMAND,
)
"""The rules that judge a tool call once the guard is running with a valid policy."""

GUARD_RULES = (GUARD_INPUT, GUARD_POLICY, GUARD_RUNTIME, GUARD_DEADLINE, GUARD_FAILURE)
"""The rules that block when the guard itself cannot judge the call (BR5.1)."""

_REASONS = {
    PROTECTED_PATH: (
        "{pattern} is a protected path, so the agent cannot edit it. "
        "Ask the human to make this change from their own terminal."
    ),
    PROTECTED_PATH_SHELL: (
        "The command names {pattern}, which the guard protects, and is not a plain read the "
        "policy allows. Use a read such as cat, ls, grep or git diff with no redirection, or "
        "ask the human to run the command."
    ),
    CREDENTIAL_STORE: (
        "The call names {pattern}, a credential store. No shell command or read tool may "
        "name a credential store, not even to read it; the cloud and GitHub CLIs read their "
        "own sign-in. Ask the human if a credential is needed."
    ),
    UNPARSED_COMMAND: (
        "The guard could not split this command with confidence: it is too long, nested too "
        "deeply, or uses a shell construct the guard does not model. Rewrite it as plain "
        "commands, or ask the human to run it."
    ),
    MCP_NOT_ALLOWLISTED: (
        "The MCP tool {tool} is not on the guard's allowlist. Ask the human to add it through "
        "a reviewed pull request."
    ),
    UNKNOWN_TOOL: (
        "The tool {tool} is not on the guard's known-tools list. Ask the human to add it "
        "through a reviewed pull request."
    ),
    REMOTE_AGENT: (
        "An agent that runs remotely would make tool calls this guard never sees. Run the "
        "agent locally."
    ),
    MONITOR_NOT_COMMAND: (
        "Monitor may only run a shell command, which the guard can judge. Use its command form."
    ),
    GUARD_INPUT: (
        "The guard could not read this tool call's input. Retry the call; if it keeps "
        "failing, ask the human to check the guard."
    ),
    GUARD_POLICY: (
        "The guard policy, tools/claude-hooks/guard-policy.toml, is missing or invalid, so "
        "every call is blocked. Ask the human to fix it."
    ),
    GUARD_RUNTIME: (
        "The guard is not running under uv-managed CPython 3.12 with -I and -S, so it cannot "
        "be trusted. Ask the human to check the hook settings, and to run "
        "`uv python install 3.12` if the interpreter is missing."
    ),
    GUARD_DEADLINE: (
        "The guard did not finish within its deadline. Retry with a simpler command, or ask "
        "the human to run it."
    ),
    GUARD_FAILURE: (
        "The guard failed unexpectedly. Ask the human to check the guard, "
        "tools/claude-hooks/guard.py."
    ),
}

_UNRESOLVED_WRITE = (
    "The command writes to a path the guard cannot work out before it runs: an unknown "
    "variable, a command substitution, input from xargs or find, or an unknown directory. "
    "Write the path out in full, or ask the human to run the command."
)


def reason(rule: str, *, pattern: str | None = None, tool: str | None = None) -> str:
    """Return the fixed reason for ``rule``, naming at most the pattern or the tool."""
    if rule == PROTECTED_PATH_SHELL and pattern is None:
        detail = _UNRESOLVED_WRITE
    else:
        detail = _REASONS[rule].format(pattern=pattern or "a path", tool=tool or "this tool")
    return f"Blocked by the coding agent's guard (rule {rule}). {detail}"


def block(
    rule: str,
    tool_type: ToolType,
    *,
    pattern: str | None = None,
    tool: str | None = None,
    mcp_server: str | None = None,
    mcp_tool: str | None = None,
) -> GuardDecision:
    """Return a block by ``rule``, with its fixed reason."""
    text = reason(rule, pattern=pattern, tool=tool)
    return GuardDecision(Outcome.BLOCK, tool_type, rule, text, mcp_server, mcp_tool)


def allow(tool_type: ToolType) -> GuardDecision:
    return GuardDecision(Outcome.ALLOW, tool_type)
