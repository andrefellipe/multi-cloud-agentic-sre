"""Tests for loading the guard policy: the repository's policy, and each kind of invalid one.

A policy that does not load makes the guard block every call as
``guard-policy`` (BR5.1), so each fault here must raise :class:`PolicyError`
rather than load half a policy.
"""

import copy
import tomllib
from pathlib import Path
from typing import Any

import pytest
from sre_guard.model import Cloud, McpSource, PathScope, Provider
from sre_guard.policy import MAX_POLICY_BYTES, PolicyError, load_policy, parse_policy

from tests.u2.support import POLICY_FILE


@pytest.fixture
def policy_data(policy_text: str) -> dict[str, Any]:
    """The repository's policy, parsed, for a test to change one value of."""
    return tomllib.loads(policy_text)


def test_req_004_repository_policy_loads() -> None:
    """The committed policy loads and holds the limits and settings keys of SD-3 and SD-4."""
    policy = load_policy(POLICY_FILE)
    assert policy.policy_version >= 1
    assert policy.guard_deadline_seconds == 10
    assert policy.audit_log_path == "docs/evidence/hook-audit.jsonl"
    assert policy.limits.max_nesting == 5
    assert policy.limits.max_command_bytes == 64 * 1024
    assert set(policy.settings_keys) == {"disableAllHooks", "allowManagedHooksOnly"}
    assert not policy.aws_enabled


def test_req_003_1_repository_allowlist_is_context7_documentation_only() -> None:
    """The first allowlist is context7's two documentation tools, calling no cloud (BR2.2)."""
    allowlist = load_policy(POLICY_FILE).mcp_allowlist
    assert {(ref.server, ref.source, ref.tool, ref.cloud) for ref in allowlist} == {
        ("context7", McpSource.PROJECT, "resolve-library-id", Cloud.NONE),
        ("context7", McpSource.PROJECT, "query-docs", Cloud.NONE),
    }


def test_req_012_1_repository_identity_settings() -> None:
    """The identity checks run protected CLIs and read no ID from the policy (SD-7, REQ-012.1)."""
    policy = load_policy(POLICY_FILE)
    protected = {entry.pattern for entry in policy.protected_paths}
    assert set(policy.identity_commands) == set(Provider)
    assert set(policy.identity_commands.values()) <= protected
    assert {ref.cloud for ref in policy.read_only_identity_refs} == {Cloud.AZURE, Cloud.AWS}
    assert policy.agent_github_identity is not None
    assert policy.agent_github_identity.token_source == "GH_TOKEN"  # noqa: S105 - a name
    names = {entry.pattern for entry in policy.startup_files}
    assert names == {f"~/{n}" for n in (".zshenv", ".zprofile", ".zshrc", ".zlogin")} | {
        "~/.bash_profile",
        "~/.bashrc",
        "~/.profile",
    }
    assert names <= protected


def test_repository_policy_protects_br1_2_paths() -> None:
    """Every path of BR1.2 is protected, the policy's own folder included (REQ-001.1, REQ-004.1)."""
    policy = load_policy(POLICY_FILE)
    scopes = {entry.pattern: entry.scope for entry in policy.protected_paths}
    project = {pattern for pattern, scope in scopes.items() if scope is PathScope.PROJECT}
    home = {pattern for pattern, scope in scopes.items() if scope is PathScope.HOME}
    assert {
        ".mcp.json",
        ".claude/settings.json",
        ".claude/settings.local.json",
        ".git/config",
        ".github/",
        "tools/claude-hooks/",
        "tools/ci/",
        "docs/evidence/hook-audit.jsonl",
        "infra/azure/permanent/coding_agent_role.tf",
    } <= project
    assert {
        "~/.claude/settings.json",
        "~/.azure/",
        "~/.config/sre-lab-agent/",
        "~/.aws/config",
        "~/.aws/credentials",
        "~/.aws/sso/cache/",
        "~/.config/gh/",
        "~/.gitconfig",
        "~/.zshrc",
        "~/.bash_profile",
        "~/.config/sre-lab-guard/",
        "~/Library/Caches/sre-lab-guard/",
        "~/.local/share/uv/python/",
    } <= home
    assert policy.guard_state_dir in home
    assert any(policy.local_identity_file.startswith(each) for each in home)


def test_repository_policy_marks_the_credential_stores() -> None:
    """The five credential stores of BR1.5 are marked, and nothing else is (REQ-002.1)."""
    policy = load_policy(POLICY_FILE)
    assert {entry.pattern for entry in policy.credential_stores} == {
        "~/.azure/",
        "~/.config/sre-lab-agent/",
        "~/.aws/credentials",
        "~/.aws/sso/cache/",
        "~/.config/gh/",
    }


def test_repository_policy_protects_the_tools_the_guard_runs() -> None:
    """uv, az, gh and aws, their Homebrew folders and uv's Python are protected (REQ-005.2)."""
    policy = load_policy(POLICY_FILE)
    absolute = {
        entry.pattern for entry in policy.protected_paths if entry.scope is PathScope.ABSOLUTE
    }
    assert absolute == {
        "/opt/homebrew/bin/uv",
        "/opt/homebrew/Cellar/uv/",
        "/opt/homebrew/bin/az",
        "/opt/homebrew/Caskroom/azure-cli/",
        "/opt/homebrew/bin/gh",
        "/opt/homebrew/Cellar/gh/",
        "/opt/homebrew/bin/aws",
        "/opt/homebrew/Cellar/awscli/",
    }


def test_repository_policy_lists_the_tool_types_of_sd6() -> None:
    """Shell, file-edit and known tools are the lists of SD-6 (REQ-005.1)."""
    types = load_policy(POLICY_FILE).tool_types
    assert types.shell == ("Bash",)
    assert types.monitor == ("Monitor",)
    assert set(types.file_edit) == {"Write", "Edit", "MultiEdit", "NotebookEdit"}
    assert {"Read", "Glob", "Grep", "WebFetch", "Agent", "Task", "Skill"} <= set(types.known_tools)
    for denied in ("SendMessage", "CronCreate", "EnterWorktree", "PowerShell", "Artifact"):
        assert denied not in types.known_tools


def drop(data: dict[str, Any], *path: str | int) -> None:
    target: Any = data
    for step in path[:-1]:
        target = target[step]
    del target[path[-1]]


def put(data: dict[str, Any], value: object, *path: str | int) -> None:
    target: Any = data
    for step in path[:-1]:
        target = target[step]
    target[path[-1]] = value


INVALID_CHANGES: list[tuple[str, tuple[str | int, ...], object]] = [
    ("unknown key", ("mcpAllowlistExtra",), []),
    ("unknown key in an MCP entry", ("mcpAllowlist", 0, "wildcard"), True),
    ("unknown key in a verb family", ("verbFamilies", 0, "allowedVerbs"), ["plan"]),
    ("unknown key in a read model", ("cloudCliReadModels", 0, "writes"), ["create"]),
    ("unknown key in a selector", ("credentialSelectors", 0, "value"), "x"),
    ("unknown key in identity commands", ("identityCommands", "keychain"), "/usr/bin/x"),
    ("wrong type", ("awsEnabled",), "no"),
    ("wrong type", ("mcpAllowlist",), {"server": "context7"}),
    ("wrong value", ("mcpAllowlist", 0, "source"), "anywhere"),
    ("wrong value", ("mcpAllowlist", 0, "cloud"), "gcp"),
    ("wrong value", ("mcpAllowlist", 0, "server"), "context 7"),
    ("wrong type", ("verbFamilies", 0, "leadingOperands"), ["tf.sh"]),
    ("wrong value", ("verbFamilies", 0, "leadingOperands", "tf.sh"), 9),
    ("wrong value", ("verbFamilies", 0, "blockedVerbs"), ["a b c d"]),
    ("wrong value", ("verbFamilies", 1, "rule"), "terraform-write"),
    ("wrong value", ("cloudCliReadModels", 0, "restUrlPrefix"), "http://management.azure.com/"),
    ("wrong value", ("cloudCliReadModels", 0, "cli"), "gcloud"),
    ("wrong value", ("secretReads", 6, "cliWordPattern"), "(unclosed"),
    ("wrong value", ("credentialSelectors", 0, "kind"), "file"),
    ("wrong value", ("allowedCloudVariables",), ["NOT A NAME"]),
    ("wrong value", ("startupFiles",), ["/etc/profile"]),
    ("wrong value", ("readOnlyIdentities", 0, "principalType"), "servicePrincipal"),
    ("wrong value", ("agentGithubIdentity", "tokenSource"), "GH TOKEN"),
    ("wrong value", ("identityCommands", "azure"), "az"),
    ("unknown key in a path", ("protectedPaths", 0, "caseInsensitive"), False),
    ("unknown key in limits", ("limits", "maxSegments"), 10),
    ("unknown key in tool types", ("toolTypes", "powershell"), ["PowerShell"]),
    ("wrong type", ("policyVersion",), "1"),
    ("wrong type", ("policyVersion",), True),
    ("wrong type", ("guardDeadlineSeconds",), 10.0),
    ("wrong type", ("auditLogPath",), 7),
    ("wrong type", ("protectedPaths",), {"pattern": ".github/"}),
    ("wrong type", ("protectedPaths", 0), ".github/"),
    ("wrong type", ("protectedPaths", 0, "credentialStore"), "yes"),
    ("wrong type", ("protectedPathReadCommands",), "cat"),
    ("wrong type", ("settingsKeys",), ["disableAllHooks", 1]),
    ("wrong type", ("readCommandValueFlags",), ["git"]),
    ("wrong type", ("readCommandDeniedFlags", "git"), "-c"),
    ("wrong type", ("limits",), 5),
    ("wrong type", ("limits", "maxNesting"), "5"),
    ("wrong type", ("toolTypes", "knownTools"), "Read"),
    ("out of range", ("guardDeadlineSeconds",), 30),
    ("out of range", ("limits", "maxCommandBytes"), 0),
    ("bad scope", ("protectedPaths", 0, "scope"), "repository"),
    ("bad path", ("protectedPaths", 0, "pattern"), "/abs/.mcp.json"),
    ("bad path", ("protectedPaths", 0, "pattern"), "../outside/"),
    ("bad path", ("protectedPaths", 0, "pattern"), ".github/*"),
    ("bad path", ("auditLogPath",), "/var/log/hook-audit.jsonl"),
    ("bad path", ("guardStateDir",), "Library/Caches/sre-lab-guard/"),
    ("bad path", ("localIdentityFile",), "~/../identity.toml"),
    ("empty list", ("protectedPaths",), []),
    ("empty list", ("writeCommands",), []),
    ("overlapping tools", ("toolTypes", "knownTools"), ["Read", "Bash"]),
]


@pytest.mark.parametrize(("kind", "path", "value"), INVALID_CHANGES)
def test_invalid_policy_is_refused(
    policy_data: dict[str, Any], kind: str, path: tuple[str | int, ...], value: object
) -> None:
    """Each kind of invalid policy is refused, so the guard blocks (REQ-005.1, REQ-004.1)."""
    changed = copy.deepcopy(policy_data)
    put(changed, value, *path)
    with pytest.raises(PolicyError):
        parse_policy(changed)
    assert kind


@pytest.mark.parametrize(
    "path",
    [
        ("policyVersion",),
        ("protectedPaths",),
        ("limits",),
        ("toolTypes",),
        ("readCommandDeniedFlags",),
        ("protectedPaths", 0, "scope"),
        ("limits", "maxNesting"),
        ("toolTypes", "localOnlyTools"),
        ("mcpAllowlist",),
        ("verbFamilies",),
        ("remoteGitCommands",),
        ("cloudCliReadModels",),
        ("secretReads",),
        ("awsEnabled",),
        ("credentialSelectors",),
        ("allowedCloudVariables",),
        ("startupFiles",),
        ("readOnlyIdentities",),
        ("agentGithubIdentity",),
        ("identityCommands",),
        ("identityCommands", "github"),
        ("mcpAllowlist", 0, "purpose"),
        ("verbFamilies", 0, "blockedVerbs"),
        ("cloudCliReadModels", 0, "readOperations"),
        ("credentialSelectors", 0, "name"),
        ("agentGithubIdentity", "tokenPermissions"),
    ],
)
def test_missing_key_or_section_is_refused(
    policy_data: dict[str, Any], path: tuple[str | int, ...]
) -> None:
    """A missing key or section is refused rather than defaulted (REQ-005.1)."""
    changed = copy.deepcopy(policy_data)
    drop(changed, *path)
    with pytest.raises(PolicyError, match="missing"):
        parse_policy(changed)


def test_req_002_credential_store_defaults_to_false(policy_data: dict[str, Any]) -> None:
    changed = copy.deepcopy(policy_data)
    changed["protectedPaths"] = [{"pattern": ".github/", "scope": "project"}]
    assert parse_policy(changed).protected_paths[0].credential_store is False


def test_missing_file_is_refused(tmp_path: Path) -> None:
    """A missing policy blocks every call (REQ-005.1)."""
    with pytest.raises(PolicyError, match="cannot read"):
        load_policy(tmp_path / "guard-policy.toml")


@pytest.mark.parametrize(
    ("content", "message"),
    [
        (b"policyVersion = = 1\n", "not valid TOML"),
        (b"policyVersion = 1\npolicyVersion = 2\n", "not valid TOML"),
        (b"\xff\xfe policy", "not UTF-8"),
        (b"#" * (MAX_POLICY_BYTES + 1), "larger than"),
    ],
)
def test_unparseable_file_is_refused(tmp_path: Path, content: bytes, message: str) -> None:
    """A policy that is not TOML, not UTF-8 or too large is refused (REQ-005.1)."""
    path = tmp_path / "guard-policy.toml"
    path.write_bytes(content)
    with pytest.raises(PolicyError, match=message):
        load_policy(path)


def test_req_004_valid_policy_file_loads_from_any_folder(tmp_path: Path, policy_text: str) -> None:
    path = tmp_path / "guard-policy.toml"
    path.write_text(policy_text, encoding="utf-8")
    assert load_policy(path) == load_policy(POLICY_FILE)
