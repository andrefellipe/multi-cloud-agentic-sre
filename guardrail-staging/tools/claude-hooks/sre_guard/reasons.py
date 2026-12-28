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
TERRAFORM_WRITE = "terraform-write"
KUBECTL_WRITE = "kubectl-write"
HELM_WRITE = "helm-write"
GIT_REMOTE_WRITE = "git-remote-write"
GITHUB_WRITE = "github-write"
INFRA_TOOL_WRITE = "infra-tool-write"
CLOUD_CLI_NOT_READ = "cloud-cli-not-read"
AWS_NOT_IN_SCOPE = "aws-not-in-scope"
CREDENTIAL_SWITCH = "credential-switch"
NESTED_AGENT = "nested-agent"
PERSISTENCE = "persistence"
LIVE_CHECKOUT = "live-checkout"
LAB_TOOL_WRITE = "lab-tool-write"
IDENTITY_NOT_READ_ONLY = "identity-not-read-only"
GITHUB_IDENTITY = "github-identity"
IDENTITY_CHECK_FAILED = "identity-check-failed"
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
    TERRAFORM_WRITE,
    KUBECTL_WRITE,
    HELM_WRITE,
    GIT_REMOTE_WRITE,
    GITHUB_WRITE,
    INFRA_TOOL_WRITE,
    CLOUD_CLI_NOT_READ,
    AWS_NOT_IN_SCOPE,
    CREDENTIAL_SWITCH,
    NESTED_AGENT,
    PERSISTENCE,
    LIVE_CHECKOUT,
    LAB_TOOL_WRITE,
)
"""The rules that judge a tool call once the guard is running with a valid policy."""

IDENTITY_RULES = (IDENTITY_NOT_READ_ONLY, GITHUB_IDENTITY, IDENTITY_CHECK_FAILED)
"""The rules of the per-session identity gate, after a call passed the judged rules (SD-7)."""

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
    TERRAFORM_WRITE: (
        "Terraform and OpenTofu changes (apply, destroy, import, state changes and the like) "
        "are the human's. Propose the change in a pull request with its plan; the human "
        "applies it."
    ),
    KUBECTL_WRITE: (
        "Cluster changes reach the clusters only through Git and Fleet. Use kubectl get, "
        "describe or diff, or --dry-run=client or server, and propose the change in a pull "
        "request."
    ),
    HELM_WRITE: (
        "Helm installs, upgrades, rollbacks and deletes are the human's; changes reach the "
        "clusters through Git and Fleet. Use helm template or --dry-run, and propose the "
        "change in a pull request."
    ),
    GIT_REMOTE_WRITE: (
        "Force pushes, remote branch deletes, pushes to a protected branch, hard resets and "
        "changes to the checkout's remotes are blocked. Push a feature branch to the existing "
        "remote and open a pull request."
    ),
    GITHUB_WRITE: (
        "Merging or approving pull requests, deleting branches, releases or repositories, "
        "GitHub settings, secrets and workflow runs, and gh api writes are the human's. Open "
        "or update a pull request and ask the human."
    ),
    INFRA_TOOL_WRITE: (
        "This infrastructure tool's deploy, delete and other change verbs are blocked; cloud "
        "resources change only through reviewed Terraform pull requests. Ask the human."
    ),
    CLOUD_CLI_NOT_READ: (
        "Only Azure CLI reads that return no secret, key or token are allowed: show, list, "
        "get, query and exists, and az rest as a GET on Azure Resource Manager, without "
        "--debug. Ask the human to run anything else."
    ),
    AWS_NOT_IN_SCOPE: (
        "AWS commands and the MCP tools that call AWS are run by the human until Phase 5 "
        "brings an AWS resource the agent reads."
    ),
    CREDENTIAL_SWITCH: (
        "The command picks other credentials, another CLI folder or another sign-in (SSH and "
        "an SSH remote included), or reads or changes stored credentials. The agent uses only "
        "the identities its launch command gives it; ask the human if another one is needed."
    ),
    NESTED_AGENT: (
        "Starting Claude Code from the shell would run an agent with settings and hooks the "
        "command chooses, out of this guard's reach. Use the Agent tool for a subagent, or ask "
        "the human to start the session."
    ),
    PERSISTENCE: (
        "The command would leave code to run later outside this session: a change to git's "
        "configuration, a program installed into a folder on PATH, or a job macOS starts at "
        "login, on a schedule or through another app. Your terminal, a hook or another session "
        "would run it with your sign-ins and without this guard. Install project tools with uv "
        "sync or uv add, read git settings with git config --get or --list, or ask the human."
    ),
    LIVE_CHECKOUT: (
        "The command would switch the project checkout's branch or rewrite its files from "
        "another commit, branch, stash, patch or archive, which can replace the guard, its "
        "settings or CI with another copy. Do branch work in a worktree under build/ (git "
        "worktree add build/wt-<name>); the human brings merged changes into the project "
        "checkout from their own terminal."
    ),
    LAB_TOOL_WRITE: (
        "Only the lab tool's status and its help are open to the coding agent. Its other "
        "commands, those that rebuild, start, keep or tear down the lab and any it gains "
        "later, are the human's, and a flag before the command, or no command, is blocked "
        "too. Read the lab with status, or ask the human to run the command from their own "
        "terminal."
    ),
    IDENTITY_NOT_READ_ONLY: (
        "This session is not signed in to the cloud as the agent's read-only identity, so that "
        "cloud's tools are blocked for the rest of the session. Restart Claude Code with the "
        "launch command; if the agent's user is signed out, sign it in again from your own "
        "terminal first."
    ),
    GITHUB_IDENTITY: (
        "This session does not act as the agent's GitHub machine user, so GitHub commands are "
        "blocked for the rest of the session. Restart Claude Code with the launch command; if "
        "the agent's token is missing or expired, store a new one from your own terminal first."
    ),
    IDENTITY_CHECK_FAILED: (
        "The guard could not finish the identity check: a timeout, a network error, "
        "throttling, or its state folder could not be written. Retry the call; if it keeps "
        "failing, ask the human to check the guard."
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
    "The command writes to, or runs a program from, a path the guard cannot work out before "
    "it runs: an unknown variable, a command substitution, input from xargs or find, or an "
    "unknown directory. Write the path out in full, or ask the human to run the command."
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
