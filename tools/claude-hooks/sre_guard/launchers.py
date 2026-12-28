"""What a launcher finally runs: ``uv run``, ``uvx`` and a Python interpreter (LSD-5).

The shell analyser unwraps the shell's own wrappers (``env``, ``timeout``, a
shell's ``-c``, ``find -exec`` and the rest), but not the launchers of a Python
project. This module reads through them for the allow-list rules
(``rules_allowlists``), and for those rules only, as u3's LSD-5 asks: the other
command rules still judge ``uv`` and ``python`` as the programs they are.

- **uv.** ``uv [options] run [options] [--] COMMAND ...``, ``uv [options] tool
  run`` (or ``tool uvx``) and ``uvx``, with their options before and after the
  subcommand. A flag on the value tables below takes the next word, or its
  value stuck on (``--directory=x``, ``-wx``); a flag on the flag tables takes
  none; any other flag may or may not take one, so both readings are kept and
  the rule judges each. Short flags may be clustered (``-qm``). ``-m`` or
  ``--module`` makes ``uv run``'s first word a module, as ``python -m`` does;
  ``-s``, ``--script`` and ``--gui-script`` make it a script; ``-`` reads Python
  from standard input. ``uvx NAME@VERSION`` runs ``NAME``. The tables are
  those of ``uv run --help`` and ``uv tool run --help`` at uv 0.13.7.
- **Python.** ``python``, ``python3``, ``python3.12`` and the other version names,
  by any path, with CPython 3.12's options: short options may be clustered
  (``-uB``); ``-W``, ``-X`` and ``--check-hash-based-pycs`` take a value; ``-c``
  and ``-m`` take theirs, stuck on or as the next word, and end the options, as
  ``--``, ``-`` and the script's path do. ``-c`` runs its code, and a Python with
  no script, or with ``-``, runs the code it reads from standard input.

Each reading ends in a :class:`Launch`: a program by its name or path, a script
that Python runs, a module, or Python code. A launch whose program is ``uv``,
``uvx`` or a Python, or whose module is ``uv``, is read through again, up to the
analyser's nesting limit. A word the guard cannot know where it decides what
runs raises :class:`~sre_guard.commands.UnreadableError`, and so does the end
of the words when xargs or ``find -exec`` adds words the guard cannot see.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum

from sre_guard.commands import Command, UnreadableError, flag_with_value, program, value
from sre_guard.model import ExpandedWord

PYTHON = re.compile(r"(?:python|pypy)(?:[23](?:\.\d+)?t?)?")
"""Python interpreters by program name, case-folded: python, python3, python3.12, pypy3."""

PYTHON_VALUE_OPTIONS = frozenset("WX")
"""CPython's short options that take a value (``-x``, in lower case, takes none)."""

PYTHON_LONG_VALUE_OPTIONS = frozenset({"--check-hash-based-pycs"})

UV_LONG_VALUES = frozenset(
    {
        "--extra",
        "--no-extra",
        "--group",
        "--no-group",
        "--only-group",
        "--no-editable-package",
        "--env-file",
        "--with",
        "--with-editable",
        "--with-requirements",
        "--package",
        "--python-platform",
        "--index",
        "--default-index",
        "--index-url",
        "--extra-index-url",
        "--find-links",
        "--index-strategy",
        "--keyring-provider",
        "--upgrade-package",
        "--upgrade-group",
        "--resolution",
        "--prerelease",
        "--prerelease-package",
        "--fork-strategy",
        "--exclude-newer",
        "--exclude-newer-package",
        "--no-sources-package",
        "--reinstall-package",
        "--link-mode",
        "--config-setting",
        "--config-settings-package",
        "--no-build-isolation-package",
        "--no-build-package",
        "--no-binary-package",
        "--cache-dir",
        "--refresh-package",
        "--python",
        "--color",
        "--allow-insecure-host",
        "--directory",
        "--project",
        "--config-file",
    }
)
"""uv's long options that take a value, in ``uv run`` and as global options."""

UV_TOOL_LONG_VALUES = UV_LONG_VALUES | frozenset(
    {"--from", "--constraints", "--build-constraints", "--overrides", "--torch-backend"}
)

UV_LONG_FLAGS = frozenset(
    {
        "--all-extras",
        "--no-dev",
        "--only-dev",
        "--no-default-groups",
        "--all-groups",
        "--module",
        "--no-editable",
        "--exact",
        "--no-env-file",
        "--isolated",
        "--active",
        "--no-sync",
        "--locked",
        "--frozen",
        "--script",
        "--gui-script",
        "--all-packages",
        "--no-project",
        "--no-index",
        "--upgrade",
        "--no-sources",
        "--reinstall",
        "--compile-bytecode",
        "--no-build-isolation",
        "--no-build",
        "--no-binary",
        "--require-build-hashes",
        "--no-require-build-hashes",
        "--no-cache",
        "--refresh",
        "--managed-python",
        "--no-managed-python",
        "--no-python-downloads",
        "--quiet",
        "--verbose",
        "--system-certs",
        "--native-tls",
        "--offline",
        "--no-progress",
        "--no-config",
        "--lfs",
        "--help",
        "--version",
    }
)
"""uv's long options that take no value."""

MODULE_FLAGS = frozenset({"--module", "-m"})
SCRIPT_FLAGS = frozenset({"--script", "--gui-script", "-s"})

MAX_READINGS = 64
"""The most readings of one command the guard follows before it calls it unreadable."""

INPUT_WORDS = "xargs or find adds words that could decide what runs"


class LaunchKind(StrEnum):
    PROGRAM = "program"
    """A program by its name or path, as a shell or ``uv run`` starts it."""
    SCRIPT = "script"
    """A script file or folder that Python runs."""
    MODULE = "module"
    """A module, as ``python -m`` runs it."""
    CODE = "code"
    """Python code: ``-c``'s, or what Python reads from standard input."""


@dataclass(frozen=True, slots=True)
class Launch:
    """One reading of what runs, and the words it gets.

    ``target`` is the word that names the program, script or module, or ``-c``'s
    code; it is None for code read from standard input, whose heredoc or
    here-string texts are ``stdin``. ``depth`` counts the launchers the reading
    went through: 0 is the segment's own program.
    """

    kind: LaunchKind
    target: ExpandedWord | None
    args: tuple[ExpandedWord, ...]
    depth: int = 0
    stdin: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class _Table:
    """A launcher's options: those that take a value and those that take none."""

    long_values: frozenset[str]
    short_values: frozenset[str]
    long_flags: frozenset[str]
    short_flags: frozenset[str]
    modes: bool
    """True for ``uv run``, whose module and script flags change what its first word is."""


UV_RUN = _Table(UV_LONG_VALUES, frozenset("wipfPC"), UV_LONG_FLAGS, frozenset("msUnqvhV"), True)
UV_TOOL_RUN = _Table(
    UV_TOOL_LONG_VALUES, frozenset("wcbipfPC"), UV_LONG_FLAGS, frozenset("Unqvh"), False
)


def start_of(command: Command) -> Launch:
    """Return what ``command`` runs itself: its program, or the script a shell runs."""
    segment = command.segment
    own = segment.own_args
    if len(command.args) < len(own):
        # A shell or source runs a script; its word stands just before the script's own.
        target = own[len(own) - len(command.args) - 1]
    else:
        target = ExpandedWord(segment.executable, (segment.executable,))
    return Launch(LaunchKind.PROGRAM, target, command.args)


def final_launches(
    start: Launch, *, more: bool, stdin: Sequence[str], max_depth: int
) -> list[Launch]:
    """Return every reading of what ``start`` finally runs, read through its launchers.

    ``more`` says xargs or ``find -exec`` adds words after the segment's own, and
    ``stdin`` holds the heredoc or here-string the segment reads.
    """
    found: list[Launch] = []
    pending = [start]
    while pending:
        launch = pending.pop()
        inner = _inner(launch, more, tuple(stdin))
        if inner is None:
            found.append(launch)
        elif launch.depth >= max_depth:
            raise UnreadableError("launchers are nested too deeply")
        else:
            pending.extend(inner)
        if len(found) + len(pending) > MAX_READINGS:
            raise UnreadableError("a launcher has too many readings")
    return found


def _inner(launch: Launch, more: bool, stdin: tuple[str, ...]) -> list[Launch] | None:
    """Return what a launcher runs, or None when ``launch`` is not a launcher."""
    if launch.target is None or launch.kind not in (LaunchKind.PROGRAM, LaunchKind.MODULE):
        return None
    name = value(launch.target)
    if name is None:
        return None
    depth = launch.depth + 1
    if launch.kind is LaunchKind.MODULE:
        return _uv(launch.args, depth, more, stdin) if name == "uv" else None
    name = program(name)
    if PYTHON.fullmatch(name):
        return _python(launch.args, depth, more, stdin)
    if name == "uv":
        return _uv(launch.args, depth, more, stdin)
    if name == "uvx":
        return _uv_run(launch.args, 0, UV_TOOL_RUN, depth, more, stdin)
    return None


def _python(
    args: Sequence[ExpandedWord], depth: int, more: bool, stdin: tuple[str, ...]
) -> list[Launch]:
    """Return what a Python interpreter runs with ``args``."""
    index = 0
    while index < len(args):
        text = value(args[index])
        if text is None:
            raise UnreadableError("a Python option is not known before the command runs")
        if text == "--":
            index += 1
            break
        if text == "-" or not text.startswith("-"):
            break
        if text.startswith("--"):
            index += 2 if text in PYTHON_LONG_VALUE_OPTIONS else 1
            continue
        letters = text[1:]
        step = 1
        for position, letter in enumerate(letters):
            rest = letters[position + 1 :]
            if letter in "cm":
                kind = LaunchKind.CODE if letter == "c" else LaunchKind.MODULE
                if rest:
                    target, after = ExpandedWord(rest, (rest,)), args[index + 1 :]
                elif index + 1 < len(args):
                    target, after = args[index + 1], args[index + 2 :]
                elif more:
                    raise UnreadableError(INPUT_WORDS)
                else:
                    return []  # Python stops: the option has no argument.
                return [Launch(kind, target, tuple(after), depth)]
            if letter in PYTHON_VALUE_OPTIONS:
                step = 1 if rest else 2
                break
        index += step
    if index >= len(args):
        if more:
            raise UnreadableError(INPUT_WORDS)
        return [Launch(LaunchKind.CODE, None, (), depth, stdin)]
    if value(args[index]) == "-":
        return [Launch(LaunchKind.CODE, None, tuple(args[index + 1 :]), depth, stdin)]
    return [Launch(LaunchKind.SCRIPT, args[index], tuple(args[index + 1 :]), depth)]


def _uv(
    args: Sequence[ExpandedWord], depth: int, more: bool, stdin: tuple[str, ...]
) -> list[Launch]:
    """Return what ``uv run`` or ``uv tool run`` runs; nothing for uv's other commands."""
    launches: list[Launch] = []
    for index, _ in _operands(args, 0, UV_RUN, more):
        command = _known(args[index], "uv's command")
        if command == "run":
            launches.extend(_uv_run(args, index + 1, UV_RUN, depth, more, stdin))
        elif command == "tool":
            for inner, _ in _operands(args, index + 1, UV_TOOL_RUN, more):
                if _known(args[inner], "uv tool's command") in ("run", "uvx"):
                    launches.extend(_uv_run(args, inner + 1, UV_TOOL_RUN, depth, more, stdin))
    return launches


def _uv_run(
    args: Sequence[ExpandedWord],
    start: int,
    table: _Table,
    depth: int,
    more: bool,
    stdin: tuple[str, ...],
) -> list[Launch]:
    """Return what ``uv run`` (or, with its table, ``uv tool run``) runs from ``start``."""
    launches: list[Launch] = []
    for index, kind in _operands(args, start, table, more):
        word = args[index]
        rest = tuple(args[index + 1 :])
        if kind is LaunchKind.PROGRAM and value(word) == "-":
            launches.append(Launch(LaunchKind.CODE, None, rest, depth, stdin))
        elif table is UV_TOOL_RUN:
            launches.append(Launch(LaunchKind.PROGRAM, _without_version(word), rest, depth))
        else:
            launches.append(Launch(kind, word, rest, depth))
    return launches


def _operands(
    args: Sequence[ExpandedWord], start: int, table: _Table, more: bool
) -> list[tuple[int, LaunchKind]]:
    """Return, for each reading of the options from ``start``, where the first operand is.

    Each reading also says whether a module or script flag came before it. A
    reading that reaches the end has no operand, and nothing runs, unless xargs
    or ``find -exec`` adds words.
    """
    found: list[tuple[int, LaunchKind]] = []
    seen: set[tuple[int, LaunchKind]] = set()
    queue = [(start, LaunchKind.PROGRAM)]
    while queue:
        index, kind = queue.pop()
        if (index, kind) in seen:
            continue
        seen.add((index, kind))
        if len(seen) > MAX_READINGS:
            raise UnreadableError("a launcher has too many readings")
        if index >= len(args):
            if more:
                raise UnreadableError(INPUT_WORDS)
            continue
        word = args[index]
        text = value(word)
        if text is None:
            if not flag_with_value(word):
                raise UnreadableError("a launcher's word is not known before the command runs")
            queue.append((index + 1, _kind_after(word.raw.partition("=")[0], kind, table)))
            continue
        if text == "--":
            if index + 1 < len(args):
                found.append((index + 1, kind))
            elif more:
                raise UnreadableError(INPUT_WORDS)
            continue
        if text == "-" or not text.startswith("-"):
            found.append((index, kind))
            continue
        if text.startswith("--"):
            name, equals, _ = text.partition("=")
            after = _kind_after(name, kind, table)
            if equals or name in table.long_flags:
                steps: tuple[int, ...] = (1,)
            elif name in table.long_values:
                steps = (2,)
            else:
                steps = (1, 2)
        else:
            after, steps = _cluster(text[1:], kind, table)
        queue.extend((index + step, after) for step in steps)
    return found


def _cluster(letters: str, kind: LaunchKind, table: _Table) -> tuple[LaunchKind, tuple[int, ...]]:
    """Read a cluster of short flags; return the kind after it and the words it takes."""
    for position, letter in enumerate(letters):
        if letter in table.short_values:
            return kind, (1,) if letters[position + 1 :] else (2,)
        if letter not in table.short_flags:
            return kind, (1, 2)
        kind = _kind_after(f"-{letter}", kind, table)
    return kind, (1,)


def _kind_after(flag: str, kind: LaunchKind, table: _Table) -> LaunchKind:
    """Return what ``uv run``'s first word is after ``flag``."""
    if not table.modes:
        return kind
    if flag in MODULE_FLAGS:
        return LaunchKind.MODULE
    if flag in SCRIPT_FLAGS:
        return LaunchKind.SCRIPT
    return kind


def _known(word: ExpandedWord, what: str) -> str:
    text = value(word)
    if text is None:
        raise UnreadableError(f"{what} is not known before the command runs")
    return text


def _without_version(word: ExpandedWord) -> ExpandedWord:
    """Return ``uvx``'s command word without the ``@VERSION`` it may carry."""
    names = tuple(text.split("@", 1)[0] for text in word.values)
    return ExpandedWord(word.raw, names, word.glob_patterns, word.unresolved, word.texts)
