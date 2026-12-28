"""The guard's entities and policy types, from ``functional-design/entities.md``.

Every type is a frozen dataclass that checks its own values when it is built and
raises :class:`ModelError` when one is out of shape, so the rest of the guard
works only with values it can trust. The names follow the entities; the extra
fields each carries are noted on the type.

The CI-side entities (PullRequestFacts, LabelEvent, ReadOnlyRoleFacts and the
rest) live with the CI scripts, in later PRs.
"""

import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from types import MappingProxyType

TOOL_NAME = re.compile(r"[A-Za-z0-9_.-]{1,200}")
"""Tool and MCP names: letters, digits, ``_``, ``-`` and ``.`` only (SD-14)."""

RULE_ID = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
"""Rule names and reason codes: lower-case words joined by hyphens."""

SESSION_ID = re.compile(r"[0-9a-fA-F]{8}-(?:[0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}")
"""Claude Code session IDs: the UUID format (SD-14)."""

VARIABLE_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")

PROGRAM_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,99}")
"""A program's or a script's file name, with no folder: an allow-list names its tool so."""

MODULE_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,99}")
"""A top-level Python package or module name, as ``python -m`` takes it."""

FIRST_WORD = re.compile(r"(?:--?)?[A-Za-z0-9][A-Za-z0-9_-]{0,99}")
"""A word an allow-list lets come first: a subcommand, or a flag such as ``--help``."""

LAUNCH_FINGERPRINT = re.compile(r"[0-9a-f]{64}")
"""A verdict's launch fingerprint: a SHA-256 digest in lower-case hex (BR4.8)."""

GLOB_CHARACTERS = frozenset("*?[]{}")
MAX_PATH_LENGTH = 4096


class ModelError(ValueError):
    """A value does not have the shape its entity requires."""


class ToolType(StrEnum):
    """How the guard judges a tool call (SD-6).

    ``entities.md`` names the first three. ``other`` is any other tool, judged
    by the known-tools list, and ``unknown`` a call the guard could not classify,
    which is only ever blocked (BR5.1).
    """

    SHELL = "shell"
    FILE_EDIT = "file-edit"
    MCP = "mcp"
    OTHER = "other"
    UNKNOWN = "unknown"


class Outcome(StrEnum):
    ALLOW = "allow"
    BLOCK = "block"


class PathScope(StrEnum):
    """Where a protected path is rooted (BR1.2).

    ``absolute`` is added to the entity's two values for the tools the guard runs
    and their Homebrew folders, which SD-3 protects by absolute path.
    """

    PROJECT = "project"
    HOME = "home"
    ABSOLUTE = "absolute"


class McpSource(StrEnum):
    PROJECT = "project"
    USER = "user"
    CONNECTOR = "connector"
    PLUGIN = "plugin"


class Cloud(StrEnum):
    NONE = "none"
    AZURE = "azure"
    AWS = "aws"


class Provider(StrEnum):
    AZURE = "azure"
    AWS = "aws"
    GITHUB = "github"


class VerdictStatus(StrEnum):
    UNCHECKED = "unchecked"
    CONFIRMED = "confirmed"
    OTHER = "other"
    NONE = "none"


class CredentialProvider(StrEnum):
    AZURE = "azure"
    AWS = "aws"
    GITHUB = "github"
    KEYCHAIN = "keychain"


class SelectorKind(StrEnum):
    ENV_VAR = "env-var"
    FLAG = "flag"
    COMMAND = "command"


class CloudCli(StrEnum):
    AZ = "az"
    AWS = "aws"


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise ModelError(message)


def _require_member(kind: type[StrEnum], value: object, what: str) -> None:
    _require(isinstance(value, kind), f"{what} must be one of {[str(each) for each in kind]}")


def _require_text(value: str, what: str, *, limit: int = 1024) -> None:
    _require(isinstance(value, str), f"{what} must be text")
    _require(0 < len(value) <= limit, f"{what} must be 1 to {limit} characters")
    _require("\x00" not in value, f"{what} must not hold a NUL character")


def _require_texts(values: tuple[str, ...], what: str, *, allow_empty: bool = False) -> None:
    _require(isinstance(values, tuple), f"{what} must be a tuple")
    _require(allow_empty or len(values) > 0, f"{what} must not be empty")
    for value in values:
        _require_text(value, f"an entry of {what}")


def _require_pattern(pattern: re.Pattern[str], value: str | None, what: str) -> None:
    _require(isinstance(value, str) and pattern.fullmatch(value) is not None, f"bad {what}")


def _require_utc(moment: datetime | None, what: str) -> None:
    if moment is not None:
        _require(isinstance(moment, datetime), f"{what} must be a datetime")
        _require(moment.utcoffset() == timedelta(0), f"{what} must be in UTC")


FlagTable = Mapping[str, tuple[str, ...]]


def _frozen_mapping(values: FlagTable, what: str) -> FlagTable:
    _require(isinstance(values, Mapping), f"{what} must be a table")
    for key, entries in values.items():
        _require_text(key, f"a key of {what}")
        _require_texts(entries, f"{what}[{key}]")
    return MappingProxyType(dict(values))


# Policy value objects -------------------------------------------------------


@dataclass(frozen=True, slots=True)
class PathPattern:
    """One protected path (BR1.2). A pattern ending in ``/`` is a folder and all under it.

    ``runnable`` marks a path whose programs the agent may run by path, such as
    the Homebrew CLIs and uv's managed Pythons; any other protected path is not
    a program the agent may start. ``written_by`` lists the commands that write
    the path without naming it, as ``uv python install`` writes uv's Pythons.
    """

    pattern: str
    scope: PathScope
    case_insensitive: bool = True
    credential_store: bool = False
    runnable: bool = False
    written_by: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        _require_text(self.pattern, "a protected path")
        _require_member(PathScope, self.scope, "a protected path's scope")
        _require(not (GLOB_CHARACTERS & set(self.pattern)), "a protected path holds no glob")
        _require("\\" not in self.pattern, "a protected path holds no backslash")
        _require(type(self.runnable) is bool, "runnable must be true or false")
        _require(not (self.runnable and self.credential_store), "a credential store never runs")
        _require_texts(self.written_by, "a protected path's writers", allow_empty=True)
        for entry in self.written_by:
            _require(2 <= len(entry.split()) <= 4, "a writer is a program and 1 to 3 words")
        if self.scope is PathScope.PROJECT:
            _require(self.pattern[0] not in "/~", "a project path is relative to the root")
        elif self.scope is PathScope.HOME:
            _require(self.pattern.startswith("~/"), "a home path starts with ~/")
        else:
            _require(self.pattern.startswith("/"), "an absolute path starts with /")
        parts = self.body.split("/")
        _require(all(part not in {"", ".", ".."} for part in parts), "a path has no ., .. or //")

    @property
    def is_folder(self) -> bool:
        return self.pattern.endswith("/")

    @property
    def body(self) -> str:
        """The pattern without its ``~/`` or leading ``/`` and without a trailing ``/``."""
        text = self.pattern.rstrip("/")
        if self.scope is PathScope.HOME:
            return text[2:]
        if self.scope is PathScope.ABSOLUTE:
            return text[1:]
        return text


@dataclass(frozen=True, slots=True)
class McpToolRef:
    """One tool on the MCP allowlist (BR2.1), matched by exact names."""

    server: str
    source: McpSource
    tool: str
    purpose: str
    cloud: Cloud = Cloud.NONE

    def __post_init__(self) -> None:
        _require_pattern(TOOL_NAME, self.server, "MCP server name")
        _require_pattern(TOOL_NAME, self.tool, "MCP tool name")
        _require_member(McpSource, self.source, "an MCP tool's source")
        _require_member(Cloud, self.cloud, "an MCP tool's cloud")
        _require_text(self.purpose, "an MCP tool's purpose")


@dataclass(frozen=True, slots=True)
class VerbFamily:
    """Shell commands whose verbs are blocked (BR3.2 to BR3.5, BR3.7).

    Each blocked verb is one to three verb words, optionally followed by one
    argument condition checked on the words after the verb: ``--x`` (the flag,
    bare or with ``=value``), ``--x*`` (any word starting ``--x``), ``-x`` (a
    short flag, also inside a cluster such as ``-fu``), or ``+*`` and ``:*``
    (an operand starting with ``+`` or ``:``). The fields after
    ``dry_run_exempt`` are additions to the entity:

    - ``value_flags``: the flags whose value is the next word, skipped wherever
      they appear (BR3.2); any other flag may or may not take a value, so the
      guard reads the words both ways;
    - ``leading_operands``: per executable, operands that come before the verb,
      such as the environment name of ``tools/tf.sh lab apply``;
    - ``verb_anywhere``: a blocked verb counts as any of the first four verb
      words, as in ``func azure functionapp publish`` (BR3.7);
    - ``protected_branches``: branches a push may not name as its destination.
    """

    rule: str
    executables: tuple[str, ...]
    blocked_verbs: tuple[str, ...]
    dry_run_exempt: bool = False
    value_flags: tuple[str, ...] = ()
    leading_operands: Mapping[str, int] = MappingProxyType({})
    verb_anywhere: bool = False
    protected_branches: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        _require_pattern(RULE_ID, self.rule, "verb family rule")
        _require_texts(self.executables, "a verb family's executables")
        _require_texts(self.blocked_verbs, "a verb family's blocked verbs")
        _require_texts(self.value_flags, "a verb family's value flags", allow_empty=True)
        _require_texts(self.protected_branches, "a family's protected branches", allow_empty=True)
        _require(type(self.dry_run_exempt) is bool, "dryRunExempt must be true or false")
        _require(type(self.verb_anywhere) is bool, "verbAnywhere must be true or false")
        for entry in self.blocked_verbs:
            words = entry.split()
            verbs = words[:-1] if words[-1][0] in "-+:" else words
            _require(1 <= len(verbs) <= 3, "a blocked verb has one to three verb words")
            _require(len(words) - len(verbs) <= 1, "a blocked verb has at most one condition")
        _require(isinstance(self.leading_operands, Mapping), "leadingOperands must be a table")
        for name, count in self.leading_operands.items():
            _require(name in self.executables, "leadingOperands names an executable of the family")
            _require(type(count) is int and 0 < count <= 3, "leadingOperands are 1 to 3")
        object.__setattr__(self, "leading_operands", MappingProxyType(dict(self.leading_operands)))


@dataclass(frozen=True, slots=True)
class CommandAllowList:
    """A tool the agent may run only with a listed first word (LSD-5, BR8.2, REQ-011.4).

    Where a verb family lists what is blocked, an allow-list lists what is open,
    so a subcommand the tool gains later stays blocked until the policy names it.
    Not an entity of ``entities.md``: u3's security design adds the kind. The
    tool is named three ways, each compared ignoring case, and ``-`` and ``_``
    as the same:

    - ``scripts``: its script's file name, at any path (``labctl.py``);
    - ``modules``: its package, as ``python -m`` or ``uv run -m`` runs it, and the
      folder whose files are the tool (``sre_lab``);
    - ``programs``: a bare program name (``labctl``).

    ``allowed_first_words`` are the words that may come first after the tool's
    name, compared exactly; any other word, a flag before them, or none at all
    is blocked by the list's ``rule``.
    """

    rule: str
    allowed_first_words: tuple[str, ...]
    scripts: tuple[str, ...] = ()
    modules: tuple[str, ...] = ()
    programs: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        _require_pattern(RULE_ID, self.rule, "allow-list rule")
        _require_texts(self.allowed_first_words, "an allow-list's first words")
        for word in self.allowed_first_words:
            _require_pattern(FIRST_WORD, word, "allowed first word")
        for names, pattern, what in (
            (self.scripts, PROGRAM_NAME, "script"),
            (self.modules, MODULE_NAME, "module"),
            (self.programs, PROGRAM_NAME, "program"),
        ):
            _require_texts(names, f"an allow-list's {what}s", allow_empty=True)
            for name in names:
                _require_pattern(pattern, name, f"allow-list {what} name")
        _require(bool(self.scripts or self.modules or self.programs), "an allow-list names a tool")


@dataclass(frozen=True, slots=True)
class CloudCliReadModel:
    """The allow-reads-only model of one cloud CLI (BR3.6, BR3.8, SD-5).

    A read operation ending in ``*`` is a prefix (``list-*``). The fields after
    ``denied_even_if_read`` are additions to the entity: for ``aws``, the
    reviewed ``services`` and the global ``value_flags`` skipped before the
    service; for ``az``, the only flags ``az rest`` may carry (``rest_flags``)
    and the endpoint its URL must be on (``rest_url_prefix``).
    """

    cli: CloudCli
    read_operations: tuple[str, ...]
    read_commands: tuple[str, ...] = ()
    read_only_exceptions: tuple[str, ...] = ()
    denied_even_if_read: tuple[str, ...] = ()
    services: tuple[str, ...] = ()
    value_flags: tuple[str, ...] = ()
    rest_flags: tuple[str, ...] = ()
    rest_url_prefix: str | None = None

    def __post_init__(self) -> None:
        _require_member(CloudCli, self.cli, "a read model's CLI")
        _require_texts(self.read_operations, "a read model's read operations")
        _require_texts(self.read_commands, "a read model's read commands", allow_empty=True)
        _require_texts(self.read_only_exceptions, "a read model's exceptions", allow_empty=True)
        _require_texts(self.denied_even_if_read, "a read model's denied reads", allow_empty=True)
        _require_texts(self.services, "a read model's services", allow_empty=True)
        _require_texts(self.value_flags, "a read model's value flags", allow_empty=True)
        _require_texts(self.rest_flags, "a read model's az rest flags", allow_empty=True)
        if self.rest_url_prefix is not None:
            _require(
                isinstance(self.rest_url_prefix, str)
                and self.rest_url_prefix.startswith("https://")
                and self.rest_url_prefix.endswith("/"),
                "the az rest endpoint is an https:// URL ending in /",
            )
        if self.cli is CloudCli.AWS:
            _require(self.rest_url_prefix is None and not self.rest_flags, "az rest is az's")


@dataclass(frozen=True, slots=True)
class SecretReadRef:
    """One read that returns a secret, key or token, in both forms the guardrails use."""

    cli_commands: tuple[str, ...]
    arm_operation: str | None = None
    cli_word_pattern: str | None = None

    def __post_init__(self) -> None:
        _require_texts(self.cli_commands, "a secret read's CLI commands")
        if self.arm_operation is not None:
            _require_text(self.arm_operation, "a secret read's Azure operation")
        if self.cli_word_pattern is not None:
            _require_text(self.cli_word_pattern, "a secret read's word pattern")
            try:
                re.compile(self.cli_word_pattern)
            except re.error:
                raise ModelError("a secret read's word pattern does not compile") from None


@dataclass(frozen=True, slots=True)
class CredentialSelector:
    """One way a command can pick other credentials or another sign-in (BR4.4, BR4.6)."""

    provider: CredentialProvider
    kind: SelectorKind
    name: str
    allowed_value: str | None = None

    def __post_init__(self) -> None:
        _require_member(CredentialProvider, self.provider, "a selector's provider")
        _require_member(SelectorKind, self.kind, "a selector's kind")
        _require_text(self.name, "a selector's name")
        if self.allowed_value is not None:
            _require_text(self.allowed_value, "a selector's allowed value")


@dataclass(frozen=True, slots=True)
class ReadOnlyIdentityRef:
    """How the guard recognises one cloud's read-only identity, with no ID stored (BR4.2)."""

    cloud: Cloud
    principal_type: str | None = None
    config_dir_source: str | None = None
    principal_source: str | None = None
    profile_name: str | None = None
    role_name_prefix: str | None = None
    account_source: str | None = None

    def __post_init__(self) -> None:
        azure = (self.principal_type, self.config_dir_source, self.principal_source)
        aws = (self.profile_name, self.role_name_prefix, self.account_source)
        if self.cloud is Cloud.AZURE:
            _require(all(azure) and not any(aws), "an Azure identity sets only its three fields")
            _require(self.principal_type == "user", "the Azure read-only identity is a user")
        elif self.cloud is Cloud.AWS:
            _require(all(aws) and not any(azure), "an AWS identity sets only its three fields")
        else:
            raise ModelError("a read-only identity is for azure or aws")
        for value in (*azure, *aws):
            if value is not None:
                _require_text(value, "a read-only identity's field")


@dataclass(frozen=True, slots=True)
class AgentIdentityRef:
    """The coding agent's own GitHub machine user (BR7.1)."""

    login_source: str
    token_source: str
    token_permissions: tuple[str, ...]

    def __post_init__(self) -> None:
        _require_text(self.login_source, "the agent's login source")
        _require_pattern(VARIABLE_NAME, self.token_source, "token variable")
        _require_texts(self.token_permissions, "the agent token's permissions")


@dataclass(frozen=True, slots=True)
class GuardLimits:
    """The shell analyser's limits (SD-4); past one, a command is unparsed (BR5.2).

    Not an entity of its own in ``entities.md``: the plan puts the limits in the
    policy so that they are reviewed with it.
    """

    max_command_bytes: int = 65536
    max_nesting: int = 5
    max_word_expansions: int = 64
    max_glob_matches: int = 256

    def __post_init__(self) -> None:
        bounds = {
            "maxCommandBytes": (self.max_command_bytes, 1, 1 << 20),
            "maxNesting": (self.max_nesting, 1, 20),
            "maxWordExpansions": (self.max_word_expansions, 1, 4096),
            "maxGlobMatches": (self.max_glob_matches, 1, 100_000),
        }
        for name, (value, low, high) in bounds.items():
            _require(type(value) is int and low <= value <= high, f"{name} must be {low}..{high}")


@dataclass(frozen=True, slots=True)
class ToolTypes:
    """Which tool names the guard judges as shell, Monitor, file edit, MCP resource or known.

    The MCP resource tools (``ListMcpResourcesTool``, ``ReadMcpResourceTool``)
    reach an MCP server named in their input, so they are judged as MCP calls
    of that server against the allowlist (SD-6, REQ-003.1).
    """

    shell: tuple[str, ...]
    monitor: tuple[str, ...]
    file_edit: tuple[str, ...]
    known_tools: tuple[str, ...]
    local_only_tools: tuple[str, ...] = ()
    mcp_resource: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        groups = (self.shell, self.monitor, self.file_edit, self.known_tools, self.mcp_resource)
        for group in (*groups, self.local_only_tools):
            _require(isinstance(group, tuple), "a tool list must be a tuple")
            for name in group:
                _require_pattern(TOOL_NAME, name, "tool name")
                _require(not name.startswith("mcp__"), "MCP tools are judged by their own rule")
        _require(bool(self.shell) and bool(self.file_edit), "shell and file-edit tools are needed")
        names = [name for group in groups for name in group]
        _require(len(names) == len(set(names)), "a tool belongs to one type only")
        _require(set(self.local_only_tools) <= set(self.known_tools), "local-only tools are known")


@dataclass(frozen=True, slots=True)
class GuardPolicy:
    """The one policy file the guard reads for every tool type (aggregate root).

    It holds no secret and no tenant, subscription, object or account ID. The
    fields after ``tool_types`` belong to the command rules, the identity checks
    and the MCP allowlist; they default to empty so that a test can build a
    policy without them, but the policy file must name every one. Additions to
    the entity's attributes: ``settings_keys``, ``write_commands``, the
    read-command flag tables, ``limits``, ``tool_types``, ``remote_git_commands``
    (the git subcommands that talk to the remote, which need the GitHub verdict,
    BR4.5), ``identity_commands`` (the absolute path of the CLI each identity
    check runs, SD-7) and ``command_allow_lists`` (u3's allow-list rules, LSD-5).
    """

    policy_version: int
    guard_deadline_seconds: int
    audit_log_path: str
    guard_state_dir: str
    local_identity_file: str
    protected_paths: tuple[PathPattern, ...]
    protected_path_read_commands: tuple[str, ...]
    settings_keys: tuple[str, ...]
    write_commands: tuple[str, ...]
    read_command_value_flags: Mapping[str, tuple[str, ...]]
    read_command_denied_flags: Mapping[str, tuple[str, ...]]
    limits: GuardLimits
    tool_types: ToolTypes
    mcp_allowlist: tuple[McpToolRef, ...] = ()
    verb_families: tuple[VerbFamily, ...] = ()
    cloud_cli_read_models: tuple[CloudCliReadModel, ...] = ()
    secret_reads: tuple[SecretReadRef, ...] = ()
    aws_enabled: bool = False
    credential_selectors: tuple[CredentialSelector, ...] = ()
    allowed_cloud_variables: tuple[str, ...] = ()
    startup_files: tuple[PathPattern, ...] = ()
    read_only_identity_refs: tuple[ReadOnlyIdentityRef, ...] = ()
    agent_github_identity: AgentIdentityRef | None = None
    remote_git_commands: tuple[str, ...] = ()
    identity_commands: Mapping[Provider, str] = MappingProxyType({})
    command_allow_lists: tuple[CommandAllowList, ...] = ()

    def __post_init__(self) -> None:
        _require(type(self.policy_version) is int and self.policy_version >= 1, "bad version")
        deadline = self.guard_deadline_seconds
        _require(type(deadline) is int and 1 <= deadline < 30, "the deadline is 1 to 29 seconds")
        PathPattern(self.audit_log_path, PathScope.PROJECT)
        for path in (self.guard_state_dir, self.local_identity_file):
            _require(path.startswith(("~/", "/")), "state paths are home or absolute paths")
            PathPattern(path, PathScope.HOME if path.startswith("~") else PathScope.ABSOLUTE)
        _require(len(self.protected_paths) > 0, "the policy protects at least one path")
        patterns = [entry.pattern.casefold() for entry in self.protected_paths]
        _require(len(patterns) == len(set(patterns)), "each protected path is listed once")
        _require_texts(self.protected_path_read_commands, "protectedPathReadCommands")
        _require_texts(self.settings_keys, "settingsKeys")
        _require_texts(self.write_commands, "writeCommands")
        object.__setattr__(
            self,
            "read_command_value_flags",
            _frozen_mapping(self.read_command_value_flags, "readCommandValueFlags"),
        )
        object.__setattr__(
            self,
            "read_command_denied_flags",
            _frozen_mapping(self.read_command_denied_flags, "readCommandDeniedFlags"),
        )
        _require(type(self.aws_enabled) is bool, "awsEnabled must be true or false")
        clouds = [ref.cloud for ref in self.read_only_identity_refs]
        _require(len(clouds) == len(set(clouds)), "one read-only identity per cloud")
        rules = [family.rule for family in self.verb_families]
        _require(len(rules) == len(set(rules)), "each verb family has its own rule")
        names = [name.casefold() for family in self.verb_families for name in family.executables]
        _require(len(names) == len(set(names)), "an executable belongs to one verb family")
        _require(isinstance(self.command_allow_lists, tuple), "commandAllowLists is a tuple")
        rules += [entry.rule for entry in self.command_allow_lists]
        _require(len(rules) == len(set(rules)), "each verb family and allow-list has its own rule")
        tools = [
            name
            for entry in self.command_allow_lists
            for name in {
                each.casefold().replace("-", "_").removesuffix(".py")
                for each in (*entry.scripts, *entry.modules, *entry.programs)
            }
        ]
        _require(len(tools) == len(set(tools)), "a tool's name belongs to one allow-list")
        clis = [model.cli for model in self.cloud_cli_read_models]
        _require(len(clis) == len(set(clis)), "one read model per CLI")
        keys = [(ref.server, ref.source, ref.tool) for ref in self.mcp_allowlist]
        _require(len(keys) == len(set(keys)), "each MCP tool is listed once")
        _require_texts(self.remote_git_commands, "remoteGitCommands", allow_empty=True)
        _require_texts(self.allowed_cloud_variables, "allowedCloudVariables", allow_empty=True)
        for name in self.allowed_cloud_variables:
            _require_pattern(VARIABLE_NAME, name, "allowed cloud variable")
        for entry in self.startup_files:
            _require(entry.scope is PathScope.HOME and not entry.is_folder, "startup files")
        _require(isinstance(self.identity_commands, Mapping), "identityCommands is a table")
        for provider, path in self.identity_commands.items():
            _require_member(Provider, provider, "an identity command's provider")
            _require_text(path, "an identity command", limit=MAX_PATH_LENGTH)
            _require(path.startswith("/") and "/../" not in path, "identity commands are absolute")
        commands = MappingProxyType(dict(self.identity_commands))
        object.__setattr__(self, "identity_commands", commands)

    @property
    def credential_stores(self) -> tuple[PathPattern, ...]:
        return tuple(entry for entry in self.protected_paths if entry.credential_store)


# Shell analysis value objects ----------------------------------------------


@dataclass(frozen=True, slots=True)
class ExpandedWord:
    """One shell word after expansion, with every value the shell could give it.

    ``raw`` is the word as written. ``values`` are its expansions: variables,
    ``~``, braces, and the files a glob matched besides the pattern itself; a
    part the guard cannot know without running the command, such as a command
    substitution, shows as ``"\\x00"``. ``glob_patterns`` are the absolute
    patterns of an unquoted glob, matched against the protected paths as well
    (SD-3). ``texts`` hold the inner text of parameter expansions such as
    ``${X:-default}``, which name paths without being values. ``unresolved`` is
    true when part of the word cannot be known. Not an entity of its own;
    :class:`CommandSegment` carries it.
    """

    raw: str
    values: tuple[str, ...]
    glob_patterns: tuple[str, ...] = ()
    unresolved: bool = False
    texts: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        _require(isinstance(self.raw, str), "a word's text must be text")
        _require(isinstance(self.values, tuple), "a word's values must be a tuple")
        _require(isinstance(self.glob_patterns, tuple), "a word's patterns must be a tuple")
        _require(isinstance(self.texts, tuple), "a word's texts must be a tuple")


@dataclass(frozen=True, slots=True)
class Redirection:
    """One redirection of a segment. ``writes`` is true when it can write a file."""

    operator: str
    target: ExpandedWord | None
    writes: bool

    def __post_init__(self) -> None:
        _require_text(self.operator, "a redirection operator", limit=8)


@dataclass(frozen=True, slots=True)
class CommandSegment:
    """One simple command inside a shell call, after splitting and unwrapping (BR3.1).

    The entity's fields come first. ``global_flags``, ``verb_path`` and
    ``has_dry_run`` depend on each verb family's flag table, so the analyser
    leaves them empty and the verb rules (``rules_verbs``) read them from
    ``own_args`` instead. ``env_assignments`` names every variable the segment
    sets or unsets: ``VAR=x cmd``, ``env VAR=x``, ``env -u VAR``, a bare ``VAR=x``
    and a ``for`` loop's variable. ``write_targets`` holds what a command
    writes by its own arguments where the analyser models it (``find -delete``
    and ``-fprint``), with ``"\\x00"`` for an unknown part. ``nested`` holds the
    segments run by a ``-c`` string, an ``eval``, a heredoc fed to a shell, a
    command substitution in the segment's words, ``find -exec``, or a launcher
    (``uv run``'s program, ``python -m azure.cli``'s ``az``). The fields
    after ``nested`` are what the analyser found and the path rules read:

    - ``args``: the words after the executable, expanded, without a ``-c``
      string, an ``eval``'s words or ``-exec``'s words, which ``nested`` judges;
    - ``redirections`` and ``assignment_values``, the latter including the
      values given to the command's environment;
    - ``data_texts``: heredoc and here-string bodies that are data;
    - ``cwds``: every directory the segment can run in, and ``cwd_unknown`` when
      an earlier ``cd`` could not be resolved (SD-3);
    - ``path_changed``: PATH was set earlier in the command or for this segment;
    - ``args_from_input``: the command also gets arguments the guard cannot see,
      from ``xargs`` or ``find -exec``;
    - ``depth``: how deeply the segment is nested;
    - ``own_args``: the command's own words, without the words of the wrappers
      around it (``timeout 5``, ``nice -n 5``), which ``args`` adds at its end;
    - ``env_cleared``: the command runs with an emptied environment
      (``env -i``, ``exec -c``), so the launch command's variables are gone.
    """

    executable: str
    env_assignments: tuple[str, ...] = ()
    global_flags: tuple[str, ...] = ()
    verb_path: tuple[str, ...] = ()
    has_dry_run: bool = False
    write_targets: tuple[str, ...] = ()
    nested: tuple["CommandSegment", ...] = ()
    args: tuple[ExpandedWord, ...] = ()
    redirections: tuple[Redirection, ...] = ()
    assignment_values: tuple[ExpandedWord, ...] = ()
    data_texts: tuple[str, ...] = ()
    cwds: tuple[str, ...] = ()
    cwd_unknown: bool = False
    path_changed: bool = False
    args_from_input: bool = False
    depth: int = 0
    own_args: tuple[ExpandedWord, ...] = ()
    env_cleared: bool = False

    def __post_init__(self) -> None:
        _require(isinstance(self.executable, str), "a segment's executable must be text")
        for name in self.env_assignments:
            _require_pattern(VARIABLE_NAME, name, "variable name")
        _require(self.depth >= 0, "a segment's depth is not negative")
        _require(all(isinstance(each, CommandSegment) for each in self.nested), "bad nesting")


# Per-call entities ----------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ToolCallRequest:
    """One tool call as Claude Code hands it to the guard before it runs. Transient.

    ``cwd``, the session's working directory from the hook input, is added to
    the entity: paths are made absolute against it (SD-3).
    """

    session_id: str
    tool_name: str
    tool_type: ToolType
    cwd: str
    command: str | None = None
    target_paths: tuple[str, ...] = ()
    mcp_server: str | None = None
    mcp_server_source: str | None = None
    mcp_tool: str | None = None
    agent_id: str | None = None

    def __post_init__(self) -> None:
        _require_pattern(SESSION_ID, self.session_id, "session ID")
        _require_pattern(TOOL_NAME, self.tool_name, "tool name")
        _require_member(ToolType, self.tool_type, "a call's tool type")
        _require_text(self.cwd, "the working directory", limit=MAX_PATH_LENGTH)
        _require(self.cwd.startswith("/"), "the working directory is absolute")
        is_mcp = self.tool_type is ToolType.MCP
        _require(is_mcp == (self.mcp_server is not None), "MCP calls, and only they, name a server")
        _require(is_mcp == (self.mcp_tool is not None), "MCP calls, and only they, name a tool")
        if is_mcp:
            _require_pattern(TOOL_NAME, self.mcp_server, "MCP server name")
            _require_pattern(TOOL_NAME, self.mcp_tool, "MCP tool name")
        is_shell = self.tool_type is ToolType.SHELL
        _require(is_shell == (self.command is not None), "only shell calls hold a command")
        is_edit = self.tool_type is ToolType.FILE_EDIT
        _require(is_edit == bool(self.target_paths), "file edits, and only they, name paths")
        for path in self.target_paths:
            _require_text(path, "a target path", limit=MAX_PATH_LENGTH)
        if self.agent_id is not None:
            _require_text(self.agent_id, "the agent ID", limit=200)


@dataclass(frozen=True, slots=True)
class GuardDecision:
    """The guard's answer to one call. A block names its rule and a fixed reason."""

    outcome: Outcome
    tool_type: ToolType
    rule: str | None = None
    reason: str | None = None
    mcp_server: str | None = None
    mcp_tool: str | None = None

    def __post_init__(self) -> None:
        _require_member(Outcome, self.outcome, "a decision's outcome")
        _require_member(ToolType, self.tool_type, "a decision's tool type")
        if self.outcome is Outcome.BLOCK:
            _require_pattern(RULE_ID, self.rule, "rule")
            _require_text(self.reason or "", "a block's reason", limit=2000)
        else:
            _require(self.rule is None and self.reason is None, "an allow has no rule or reason")
        _check_mcp_names(self.tool_type, self.mcp_server, self.mcp_tool)

    @property
    def blocked(self) -> bool:
        return self.outcome is Outcome.BLOCK


@dataclass(frozen=True, slots=True)
class GuardAuditRecord:
    """One audit line per block (REQ-006). Never arguments, paths, content or identities."""

    timestamp: datetime
    tool_type: ToolType
    rule: str
    mcp_server: str | None = None
    mcp_tool: str | None = None

    def __post_init__(self) -> None:
        _require(isinstance(self.timestamp, datetime), "an audit line has a time")
        _require_utc(self.timestamp, "the audit time")
        _require_member(ToolType, self.tool_type, "an audit line's tool type")
        _require_pattern(RULE_ID, self.rule, "rule")
        _check_mcp_names(self.tool_type, self.mcp_server, self.mcp_tool)


@dataclass(frozen=True, slots=True)
class SessionIdentityVerdict:
    """The identity check's result for one session and provider (BR4.1, BR4.5).

    It holds a status, times, a reason code and the launch fingerprint, a one-way
    digest of the launch environment it was taken under; never an identity or a token.
    """

    session_id: str
    provider: Provider
    status: VerdictStatus = VerdictStatus.UNCHECKED
    checked_at: datetime | None = None
    watched_files_changed_at: datetime | None = None
    reason_code: str | None = None
    launch_fingerprint: str | None = None

    def __post_init__(self) -> None:
        _require_pattern(SESSION_ID, self.session_id, "session ID")
        _require_member(Provider, self.provider, "a verdict's provider")
        _require_member(VerdictStatus, self.status, "a verdict's status")
        settled = self.status is not VerdictStatus.UNCHECKED
        _require(settled == (self.checked_at is not None), "a settled verdict has a check time")
        _require_utc(self.checked_at, "the check time")
        _require_utc(self.watched_files_changed_at, "the watched files' time")
        if self.reason_code is not None:
            _require_pattern(RULE_ID, self.reason_code, "reason code")
        if self.launch_fingerprint is not None:
            _require_pattern(LAUNCH_FINGERPRINT, self.launch_fingerprint, "launch fingerprint")


def _check_mcp_names(tool_type: ToolType, server: str | None, tool: str | None) -> None:
    if tool_type is not ToolType.MCP:
        _require(server is None and tool is None, "only MCP calls carry MCP names")
        return
    for name in (server, tool):
        if name is not None:
            _require_pattern(TOOL_NAME, name, "MCP name")


EMPTY_MAPPING: Mapping[str, tuple[str, ...]] = MappingProxyType({})

__all__ = [
    "EMPTY_MAPPING",
    "AgentIdentityRef",
    "Cloud",
    "CloudCli",
    "CloudCliReadModel",
    "CommandAllowList",
    "CommandSegment",
    "CredentialProvider",
    "CredentialSelector",
    "ExpandedWord",
    "GuardAuditRecord",
    "GuardDecision",
    "GuardLimits",
    "GuardPolicy",
    "McpSource",
    "McpToolRef",
    "ModelError",
    "Outcome",
    "PathPattern",
    "PathScope",
    "Provider",
    "ReadOnlyIdentityRef",
    "Redirection",
    "SecretReadRef",
    "SelectorKind",
    "SessionIdentityVerdict",
    "ToolCallRequest",
    "ToolType",
    "ToolTypes",
    "VerbFamily",
    "VerdictStatus",
]
