"""Loads and checks the guard policy, ``guard-policy.toml`` (GC2, REQ-004.1).

The policy is read with ``tomllib`` on every call. Anything out of shape stops
the load with :class:`PolicyError`, and the guard then blocks the call as
``guard-policy`` (BR5.1): an unknown key, a missing key or section, a value of
the wrong type, a path that its scope does not allow, or a file too large to be
the policy. The error names the key, never a value from the hook input.

This PR knows the limits, the paths, the read list, the settings keys, the
write commands and the tool types. The keys of the command rules, the identity
checks and the MCP allowlist are unknown until the next PR adds them, so a
policy that holds them is refused rather than half-read.
"""

import tomllib
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from sre_guard.model import (
    GuardLimits,
    GuardPolicy,
    ModelError,
    PathPattern,
    PathScope,
    ToolTypes,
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
    }
)
PATH_KEYS = frozenset({"pattern", "scope", "credentialStore"})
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
