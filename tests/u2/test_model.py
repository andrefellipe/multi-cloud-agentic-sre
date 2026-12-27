"""Tests for the guard's entities: construction, immutability and validation of each type.

The model is what every rule trusts, so each type is built once with good
values, shown to be immutable, and shown to refuse the values its entity rules
out (``entities.md``).
"""

import dataclasses
from collections.abc import Callable
from datetime import UTC, datetime, timedelta, timezone
from typing import Any

import pytest
from sre_guard.model import (
    AgentIdentityRef,
    Cloud,
    CloudCli,
    CloudCliReadModel,
    CommandSegment,
    CredentialProvider,
    CredentialSelector,
    ExpandedWord,
    GuardAuditRecord,
    GuardDecision,
    GuardLimits,
    GuardPolicy,
    McpSource,
    McpToolRef,
    ModelError,
    Outcome,
    PathPattern,
    PathScope,
    Provider,
    ReadOnlyIdentityRef,
    Redirection,
    SecretReadRef,
    SelectorKind,
    SessionIdentityVerdict,
    ToolCallRequest,
    ToolType,
    ToolTypes,
    VerbFamily,
    VerdictStatus,
)

from tests.u2.support import SESSION

NOW = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)


def tool_types(**changes: Any) -> ToolTypes:
    values: dict[str, Any] = {
        "shell": ("Bash",),
        "monitor": ("Monitor",),
        "file_edit": ("Write", "Edit"),
        "known_tools": ("Read", "Agent"),
        "local_only_tools": ("Agent",),
    }
    values.update(changes)
    return ToolTypes(**values)


def policy(**changes: Any) -> GuardPolicy:
    values: dict[str, Any] = {
        "policy_version": 1,
        "guard_deadline_seconds": 10,
        "audit_log_path": "docs/evidence/hook-audit.jsonl",
        "guard_state_dir": "~/Library/Caches/sre-lab-guard/",
        "local_identity_file": "~/.config/sre-lab-guard/identity.toml",
        "protected_paths": (
            PathPattern(".github/", PathScope.PROJECT),
            PathPattern("~/.azure/", PathScope.HOME, credential_store=True),
        ),
        "protected_path_read_commands": ("cat", "git diff"),
        "settings_keys": ("disableAllHooks",),
        "write_commands": ("cp", "rm"),
        "read_command_value_flags": {"git": ("-C",)},
        "read_command_denied_flags": {"git": ("-c",)},
        "limits": GuardLimits(),
        "tool_types": tool_types(),
    }
    values.update(changes)
    return GuardPolicy(**values)


def request(**changes: Any) -> ToolCallRequest:
    values: dict[str, Any] = {
        "session_id": SESSION,
        "tool_name": "Bash",
        "tool_type": ToolType.SHELL,
        "cwd": "/home/example/project",
        "command": "ls",
    }
    values.update(changes)
    return ToolCallRequest(**values)


# Each entry builds one valid instance of a type.
BUILDERS: dict[str, Callable[[], object]] = {
    "PathPattern": lambda: PathPattern("tools/ci/", PathScope.PROJECT),
    "McpToolRef": lambda: McpToolRef("context7", McpSource.PROJECT, "query-docs", "library docs"),
    "VerbFamily": lambda: VerbFamily("kubectl-write", ("kubectl",), ("apply", "delete")),
    "CloudCliReadModel": lambda: CloudCliReadModel(CloudCli.AZ, ("show", "list")),
    "SecretReadRef": lambda: SecretReadRef(("keyvault secret show",), "Microsoft.Example/read"),
    "CredentialSelector": lambda: CredentialSelector(
        CredentialProvider.AZURE, SelectorKind.ENV_VAR, "AZURE_CONFIG_DIR"
    ),
    "ReadOnlyIdentityRef": lambda: ReadOnlyIdentityRef(
        Cloud.AZURE,
        principal_type="user",
        config_dir_source="local identity file",
        principal_source="local identity file",
    ),
    "AgentIdentityRef": lambda: AgentIdentityRef(
        "local identity file", "GH_TOKEN", ("contents:write", "pull_requests:write")
    ),
    "GuardLimits": GuardLimits,
    "ToolTypes": tool_types,
    "GuardPolicy": policy,
    "ExpandedWord": lambda: ExpandedWord("$HOME", ("/home/example",)),
    "Redirection": lambda: Redirection(">", ExpandedWord("out", ("out",)), writes=True),
    "CommandSegment": lambda: CommandSegment("cat", args=(ExpandedWord("a", ("a",)),)),
    "ToolCallRequest": request,
    "GuardDecision": lambda: GuardDecision(Outcome.ALLOW, ToolType.SHELL),
    "GuardAuditRecord": lambda: GuardAuditRecord(NOW, ToolType.FILE_EDIT, "protected-path"),
    "SessionIdentityVerdict": lambda: SessionIdentityVerdict(SESSION, Provider.AZURE),
}


@pytest.mark.parametrize("name", sorted(BUILDERS))
def test_req_005_every_type_builds_and_is_immutable(name: str) -> None:
    """Each entity builds from good values and refuses a change afterwards."""
    value = BUILDERS[name]()
    assert dataclasses.is_dataclass(value)
    first = dataclasses.fields(value)[0].name
    with pytest.raises(dataclasses.FrozenInstanceError):
        setattr(value, first, getattr(value, first))


# PathPattern ----------------------------------------------------------------


def test_path_pattern_folder_and_body() -> None:
    """A trailing slash makes a folder; the body drops the root marker (REQ-001.1)."""
    folder = PathPattern("~/.config/gh/", PathScope.HOME, credential_store=True)
    one_file = PathPattern("/opt/homebrew/bin/uv", PathScope.ABSOLUTE)
    project = PathPattern(".mcp.json", PathScope.PROJECT)
    assert folder.is_folder
    assert folder.body == ".config/gh"
    assert not one_file.is_folder
    assert one_file.body == "opt/homebrew/bin/uv"
    assert project.body == ".mcp.json"
    assert folder.case_insensitive


@pytest.mark.parametrize(
    ("pattern", "scope"),
    [
        ("", PathScope.PROJECT),
        ("/abs/path", PathScope.PROJECT),
        ("~/x", PathScope.PROJECT),
        (".github/*.yml", PathScope.PROJECT),
        ("tools\\ci", PathScope.PROJECT),
        ("a/../b", PathScope.PROJECT),
        ("a//b", PathScope.PROJECT),
        ("./a", PathScope.PROJECT),
        (".config/gh/", PathScope.HOME),
        ("~/", PathScope.HOME),
        ("relative/bin", PathScope.ABSOLUTE),
        ("/", PathScope.ABSOLUTE),
        ("a\x00b", PathScope.PROJECT),
        ("x", "project"),
    ],
)
def test_path_pattern_rejects_bad_patterns(pattern: str, scope: PathScope) -> None:
    """A protected path is rooted by its scope and holds no glob, dot step or NUL (REQ-001.1)."""
    with pytest.raises(ModelError):
        PathPattern(pattern, scope)


def test_req_002_1_path_pattern_runnable_and_writers() -> None:
    """A path is not runnable and has no writers unless its entry says so (REQ-002.1)."""
    plain = PathPattern("tools/ci/", PathScope.PROJECT)
    assert plain.runnable is False
    assert plain.written_by == ()
    tool = PathPattern(
        "~/.cache/example/", PathScope.HOME, runnable=True, written_by=("example cache clean",)
    )
    assert tool.runnable
    assert tool.written_by == ("example cache clean",)


@pytest.mark.parametrize(
    "changes",
    [
        {"runnable": "yes"},
        {"runnable": 1},
        {"runnable": True, "credential_store": True},
        {"written_by": ["example clean"]},
        {"written_by": ("example",)},
        {"written_by": ("example a b c d",)},
        {"written_by": ("",)},
    ],
)
def test_req_002_1_path_pattern_rejects_bad_runnable_or_writers(changes: dict[str, Any]) -> None:
    """runnable is a bool and never on a credential store; a writer is a program and one to
    three words (REQ-002.1)."""
    with pytest.raises(ModelError):
        PathPattern("~/.example/", PathScope.HOME, **changes)


# MCP, verb families, read models and secret reads ------------------------------


@pytest.mark.parametrize(
    "changes",
    [
        {"server": "bad name"},
        {"tool": ""},
        {"source": "elsewhere"},
        {"cloud": "gcp"},
        {"purpose": ""},
    ],
)
def test_req_004_mcp_tool_ref_rejects_bad_values(changes: dict[str, Any]) -> None:
    values: dict[str, Any] = {
        "server": "context7",
        "source": McpSource.PROJECT,
        "tool": "query-docs",
        "purpose": "library docs",
    }
    values.update(changes)
    with pytest.raises(ModelError):
        McpToolRef(**values)


def test_req_010_verb_family_and_read_model_reject_empty_lists() -> None:
    with pytest.raises(ModelError):
        VerbFamily("Bad Rule", ("kubectl",), ("apply",))
    with pytest.raises(ModelError):
        VerbFamily("kubectl-write", (), ("apply",))
    with pytest.raises(ModelError):
        VerbFamily("kubectl-write", ("kubectl",), [])  # type: ignore[arg-type]
    with pytest.raises(ModelError):
        CloudCliReadModel(CloudCli.AZ, ())
    with pytest.raises(ModelError):
        CloudCliReadModel("gcloud", ("list",))  # type: ignore[arg-type]


def test_req_012_secret_read_and_selector_reject_bad_values() -> None:
    with pytest.raises(ModelError):
        SecretReadRef(())
    with pytest.raises(ModelError):
        SecretReadRef(("keyvault secret show",), cli_word_pattern="")
    with pytest.raises(ModelError):
        CredentialSelector(CredentialProvider.AWS, "header", "AWS_PROFILE")  # type: ignore[arg-type]
    with pytest.raises(ModelError):
        CredentialSelector(CredentialProvider.AWS, SelectorKind.ENV_VAR, "AWS_PROFILE", "")
    selector = CredentialSelector(
        CredentialProvider.AWS, SelectorKind.FLAG, "--profile", "example-read-only"
    )
    assert selector.allowed_value == "example-read-only"


# Identities -------------------------------------------------------------------


def test_req_012_read_only_identity_ref_takes_only_its_clouds_fields() -> None:
    aws = ReadOnlyIdentityRef(
        Cloud.AWS,
        profile_name="example-ro",
        role_name_prefix="example-role",
        account_source="local identity file",
    )
    assert aws.principal_type is None
    with pytest.raises(ModelError):
        ReadOnlyIdentityRef(Cloud.AZURE, principal_type="user")
    with pytest.raises(ModelError):
        ReadOnlyIdentityRef(
            Cloud.AZURE,
            principal_type="servicePrincipal",
            config_dir_source="file",
            principal_source="file",
        )
    with pytest.raises(ModelError):
        ReadOnlyIdentityRef(
            Cloud.AWS,
            profile_name="example-ro",
            role_name_prefix="example-role",
            account_source="file",
            principal_type="user",
        )
    with pytest.raises(ModelError):
        ReadOnlyIdentityRef(Cloud.NONE)


def test_req_012_agent_identity_ref_names_a_variable_not_a_token() -> None:
    with pytest.raises(ModelError):
        AgentIdentityRef("file", "not a variable name", ("contents:write",))
    with pytest.raises(ModelError):
        AgentIdentityRef("file", "GH_TOKEN", ())


# Limits and tool types --------------------------------------------------------


@pytest.mark.parametrize(
    "changes",
    [
        {"max_command_bytes": 0},
        {"max_command_bytes": 2 << 20},
        {"max_nesting": 21},
        {"max_nesting": True},
        {"max_word_expansions": "64"},
        {"max_glob_matches": 0},
    ],
)
def test_guard_limits_are_bounded_integers(changes: dict[str, Any]) -> None:
    """The analyser's limits stay finite, so they bound the parse time (BR5.2, REQ-005.3)."""
    with pytest.raises(ModelError):
        GuardLimits(**changes)


@pytest.mark.parametrize(
    "changes",
    [
        {"shell": ()},
        {"file_edit": ()},
        {"known_tools": ("Read", "Bash")},
        {"known_tools": ("mcp__context7__query-docs",)},
        {"known_tools": ("bad name",)},
        {"local_only_tools": ("Skill",)},
        {"known_tools": ["Read"]},
        {"mcp_resource": ("Read",)},
        {"mcp_resource": ("mcp__context7__query-docs",)},
        {"mcp_resource": ["ReadMcpResourceTool"]},
    ],
)
def test_tool_types_reject_overlaps_and_mcp_names(changes: dict[str, Any]) -> None:
    """A tool belongs to one type, and MCP tools never sit on the known-tools list (REQ-005.1)."""
    with pytest.raises(ModelError):
        tool_types(**changes)


# GuardPolicy ------------------------------------------------------------------


def test_guard_policy_defaults_and_credential_stores() -> None:
    """A policy built without the command-rule fields leaves them empty (REQ-004.1)."""
    built = policy()
    assert built.mcp_allowlist == ()
    assert built.aws_enabled is False
    assert [entry.pattern for entry in built.credential_stores] == ["~/.azure/"]
    with pytest.raises(TypeError):
        built.read_command_value_flags["git"] = ()  # type: ignore[index]


@pytest.mark.parametrize(
    "changes",
    [
        {"policy_version": 0},
        {"policy_version": True},
        {"guard_deadline_seconds": 0},
        {"guard_deadline_seconds": 30},
        {"audit_log_path": "/var/log/audit.jsonl"},
        {"guard_state_dir": "relative/state/"},
        {"local_identity_file": "~/../escape.toml"},
        {"protected_paths": ()},
        {
            "protected_paths": (
                PathPattern(".github/", PathScope.PROJECT),
                PathPattern(".GitHub/", PathScope.PROJECT),
            )
        },
        {"protected_path_read_commands": ()},
        {"settings_keys": ("",)},
        {"write_commands": ()},
        {"read_command_value_flags": {"git": ()}},
        {"read_command_denied_flags": ["git"]},
        {"aws_enabled": "no"},
        {
            "read_only_identity_refs": (
                BUILDERS["ReadOnlyIdentityRef"](),
                BUILDERS["ReadOnlyIdentityRef"](),
            )
        },
    ],
)
def test_guard_policy_rejects_bad_values(changes: dict[str, Any]) -> None:
    """A policy out of shape never loads, so the guard blocks instead (BR5.1, REQ-005.1)."""
    with pytest.raises(ModelError):
        policy(**changes)


# Shell analysis values --------------------------------------------------------


def test_req_002_command_segment_holds_nested_segments() -> None:
    inner = CommandSegment("rm", depth=1)
    outer = CommandSegment("bash", nested=(inner,), env_assignments=("PATH",))
    assert outer.nested[0].executable == "rm"
    with pytest.raises(ModelError):
        CommandSegment("bash", env_assignments=("1BAD",))
    with pytest.raises(ModelError):
        CommandSegment("bash", depth=-1)
    with pytest.raises(ModelError):
        CommandSegment("bash", nested=("rm",))  # type: ignore[arg-type]
    with pytest.raises(ModelError):
        Redirection("", None, writes=False)
    with pytest.raises(ModelError):
        ExpandedWord("x", ["x"])  # type: ignore[arg-type]


# ToolCallRequest -------------------------------------------------------------


def test_req_005_tool_call_request_builds_each_kind() -> None:
    edit = request(
        tool_name="Write",
        tool_type=ToolType.FILE_EDIT,
        command=None,
        target_paths=("/home/example/project/a.txt",),
    )
    mcp = request(
        tool_name="mcp__context7__query-docs",
        tool_type=ToolType.MCP,
        command=None,
        mcp_server="context7",
        mcp_tool="query-docs",
    )
    other = request(tool_name="Read", tool_type=ToolType.OTHER, command=None, agent_id="a1")
    assert edit.target_paths == ("/home/example/project/a.txt",)
    assert mcp.mcp_server == "context7"
    assert other.agent_id == "a1"


@pytest.mark.parametrize(
    "changes",
    [
        {"session_id": "abc123"},
        {"session_id": "00000000-0000-4000-8000-00000000000g"},
        {"tool_name": "Bash; rm"},
        {"tool_name": ""},
        {"tool_type": "shell"},
        {"cwd": "relative/dir"},
        {"cwd": ""},
        {"command": None},
        {"tool_type": ToolType.OTHER},
        {"target_paths": ("/x",)},
        {"tool_type": ToolType.MCP, "command": None, "mcp_server": "context7"},
        {"tool_type": ToolType.MCP, "command": None, "mcp_server": "a b", "mcp_tool": "t"},
        {"tool_type": ToolType.FILE_EDIT, "command": None},
        {"tool_type": ToolType.FILE_EDIT, "command": None, "target_paths": ("",)},
        {"agent_id": ""},
    ],
)
def test_tool_call_request_rejects_bad_input(changes: dict[str, Any]) -> None:
    """The hook input is checked before any rule reads it (SD-14, REQ-005.1)."""
    with pytest.raises(ModelError):
        request(**changes)


# Decisions and audit records ---------------------------------------------------


def test_guard_decision_block_needs_rule_and_reason() -> None:
    """A block names its rule and a fixed reason; an allow names neither (REQ-001.1)."""
    block = GuardDecision(Outcome.BLOCK, ToolType.SHELL, "protected-path-shell", "fixed reason")
    assert block.blocked
    assert not GuardDecision(Outcome.ALLOW, ToolType.OTHER).blocked
    with pytest.raises(ModelError):
        GuardDecision(Outcome.BLOCK, ToolType.SHELL, "protected-path-shell")
    with pytest.raises(ModelError):
        GuardDecision(Outcome.BLOCK, ToolType.SHELL, "Not A Rule", "reason")
    with pytest.raises(ModelError):
        GuardDecision(Outcome.ALLOW, ToolType.SHELL, rule="protected-path")
    with pytest.raises(ModelError):
        GuardDecision(Outcome.ALLOW, ToolType.SHELL, mcp_server="context7")
    with pytest.raises(ModelError):
        GuardDecision("deny", ToolType.SHELL)  # type: ignore[arg-type]


def test_guard_audit_record_holds_no_more_than_its_fields() -> None:
    """The audit line's entity has a time, a tool type, a rule and MCP names only (REQ-006.1)."""
    names = [field.name for field in dataclasses.fields(GuardAuditRecord)]
    assert names == ["timestamp", "tool_type", "rule", "mcp_server", "mcp_tool"]
    record = GuardAuditRecord(NOW, ToolType.MCP, "mcp-not-allowlisted", "context7", "query-docs")
    assert record.mcp_tool == "query-docs"


@pytest.mark.parametrize(
    "values",
    [
        ("2026-01-01T12:00:00Z", ToolType.SHELL, "guard-input"),
        (datetime(2026, 1, 1, 12, 0), ToolType.SHELL, "guard-input"),
        (NOW.astimezone(timezone(timedelta(hours=2))), ToolType.SHELL, "guard-input"),
        (NOW, "shell", "guard-input"),
        (NOW, ToolType.SHELL, "Guard Input"),
        (NOW, ToolType.SHELL, "guard-input", "context7", None),
        (NOW, ToolType.MCP, "mcp-not-allowlisted", "bad server", "t"),
    ],
)
def test_guard_audit_record_rejects_bad_values(values: tuple[Any, ...]) -> None:
    """Audit lines are UTC, with a known tool type, and MCP names on MCP calls (REQ-006.1)."""
    with pytest.raises(ModelError):
        GuardAuditRecord(*values)


def test_req_012_session_identity_verdict_settles_with_a_check_time() -> None:
    verdict = SessionIdentityVerdict(
        SESSION, Provider.GITHUB, VerdictStatus.CONFIRMED, checked_at=NOW, reason_code="ok"
    )
    assert verdict.status is VerdictStatus.CONFIRMED
    with pytest.raises(ModelError):
        SessionIdentityVerdict(SESSION, Provider.AZURE, VerdictStatus.CONFIRMED)
    with pytest.raises(ModelError):
        SessionIdentityVerdict(SESSION, Provider.AZURE, checked_at=NOW)
    with pytest.raises(ModelError):
        SessionIdentityVerdict(SESSION, Provider.AZURE, reason_code="Not Valid")
    with pytest.raises(ModelError):
        SessionIdentityVerdict("abc123", Provider.AZURE)
    with pytest.raises(ModelError):
        SessionIdentityVerdict(SESSION, "gitlab")  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "fingerprint",
    ["", "ab" * 31, "ab" * 33, "AB" * 32, "made-up-token-value", "g" * 64, 7],
    ids=["empty", "short", "long", "capitals", "a-value", "not-hex", "not-text"],
)
def test_req_012_1_verdict_launch_fingerprint_is_a_digest(fingerprint: object) -> None:
    """A verdict keeps only a SHA-256 digest of the launch environment (BR4.8, REQ-012.1)."""
    kept = SessionIdentityVerdict(
        SESSION, Provider.GITHUB, VerdictStatus.CONFIRMED, NOW, launch_fingerprint="ab" * 32
    )
    assert kept.launch_fingerprint == "ab" * 32
    with pytest.raises(ModelError, match="launch fingerprint"):
        SessionIdentityVerdict(
            SESSION,
            Provider.GITHUB,
            VerdictStatus.CONFIRMED,
            NOW,
            launch_fingerprint=fingerprint,  # type: ignore[arg-type]
        )
