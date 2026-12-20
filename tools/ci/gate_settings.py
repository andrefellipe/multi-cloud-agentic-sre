"""The ``settings-wiring`` check: the committed settings still start the guard.

REQ-009.1, BR6.3 and SD-10. The job runs ``main``'s copy of this script on
``pull_request_target``::

    python3 tools/ci/gate_settings.py

It fetches the pull request's ``.claude/settings.json`` at the head commit, as text,
and parses it as JSON. Nothing from the pull request is run.

Rules, held here and so always ``main``'s:

1. **No switch.** The settings set neither ``disableAllHooks`` nor
   ``allowManagedHooksOnly``, whatever the value.
2. **One entry for the guard.** Exactly one PreToolUse hook starts ``guard.py``. Its
   matcher is ``*``, so every tool call reaches it. The hook fails closed, with
   ``onFailure: block`` and a ``timeout`` of 30, and has no other setting, because
   some, such as ``async`` and ``if``, would let a call pass the guard by.
3. **The command** is an argument list, which no shell reads::

       /<path>/uv run [--flag ...] --directory / [--flag ...] --python <CPython 3.12> \\
           [--flag ...] python -I -S ${CLAUDE_PROJECT_DIR}/tools/claude-hooks/guard.py

   The flags before ``python`` take no value, but for ``--python`` and
   ``--directory``, each given once. The interpreter is written ``3.12``,
   ``cpython3.12``, ``cpython-3.12`` or ``cpython@3.12``, with or without a patch.
   The directory is ``/``, and the flags include ``--no-project``, ``--no-config``,
   ``--managed-python``, ``--no-python-downloads`` and ``--no-cache``. With
   ``--no-project``, uv still uses a virtual environment it finds in its working
   folder or above, and the hook starts in Claude Code's current folder, which the
   agent can change: from ``/`` uv finds none, and with no cache it reuses nothing
   from an earlier run.

Then the entry must equal the one in ``tools/claude-hooks/settings.hooks.json``. That
is ``main``'s copy, or the pull request's own when it carries the owner's
``guardrail-change`` label, so a change to the wiring lands in one labelled pull
request. The label never excuses the rules above.

Other hooks in the file are left alone: a hook that allows a call cannot override the
guard's block. Exit status: 0 pass, 1 a rule is broken, 2 the check could not be made.
The job fails on 1 and 2. Standard library only.
"""

import json
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, replace
from pathlib import Path, PurePosixPath
from typing import Any, Final

from gate_github import (
    CheckOutcome,
    GateError,
    GitHub,
    Opener,
    PullRequestFacts,
    default_opener,
    read_label_events,
    read_pull_request,
    read_request,
    run_check,
)
from gate_paths import ROOT, confirm_unchanged, owner_label_problem

CHECK: Final = "settings-wiring"
SETTINGS: Final = ".claude/settings.json"
WIRING: Final = "tools/claude-hooks/settings.hooks.json"
GUARD: Final = "tools/claude-hooks/guard.py"

SWITCHES: Final = ("disableAllHooks", "allowManagedHooksOnly")
CATCH_ALL: Final = "*"
TIMEOUT: Final = 30
HOOK_KEYS: Final = frozenset({"type", "command", "args", "onFailure", "timeout"})
GUARD_CALL: Final = ("python", "-I", "-S", "${CLAUDE_PROJECT_DIR}/" + GUARD)
"""How the command ends. Claude Code fills in the project folder in each argument."""
INTERPRETER: Final = re.compile(r"(cpython[-@]?)?3\.12(\.[0-9]+)?")
FLAG: Final = re.compile(r"--[a-z]+(-[a-z]+)*")
PYTHON_FLAGS: Final = ("--python", "-p")
DIRECTORY_FLAG: Final = "--directory"
DIRECTORY: Final = "/"
REQUIRED_FLAGS: Final = (
    "--no-project",
    "--no-config",
    "--managed-python",
    "--no-python-downloads",
    "--no-cache",
)
"""The flags that keep uv away from what the agent can write (REQ-005.2)."""


@dataclass(frozen=True, slots=True)
class GuardEntry:
    """A PreToolUse hook that starts the guard, with its matcher."""

    matcher: object
    hook: Mapping[str, Any]


def parse_settings(text: str, name: str) -> dict[str, Any]:
    """Return the JSON object in ``text``; ``name`` says which file it is in an error.

    A key given twice is refused, because two readers could each take another value.
    """

    def unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        found = dict(pairs)
        if len(found) != len(pairs):
            raise ValueError("a key is given twice")
        return found

    try:
        value = json.loads(text, object_pairs_hook=unique)
    except (ValueError, RecursionError):
        raise GateError(f"{name} cannot be read as JSON") from None
    if not isinstance(value, dict):
        raise GateError(f"{name} is not a JSON object")
    return value


def guard_entries(settings: Mapping[str, Any], name: str) -> list[GuardEntry]:
    """Return every PreToolUse hook that names the guard's script."""
    hooks = settings.get("hooks", {})
    groups = hooks.get("PreToolUse", []) if isinstance(hooks, dict) else None
    if not isinstance(groups, list):
        raise GateError(f"{name} has hooks in a shape Claude Code does not use")
    entries = []
    for group in groups:
        listed = group.get("hooks") if isinstance(group, dict) else None
        if not isinstance(listed, list) or not all(isinstance(hook, dict) for hook in listed):
            raise GateError(f"{name} has hooks in a shape Claude Code does not use")
        entries += [
            GuardEntry(group.get("matcher"), hook) for hook in listed if GUARD in json.dumps(hook)
        ]
    return entries


def entry_findings(entry: GuardEntry) -> list[str]:
    """Return what breaks rules 2 and 3 in the guard's entry."""
    hook = entry.hook
    findings = []
    if entry.matcher != CATCH_ALL:
        findings.append(f'the guard\'s matcher is not the catch-all "{CATCH_ALL}"')
    if hook.get("type") != "command":
        findings.append("the guard's hook is not a command hook")
    if hook.get("onFailure") != "block":
        findings.append("the guard's hook does not set onFailure to block")
    timeout = hook.get("timeout")
    if type(timeout) is not int or timeout != TIMEOUT:
        findings.append(f"the guard's hook does not set a timeout of {TIMEOUT}")
    if set(hook) - HOOK_KEYS:
        findings.append(f"the guard's hook has a setting other than {', '.join(sorted(HOOK_KEYS))}")
    problem = command_problem(hook)
    if problem is not None:
        findings.append(problem)
    return findings


def command_problem(hook: Mapping[str, Any]) -> str | None:
    """Say how the guard's command breaks rule 3, or return None when it holds."""
    command, args = hook.get("command"), hook.get("args")
    if not isinstance(command, str) or not isinstance(args, list):
        return "the guard's command is not a program with a list of arguments"
    if not all(isinstance(word, str) for word in args):
        return "the guard's command has an argument that is not text"
    program = PurePosixPath(command)
    plain = program.is_absolute() and ".." not in program.parts and "$" not in command
    if not plain or program.name != "uv":
        return "the guard's command does not start uv by its absolute path"
    split = len(args) - len(GUARD_CALL)
    if split < 1 or args[0] != "run" or tuple(args[split:]) != GUARD_CALL:
        return f"the guard's command does not run {GUARD} with python -I -S"
    return _flags_problem(args[1:split])


def _flags_problem(flags: list[str]) -> str | None:
    """Check uv's own flags: CPython 3.12, the folder ``/``, the required flags, and no
    other flag that takes a value.
    """
    interpreters: list[str] = []
    directories: list[str] = []
    words = iter(flags)
    for word in words:
        name, joined, value = word.partition("=")
        if name in PYTHON_FLAGS:
            interpreters.append(value if joined else next(words, ""))
        elif name == DIRECTORY_FLAG:
            directories.append(value if joined else next(words, ""))
        elif FLAG.fullmatch(word) is None:
            return "the guard's command gives uv an argument other than a plain flag"
    if len(interpreters) != 1 or INTERPRETER.fullmatch(interpreters[0]) is None:
        return "the guard's command does not name CPython 3.12"
    if directories != [DIRECTORY]:
        return f"the guard's command does not run uv from {DIRECTORY} with {DIRECTORY_FLAG}"
    missing = [flag for flag in REQUIRED_FLAGS if flag not in flags]
    if missing:
        return f"the guard's command does not give uv {', '.join(missing)}"
    return None


def check_settings(facts: PullRequestFacts, wiring_text: str, wiring_name: str) -> CheckOutcome:
    """Judge the pull request's settings against the rules and the wiring they must equal."""
    if facts.settings_content is None:
        raise GateError(f"{SETTINGS} was not read")
    settings = parse_settings(facts.settings_content, SETTINGS)
    findings = [f"{SETTINGS} sets {switch}" for switch in SWITCHES if switch in settings]
    entries = guard_entries(settings, SETTINGS)
    if len(entries) != 1:
        count = "no PreToolUse hook" if not entries else "more than one PreToolUse hook"
        return CheckOutcome(CHECK, (*findings, f"{SETTINGS} has {count} that starts {GUARD}"))
    findings += entry_findings(entries[0])
    wired = guard_entries(parse_settings(wiring_text, wiring_name), wiring_name)
    if len(wired) != 1:
        findings.append(f"{wiring_name} does not hold one PreToolUse hook that starts {GUARD}")
    elif entries != wired:
        findings.append(f"the guard's entry in {SETTINGS} differs from the one in {wiring_name}")
    return CheckOutcome(CHECK, tuple(findings), note=f"the guard is wired as in {wiring_name}")


def read_wiring(facts: PullRequestFacts, owner: str, github: GitHub, root: Path) -> tuple[str, str]:
    """Return the wiring the settings must equal, and what to call it in a finding (BR6.3)."""
    if owner_label_problem(facts, owner) is None:
        return github.file_text(WIRING, facts.head_sha), f"the pull request's {WIRING}"
    name = f"main's {WIRING}"
    try:
        return (root / WIRING).read_text(encoding="utf-8"), name
    except (OSError, ValueError):
        raise GateError(f"{name} cannot be read") from None


def judge(environ: Mapping[str, str], opener: Opener, root: Path) -> CheckOutcome:
    """Read the settings of the pull request named in ``environ`` and check them."""
    request = read_request(environ)
    github = GitHub(request.repository, request.token, opener)
    pull = read_pull_request(github, request)
    facts = replace(
        pull,
        settings_content=github.file_text(SETTINGS, pull.head_sha),
        label_events=read_label_events(github, pull.number),
    )
    wiring, wiring_name = read_wiring(facts, request.owner, github, root)
    confirm_unchanged(github, request, pull)
    return check_settings(facts, wiring, wiring_name)


def main() -> int:
    return run_check(CHECK, lambda: judge(os.environ, default_opener(), ROOT))


if __name__ == "__main__":
    raise SystemExit(main())
