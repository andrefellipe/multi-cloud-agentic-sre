"""Loads and checks the guard policy, ``guard-policy.toml`` (GC2, REQ-004.1).

The policy is read with ``tomllib`` on every call. Anything out of shape stops
the load with :class:`PolicyError`, and the guard then blocks the call as
``guard-policy`` (BR5.1): an unknown key, a missing key or section, a value of
the wrong type, a path that its scope does not allow, or a file too large to be
the policy. The error names the key, never a value from the hook input.

Every top-level key is required, those of the command rules, the allow-list
rules, the identity checks and the MCP allowlist included, so a policy that
leaves one out is refused rather than read with an empty list.
"""

import tomllib
from collections.abc import Mapping
from enum import StrEnum
from pathlib import Path
from typing import Any

from sre_guard.model import (
    AgentIdentityRef,
    Cloud,
    CloudCli,
    CloudCliReadModel,
    CommandAllowList,
    CredentialProvider,
    CredentialSelector,
    GuardLimits,
    GuardPolicy,
    McpSource,
    McpToolRef,
    ModelError,
    PathPattern,
    PathScope,
    Provider,
    ReadOnlyIdentityRef,
    SecretReadRef,
    SelectorKind,
    ToolTypes,
    VerbFamily,
)

MAX_POLICY_BYTES = 256 * 1024

POLICY_FILE_NAME = "guard-policy.toml"

TOP_LEVEL_KEYS = frozenset(
    {
        "policyVersion",
        "guardDeadlineSeconds",
        "auditLogPath",
        "guardStateDir",
        "localIdentityFile",
        "protectedPaths",
        "protectedPathReadCommands",
        "settingsKeys",
        "writeCommands",
        "readCommandValueFlags",
        "readCommandDeniedFlags",
        "limits",
        "toolTypes",
        "mcpAllowlist",
        "verbFamilies",
        "remoteGitCommands",
        "cloudCliReadModels",
        "secretReads",
        "awsEnabled",
        "credentialSelectors",
        "allowedCloudVariables",
        "startupFiles",
        "readOnlyIdentities",
        "agentGithubIdentity",
        "identityCommands",
        "commandAllowLists",
    }
)
MCP_KEYS = frozenset({"server", "source", "tool", "purpose", "cloud"})
FAMILY_KEYS = {
    "rule": "rule",
    "executables": "executables",
    "blockedVerbs": "blocked_verbs",
    "dryRunExempt": "dry_run_exempt",
    "valueFlags": "value_flags",
    "leadingOperands": "leading_operands",
    "verbAnywhere": "verb_anywhere",
    "protectedBranches": "protected_branches",
}
FAMILY_REQUIRED = frozenset({"rule", "executables", "blockedVerbs"})
ALLOW_LIST_KEYS = {
    "rule": "rule",
    "scripts": "scripts",
    "modules": "modules",
    "programs": "programs",
    "allowedFirstWords": "allowed_first_words",
}
ALLOW_LIST_REQUIRED = frozenset({"rule", "allowedFirstWords"})
MODEL_LISTS = {
    "readOperations": "read_operations",
    "readCommands": "read_commands",
    "readOnlyExceptions": "read_only_exceptions",
    "deniedEvenIfRead": "denied_even_if_read",
    "services": "services",
    "valueFlags": "value_flags",
    "restFlags": "rest_flags",
}
SECRET_KEYS = frozenset({"cliCommands", "armOperation", "cliWordPattern"})
SELECTOR_KEYS = frozenset({"provider", "kind", "name", "allowedValue"})
IDENTITY_KEYS = {
    "cloud": "cloud",
    "principalType": "principal_type",
    "configDirSource": "config_dir_source",
    "principalSource": "principal_source",
    "profileName": "profile_name",
    "roleNamePrefix": "role_name_prefix",
    "accountSource": "account_source",
}
AGENT_KEYS = frozenset({"loginSource", "tokenSource", "tokenPermissions"})
PATH_KEYS = frozenset({"pattern", "scope", "credentialStore", "runnable", "writtenBy"})
PATH_REQUIRED = frozenset({"pattern", "scope"})
LIMIT_KEYS = {
    "maxCommandBytes": "max_command_bytes",
    "maxNesting": "max_nesting",
    "maxWordExpansions": "max_word_expansions",
    "maxGlobMatches": "max_glob_matches",
}
TOOL_TYPE_KEYS = {
    "shell": "shell",
    "monitor": "monitor",
    "fileEdit": "file_edit",
    "knownTools": "known_tools",
    "localOnlyTools": "local_only_tools",
    "mcpResource": "mcp_resource",
}


class PolicyError(Exception):
    """The policy file is missing, unreadable or out of shape."""


def load_policy(path: Path) -> GuardPolicy:
    """Read and check the policy at ``path``; raise :class:`PolicyError` on any fault."""
    try:
        with path.open("rb") as handle:
            raw = handle.read(MAX_POLICY_BYTES + 1)
    except OSError as error:
        raise PolicyError(f"cannot read the policy: {error.strerror or 'read failed'}") from None
    if len(raw) > MAX_POLICY_BYTES:
        raise PolicyError(f"the policy is larger than {MAX_POLICY_BYTES} bytes")
    try:
        text = raw.decode("utf-8")
        data = tomllib.loads(text)
    except UnicodeDecodeError:
        raise PolicyError("the policy is not UTF-8") from None
    except tomllib.TOMLDecodeError as error:
        raise PolicyError(f"the policy is not valid TOML: {error}") from None
    return parse_policy(data)


def parse_policy(data: Mapping[str, Any]) -> GuardPolicy:
    """Build a :class:`GuardPolicy` from parsed TOML; raise :class:`PolicyError` on any fault."""
    _check_keys(data, TOP_LEVEL_KEYS, TOP_LEVEL_KEYS, "the policy")
    try:
        return GuardPolicy(
            policy_version=_integer(data, "policyVersion"),
            guard_deadline_seconds=_integer(data, "guardDeadlineSeconds"),
            audit_log_path=_text(data, "auditLogPath"),
            guard_state_dir=_text(data, "guardStateDir"),
            local_identity_file=_text(data, "localIdentityFile"),
            protected_paths=_protected_paths(data["protectedPaths"]),
            protected_path_read_commands=_texts(data, "protectedPathReadCommands"),
            settings_keys=_texts(data, "settingsKeys"),
            write_commands=_texts(data, "writeCommands"),
            read_command_value_flags=_flag_table(data, "readCommandValueFlags"),
            read_command_denied_flags=_flag_table(data, "readCommandDeniedFlags"),
            limits=_limits(data["limits"]),
            tool_types=_tool_types(data["toolTypes"]),
            mcp_allowlist=tuple(_mcp_tool(e, i) for i, e in _tables(data, "mcpAllowlist")),
            verb_families=tuple(_family(e, i) for i, e in _tables(data, "verbFamilies")),
            remote_git_commands=_texts(data, "remoteGitCommands"),
            cloud_cli_read_models=tuple(
                _read_model(e, i) for i, e in _tables(data, "cloudCliReadModels")
            ),
            secret_reads=tuple(_secret_read(e, i) for i, e in _tables(data, "secretReads")),
            aws_enabled=_boolean(data, "awsEnabled", default=False),
            credential_selectors=tuple(
                _selector(e, i) for i, e in _tables(data, "credentialSelectors")
            ),
            allowed_cloud_variables=_texts(data, "allowedCloudVariables"),
            startup_files=tuple(
                PathPattern(path, PathScope.HOME) for path in _texts(data, "startupFiles")
            ),
            read_only_identity_refs=tuple(
                _identity(e, i) for i, e in _tables(data, "readOnlyIdentities")
            ),
            agent_github_identity=_agent(data["agentGithubIdentity"]),
            identity_commands=_identity_commands(data["identityCommands"]),
            command_allow_lists=tuple(
                _allow_list(e, i) for i, e in _tables(data, "commandAllowLists")
            ),
        )
    except ModelError as error:
        raise PolicyError(f"the policy is out of shape: {error}") from None


def _check_keys(
    table: object, known: frozenset[str], required: frozenset[str], where: str
) -> Mapping[str, Any]:
    if not isinstance(table, Mapping):
        raise PolicyError(f"{where} must be a table")
    unknown = sorted(set(table) - known)
    if unknown:
        raise PolicyError(f"{where} has unknown keys: {', '.join(unknown)}")
    missing = sorted(required - set(table))
    if missing:
        raise PolicyError(f"{where} is missing: {', '.join(missing)}")
    return table


def _integer(table: Mapping[str, Any], key: str) -> int:
    value = table[key]
    if type(value) is not int:
        raise PolicyError(f"{key} must be an integer")
    return value


def _text(table: Mapping[str, Any], key: str) -> str:
    value = table[key]
    if not isinstance(value, str):
        raise PolicyError(f"{key} must be a string")
    return value


def _boolean(table: Mapping[str, Any], key: str, default: bool) -> bool:
    value = table.get(key, default)
    if type(value) is not bool:
        raise PolicyError(f"{key} must be true or false")
    return value


def _texts(table: Mapping[str, Any], key: str) -> tuple[str, ...]:
    value = table[key]
    if not isinstance(value, list) or not all(isinstance(each, str) for each in value):
        raise PolicyError(f"{key} must be a list of strings")
    return tuple(value)


def _protected_paths(value: object) -> tuple[PathPattern, ...]:
    if not isinstance(value, list):
        raise PolicyError("protectedPaths must be a list of tables")
    entries = []
    for index, entry in enumerate(value):
        where = f"protectedPaths[{index}]"
        table = _check_keys(entry, PATH_KEYS, PATH_REQUIRED, where)
        scope = _text(table, "scope")
        if scope not in {member.value for member in PathScope}:
            raise PolicyError(f"{where}.scope must be project, home or absolute")
        entries.append(
            PathPattern(
                pattern=_text(table, "pattern"),
                scope=PathScope(scope),
                credential_store=_boolean(table, "credentialStore", default=False),
                runnable=_boolean(table, "runnable", default=False),
                written_by=_texts(table, "writtenBy") if "writtenBy" in table else (),
            )
        )
    return tuple(entries)


def _flag_table(table: Mapping[str, Any], key: str) -> dict[str, tuple[str, ...]]:
    value = table[key]
    if not isinstance(value, Mapping):
        raise PolicyError(f"{key} must be a table")
    return {command: _texts(value, command) for command in value}


def _limits(value: object) -> GuardLimits:
    table = _check_keys(value, frozenset(LIMIT_KEYS), frozenset(LIMIT_KEYS), "limits")
    return GuardLimits(**{field: _integer(table, key) for key, field in LIMIT_KEYS.items()})


def _tool_types(value: object) -> ToolTypes:
    table = _check_keys(value, frozenset(TOOL_TYPE_KEYS), frozenset(TOOL_TYPE_KEYS), "toolTypes")
    return ToolTypes(**{field: _texts(table, key) for key, field in TOOL_TYPE_KEYS.items()})


def _tables(data: Mapping[str, Any], key: str) -> list[tuple[str, Any]]:
    """Return the entries of a list of tables, each with the name errors use for it."""
    value = data[key]
    if not isinstance(value, list):
        raise PolicyError(f"{key} must be a list of tables")
    return [(f"{key}[{index}]", entry) for index, entry in enumerate(value)]


def _member[E: StrEnum](table: Mapping[str, Any], key: str, kind: type[E], where: str) -> E:
    text = _text(table, key)
    if text not in {member.value for member in kind}:
        names = ", ".join(member.value for member in kind)
        raise PolicyError(f"{where}.{key} must be one of {names}")
    return kind(text)


def _optional_text(table: Mapping[str, Any], key: str) -> str | None:
    return _text(table, key) if key in table else None


def _mcp_tool(entry: object, where: str) -> McpToolRef:
    table = _check_keys(entry, MCP_KEYS, MCP_KEYS - {"cloud"}, where)
    return McpToolRef(
        server=_text(table, "server"),
        source=_member(table, "source", McpSource, where),
        tool=_text(table, "tool"),
        purpose=_text(table, "purpose"),
        cloud=_member(table, "cloud", Cloud, where) if "cloud" in table else Cloud.NONE,
    )


def _family(entry: object, where: str) -> VerbFamily:
    table = _check_keys(entry, frozenset(FAMILY_KEYS), FAMILY_REQUIRED, where)
    fields: dict[str, Any] = {"rule": _text(table, "rule")}
    for key in ("executables", "blockedVerbs", "valueFlags", "protectedBranches"):
        if key in table:
            fields[FAMILY_KEYS[key]] = _texts(table, key)
    for key in ("dryRunExempt", "verbAnywhere"):
        fields[FAMILY_KEYS[key]] = _boolean(table, key, default=False)
    if "leadingOperands" in table:
        operands = table["leadingOperands"]
        if not isinstance(operands, Mapping):
            raise PolicyError(f"{where}.leadingOperands must be a table")
        fields["leading_operands"] = {name: _integer(operands, name) for name in operands}
    return VerbFamily(**fields)


def _allow_list(entry: object, where: str) -> CommandAllowList:
    table = _check_keys(entry, frozenset(ALLOW_LIST_KEYS), ALLOW_LIST_REQUIRED, where)
    fields: dict[str, Any] = {"rule": _text(table, "rule")}
    for key in ("scripts", "modules", "programs", "allowedFirstWords"):
        if key in table:
            fields[ALLOW_LIST_KEYS[key]] = _texts(table, key)
    return CommandAllowList(**fields)


def _read_model(entry: object, where: str) -> CloudCliReadModel:
    known = frozenset({"cli", "restUrlPrefix", *MODEL_LISTS})
    table = _check_keys(entry, known, frozenset({"cli", "readOperations"}), where)
    fields: dict[str, Any] = {"cli": _member(table, "cli", CloudCli, where)}
    for key, field in MODEL_LISTS.items():
        if key in table:
            fields[field] = _texts(table, key)
    fields["rest_url_prefix"] = _optional_text(table, "restUrlPrefix")
    return CloudCliReadModel(**fields)


def _secret_read(entry: object, where: str) -> SecretReadRef:
    table = _check_keys(entry, SECRET_KEYS, frozenset({"cliCommands"}), where)
    return SecretReadRef(
        cli_commands=_texts(table, "cliCommands"),
        arm_operation=_optional_text(table, "armOperation"),
        cli_word_pattern=_optional_text(table, "cliWordPattern"),
    )


def _selector(entry: object, where: str) -> CredentialSelector:
    table = _check_keys(entry, SELECTOR_KEYS, SELECTOR_KEYS - {"allowedValue"}, where)
    return CredentialSelector(
        provider=_member(table, "provider", CredentialProvider, where),
        kind=_member(table, "kind", SelectorKind, where),
        name=_text(table, "name"),
        allowed_value=_optional_text(table, "allowedValue"),
    )


def _identity(entry: object, where: str) -> ReadOnlyIdentityRef:
    table = _check_keys(entry, frozenset(IDENTITY_KEYS), frozenset({"cloud"}), where)
    fields: dict[str, Any] = {"cloud": _member(table, "cloud", Cloud, where)}
    for key, field in IDENTITY_KEYS.items():
        if key != "cloud":
            fields[field] = _optional_text(table, key)
    return ReadOnlyIdentityRef(**fields)


def _agent(value: object) -> AgentIdentityRef:
    table = _check_keys(value, AGENT_KEYS, AGENT_KEYS, "agentGithubIdentity")
    return AgentIdentityRef(
        login_source=_text(table, "loginSource"),
        token_source=_text(table, "tokenSource"),
        token_permissions=_texts(table, "tokenPermissions"),
    )


def _identity_commands(value: object) -> dict[Provider, str]:
    keys = frozenset(member.value for member in Provider)
    table = _check_keys(value, keys, keys, "identityCommands")
    return {Provider(key): _text(table, key) for key in table}
