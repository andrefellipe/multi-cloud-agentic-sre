"""The path rules: protected paths and credential stores (GC5, BR1.1 to BR1.5).

- **protected-path** (BR1.1): a file-edit call whose target, normalised, is a
  protected path or under a protected folder. The target counts as written too,
  with no link followed, so a link inside a protected folder is protected
  wherever it points.
- **credential-store** (BR1.5, REQ-002.1): a shell segment that names a
  credential store in any spelling, whatever its command, reads included. A
  segment that names a folder above a credential store, such as ``~`` or
  ``~/.config``, counts too, unless its command only moves around or lists
  names (``cd``, ``ls``, ``echo`` and the others in
  :data:`ANCESTOR_SAFE_COMMANDS`), because a recursive read or copy of that
  folder reaches the store. A text tool's field separator (``cut -d/``,
  ``awk -F/``: :data:`SEPARATOR_FLAGS`) is not taken for the root folder.
- **credential-store for the read tools** (BR1.5 extended, REQ-002.1): a
  ``Read``, ``Grep`` or ``Glob`` call whose path is in a credential store. A
  ``Grep`` from a folder above a store counts too, since it searches the store's
  files as ``grep -r`` does. A ``Glob`` from a folder above a store lists only
  names, as ``ls`` does, so it passes unless the fixed part of its pattern is
  in the store. The design gave these tools no path rule; the owner chose to add one in
  PR 1, so a token cannot be read out through them either.
- **protected-path-shell** (BR1.3, REQ-002.1): a shell segment that names a
  protected path, or one of the settings keys that switch hooks off, unless it
  is a known read that writes nothing. A segment that writes counts a folder
  above a protected path as naming it, since ``rm -r`` or ``mv`` of the folder
  reaches the path. A segment that writes is also blocked when the guard cannot
  tell where it writes: its directory is unknown after a ``cd`` the guard could
  not follow, a write command's argument or a redirection target holds an
  unknown part, or the command takes its arguments from ``xargs`` or
  ``find -exec``.
- **protected-path-shell for programs** (REQ-002.1): a segment whose program
  is a protected path, or under a protected folder, by any path to it
  (relative, ``./``, absolute, ``~``, through a link), unless the deepest
  protected path that holds it is marked ``runnable``, as the Homebrew CLIs
  inside ``/opt/homebrew/`` and uv's Pythons are. The
  wrappers (``env``, ``exec``, ``command``, ``nohup``, ``time``, ``xargs`` and
  the others) are already unwrapped by the analyser, and a script given to a
  shell, ``source`` or an interpreter is one of its words, so every form is
  judged. A program given by a path the guard cannot resolve (an unknown
  directory or variable) is blocked too, and so is a bare program name after a
  PATH change in a protected folder, where the shell may find it there.
- **protected-path-shell for writers** (REQ-002.1): a command on a protected
  path's ``writtenBy`` list, such as ``uv python install``, which writes the
  path without naming it.

A segment names a path through its words, its redirection targets, the values
it gives to variables, its heredoc and here-string bodies, and the text of its
parameter expansions. Its executable counts as the program it runs, above. A
field separator's value is the one word that is searched as text but not
resolved as a path. A word that is one path is judged by where it resolves, with its links followed
and as written: an absolute or ``~`` path exactly, a relative one from each
working directory the guard knows. Free text (code given to an interpreter, a
heredoc body, a parameter expansion, a flag with a value stuck to it, or a
relative path from an unknown directory) may build a path from pieces, so the
protected paths' bare names are searched for in it too. The credential stores'
names are searched for in every text, one path or not.
"""

import os
import re
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass

from sre_guard.commands import program, readings, value
from sre_guard.model import CommandSegment, ExpandedWord, GuardPolicy
from sre_guard.paths import (
    UNKNOWN,
    ProtectedRoot,
    ProtectedSet,
    absolute,
    cwd_spellings,
    fold,
    lexical,
    named_in_text,
    normalise,
    normalise_pattern,
    pattern_reach,
)
from sre_guard.reasons import CREDENTIAL_STORE, PROTECTED_PATH, PROTECTED_PATH_SHELL
from sre_guard.shell import walk

ANCESTOR_SAFE_COMMANDS = frozenset(
    {
        "cd",
        "pushd",
        "popd",
        "ls",
        "stat",
        "file",
        "echo",
        "printf",
        "pwd",
        "test",
        "[",
        "[[",
        "dirname",
        "basename",
        "realpath",
        "readlink",
        "true",
        "false",
        "which",
        "type",
    }
)
"""Commands that may name a folder above a credential store: they read no file's content."""

SEPARATOR_FLAGS: dict[str, frozenset[str]] = {
    "cut": frozenset({"-d", "--delimiter"}),
    "paste": frozenset({"-d", "--delimiters"}),
    "sort": frozenset({"-t", "--field-separator"}),
    "join": frozenset({"-t"}),
    "column": frozenset({"-s", "--separator"}),
    "awk": frozenset({"-F", "--field-separator"}),
    "gawk": frozenset({"-F", "--field-separator"}),
    "mawk": frozenset({"-F"}),
    "nawk": frozenset({"-F"}),
}
"""Each text tool's flags whose value is a field separator, never a file.

``cut -d/`` splits on ``/``; it does not name the root folder, which holds the
credential stores. Such a value is not resolved as a path, but it is still
searched as text for the protected paths' and the credential stores' names.
It counts only when the command is named bare, with PATH unchanged, as for
:data:`ANCESTOR_SAFE_COMMANDS`: ``./cut`` may be any program.
"""


@dataclass(frozen=True, slots=True)
class PathFinding:
    """A path rule's block: the rule, and the protected pattern when there is one."""

    rule: str
    pattern: str | None = None


@dataclass(frozen=True, slots=True)
class _View:
    """What one segment names: folded texts, normalised paths and glob patterns.

    ``texts`` holds every text, for the credential stores; ``free_texts`` only
    the texts that are not one path the guard resolves exactly, for the other
    protected paths. ``entries`` are the paths as written (:func:`lexical`).
    """

    segment: CommandSegment
    texts: tuple[str, ...]
    free_texts: tuple[str, ...]
    executable_text: str
    paths: tuple[str, ...]
    entries: tuple[str, ...]
    executable_paths: tuple[str, ...]
    patterns: tuple[str, ...]
    relative: tuple[tuple[ProtectedRoot, str], ...]


def _words(segment: CommandSegment) -> list[ExpandedWord]:
    words = [*segment.args, *segment.assignment_values]
    words.extend(item.target for item in segment.redirections if item.target is not None)
    return words


def _separator_words(segment: CommandSegment) -> frozenset[int]:
    """Return the indexes, in the segment's words, of field-separator values (``cut -d/``).

    A value counts when it is known: stuck to its flag (``-d/``,
    ``--delimiter=/``) or the word after the flag (``-d /``). The scan stops
    at ``--``, after which every word is an operand. See :data:`SEPARATOR_FLAGS`.
    """
    flags = SEPARATOR_FLAGS.get(segment.executable)
    if flags is None or segment.path_changed:
        return frozenset()
    short = tuple(flag for flag in flags if not flag.startswith("--"))
    long = tuple(flag + "=" for flag in flags if flag.startswith("--"))
    own = segment.own_args
    found: set[int] = set()
    index = 0
    while index < len(own):
        text = value(own[index])
        if text == "--":
            break
        if text in flags:
            if index + 1 < len(own) and value(own[index + 1]) is not None:
                found.add(index + 1)
            index += 2
            continue
        if text is not None and (
            any(text.startswith(flag) and len(text) > len(flag) for flag in short)
            or any(text.startswith(flag) for flag in long)
        ):
            found.add(index)
        index += 1
    return frozenset(found)


def _candidates(value: str) -> list[str]:
    """Return the parts of a word value that may be a path: the value, what follows '=',
    and what follows a one-letter flag it is stuck to (``-o.claude/x``)."""
    found = [] if value.startswith("-") else [value]
    if "=" in value:
        after = value.split("=", 1)[1]
        if after:
            found.append(after)
    elif value.startswith("-") and not value.startswith("--"):
        found.append(value[2:])
    return [each for each in found if each and UNKNOWN not in each]


PATH_TEXT = re.compile(r"[\w.\-/~+@%]+")
"""Text made only of the characters of a path: no code, quote, list or second ``=``."""


def _one_path(segment: CommandSegment, value: str) -> bool:
    """Return True if a word value is one path the guard can resolve exactly.

    That is a value of path characters only, or ``name=path`` once, not a
    flag with a value stuck to it (``-o.claude/x``), whose paths are absolute
    or ``~``, or relative to a working directory the guard knows. Such a value
    is judged by where it resolves, so ``/elsewhere/.claude/x`` is not the
    project's ``.claude/``. Anything else is free text, which a program may
    split or build a path from (``a,.claude/x``, ``key=x=.claude/y``), and is
    searched for the protected paths' names as well.
    """
    if UNKNOWN in value:
        return False
    name, equals, after = value.partition("=")
    if not PATH_TEXT.fullmatch(after if equals else name):
        return False
    if equals and not PATH_TEXT.fullmatch(name):
        return False
    if value.startswith("-") and not equals:
        return False
    relative = any(
        not (os.path.isabs(each) or each == "~" or each.startswith("~/"))
        for each in _candidates(value)
    )
    return not relative or (bool(segment.cwds) and not segment.cwd_unknown)


class PathRules:
    """Applies the path rules of one policy to file-edit and shell calls."""

    def __init__(self, policy: GuardPolicy, protected: ProtectedSet, home: str) -> None:
        self.policy = policy
        self.protected = protected
        self.home = home
        self.stores = protected.select(credential_stores=True)
        self.others = protected.select(credential_stores=False)
        self.writers: dict[str, list[tuple[tuple[str, ...], ProtectedRoot]]] = {}
        for root in protected.roots:
            for entry in root.pattern.written_by:
                words = tuple(word.casefold() for word in entry.split())
                self.writers.setdefault(words[0], []).append((words[1:], root))
        self.write_commands, self.subcommand_writes = _split_entries(policy.write_commands)
        self.reads, self.subcommand_reads = _split_entries(policy.protected_path_read_commands)
        self.settings_keys = tuple((key, fold(key)) for key in policy.settings_keys)

    # File edits -------------------------------------------------------------

    def check_edit(self, paths: Iterable[str], cwd: str) -> PathFinding | None:
        """BR1.1: block an edit of a protected path, in any spelling.

        The path counts with its links followed and as written, so a link inside
        a protected folder is protected wherever it points: an edit through it
        would replace what the folder holds.
        """
        for path in paths:
            normal = normalise(path, cwd, self.home)
            entry = lexical(path, cwd, self.home)
            root = None if normal is None else self.protected.containing(normal, entry)
            if normal is None or root is not None:
                return PathFinding(PROTECTED_PATH, None if root is None else root.pattern.pattern)
        return None

    # Read tools -------------------------------------------------------------

    def check_read(
        self, path: str, cwd: str, *, recursive: bool, pattern: str | None = None
    ) -> PathFinding | None:
        """BR1.5 for the read tools: block a read in, or a search through, a credential store.

        ``path`` is the file or folder the tool reads. With ``recursive`` (``Grep``),
        a folder above a store is blocked too. A glob ``pattern`` (``Glob``) is taken
        under ``path``, and blocked when its fixed part, the folders before its
        first wildcard or brace, is in a store. A wildcard that may reach into a
        store passes, since Glob returns names only, as ``ls`` does.
        """
        base = absolute(path, cwd, self.home)
        if base is None:
            return PathFinding(CREDENTIAL_STORE)
        targets = [base]
        if pattern is not None:
            full = absolute(pattern, base, self.home)
            if full is None:
                return PathFinding(CREDENTIAL_STORE)
            targets.append(_fixed_part(full))
        for target in targets:
            normal = normalise(target, cwd, self.home)
            for root in self.stores:
                if normal is not None and (
                    root.contains(normal) or (recursive and root.is_below(normal))
                ):
                    return PathFinding(CREDENTIAL_STORE, root.pattern.pattern)
        return None

    # Shell ------------------------------------------------------------------

    def check_shell(self, segments: Sequence[CommandSegment]) -> PathFinding | None:
        """BR1.3 and BR1.5: block a shell command that names or may write a protected path."""
        views = [self._view(segment) for segment in walk(segments)]
        for view in views:
            store = self._credential_store(view)
            if store is not None:
                return PathFinding(CREDENTIAL_STORE, store.pattern.pattern)
        for view in views:
            finding = self._protected(view)
            if finding is not None:
                return finding
        return None

    def _view(self, segment: CommandSegment) -> _View:
        words = _words(segment)
        values = [text for word in words for text in word.values]
        values.extend(segment.write_targets)
        separators = _separator_words(segment)
        path_values = [
            text
            for index, word in enumerate(words)
            if index not in separators
            for text in word.values
        ]
        path_values.extend(segment.write_targets)
        texts = [fold(text) for text in values]
        free = [fold(text) for text in values if not _one_path(segment, text)]
        free.extend(fold(text[2:]) for text in values if text[:1] == "-" and text[1:2] != "-")
        inner = [fold(text) for word in words for text in word.texts]
        inner.extend(fold(text) for text in segment.data_texts)
        patterns = [normalise_pattern(each) for word in words for each in word.glob_patterns]
        return _View(
            segment=segment,
            texts=tuple(dict.fromkeys([*texts, *inner])),
            free_texts=tuple(dict.fromkeys([*free, *inner])),
            executable_text=fold(segment.executable),
            paths=self._paths(segment, path_values, normalise),
            entries=self._paths(segment, path_values, lexical),
            executable_paths=self._paths(
                segment, [segment.executable] if segment.executable else [], normalise
            ),
            patterns=tuple(dict.fromkeys(patterns)),
            relative=tuple(cwd_spellings(self.protected.roots, segment.cwds)),
        )

    def _paths(
        self,
        segment: CommandSegment,
        values: Iterable[str],
        resolve: Callable[[str, str, str], str | None],
    ) -> tuple[str, ...]:
        """Return each value's path parts made absolute by ``resolve``, from each cwd."""
        found: list[str] = []
        for text in values:
            for candidate in _candidates(text):
                if os.path.isabs(candidate) or candidate == "~" or candidate.startswith("~/"):
                    bases: Sequence[str] = ("/",)
                elif segment.cwd_unknown:
                    continue
                else:
                    bases = segment.cwds
                for base in bases:
                    normal = resolve(candidate, base, self.home)
                    if normal is not None:
                        found.append(normal)
        return tuple(dict.fromkeys(found))

    def _credential_store(self, view: _View) -> ProtectedRoot | None:
        relative = [pair for pair in view.relative if pair[0].credential_store]
        for text in (*view.texts, view.executable_text):
            root = named_in_text(text, self.stores, relative)
            if root is not None:
                return root
        segment = view.segment
        safe = segment.executable in ANCESTOR_SAFE_COMMANDS and not segment.path_changed
        for path in (*view.paths, *view.executable_paths):
            for root in self.stores:
                if root.contains(path) or (not safe and root.is_below(path)):
                    return root
        for pattern in view.patterns:
            for root in self.stores:
                reach = pattern_reach(pattern, root)
                if reach == "names" or (reach == "ancestor" and not safe):
                    return root
        return None

    def _protected(self, view: _View) -> PathFinding | None:
        segment = view.segment
        ran = self._program(view)
        if ran is not None:
            return ran
        written = self._writer(segment)
        if written is not None:
            return PathFinding(PROTECTED_PATH_SHELL, written)
        writes = self._writes(segment)
        named = self._named(view, writes)
        if named is not None and not (not writes and self._known_read(segment)):
            return PathFinding(PROTECTED_PATH_SHELL, named)
        if writes and self._unresolved_write(segment):
            return PathFinding(PROTECTED_PATH_SHELL)
        return None

    def _program(self, view: _View) -> PathFinding | None:
        """Return the block for running a protected program that is not runnable, if any."""
        segment = view.segment
        if "/" not in segment.executable:
            # A bare name is found on PATH, which holds no protected folder unless
            # the command changed it; a changed PATH may then find the program in
            # the protected folder the segment runs in.
            if segment.path_changed:
                for cwd in segment.cwds:
                    here = normalise(cwd, "/", self.home)
                    root = None if here is None else self._not_runnable(here)
                    if root is not None:
                        return PathFinding(PROTECTED_PATH_SHELL, root.pattern.pattern)
            return None
        if not view.executable_paths:
            return PathFinding(PROTECTED_PATH_SHELL)
        for path in view.executable_paths:
            root = self._not_runnable(path)
            if root is not None:
                return PathFinding(PROTECTED_PATH_SHELL, root.pattern.pattern)
        return None

    def _not_runnable(self, path: str) -> ProtectedRoot | None:
        """Return the protected path that holds ``path`` and is not runnable, if any.

        The deepest protected path that holds it decides, so a runnable entry
        inside a protected folder, such as ``/opt/homebrew/Cellar/uv/`` inside
        ``/opt/homebrew/``, lets its programs run.
        """
        holding = [root for root in self.others if root.contains(path)]
        if not holding:
            return None
        deepest = max(holding, key=lambda root: len(root.path))
        return None if deepest.pattern.runnable else deepest

    def _writer(self, segment: CommandSegment) -> str | None:
        """Return the pattern a ``writtenBy`` command writes without naming it, if any."""
        entries = self.writers.get(program(segment.executable))
        if not entries:
            return None

        def relevant(words: tuple[str, ...]) -> bool:
            return any(
                len(words) < len(entry) and entry[: len(words)] == words for entry, _ in entries
            )

        found = readings(
            segment.own_args,
            start=0,
            value_flags=frozenset(),
            max_words=max(len(entry) for entry, _ in entries),
            relevant=relevant,
            more_args=segment.args_from_input,
        )
        for reading in found:
            for entry, root in entries:
                if reading.words[: len(entry)] == entry:
                    return root.pattern.pattern
        return None

    def _named(self, view: _View, writes: bool) -> str | None:
        """Return the protected pattern or settings key the segment names, if any."""
        relative = [pair for pair in view.relative if not pair[0].credential_store]
        for text in view.texts:
            for key, folded in self.settings_keys:
                if folded in text:
                    return key
        for text in view.free_texts:
            root = named_in_text(text, self.others, relative)
            if root is not None:
                return root.pattern.pattern
        holding = [
            root
            for root in self.others
            for path in view.paths
            if root.contains(path) or (writes and root.is_below(path))
        ]
        holding.extend(
            root for root in self.others for entry in view.entries if root.contains_entry(entry)
        )
        if holding:
            return max(holding, key=lambda root: len(root.path)).pattern.pattern
        for pattern in view.patterns:
            for root in self.others:
                reach = pattern_reach(pattern, root)
                if reach == "names" or (reach == "ancestor" and writes):
                    return root.pattern.pattern
        return None

    def _write_command(self, segment: CommandSegment) -> bool:
        """Return True if the segment's command, or its subcommand, is a write command.

        A subcommand the guard cannot read before the command runs (``git $X``)
        counts as a write.
        """
        name = os.path.basename(segment.executable)
        if name in self.write_commands:
            return True
        writers = self.subcommand_writes.get(name)
        if writers is None:
            return False
        flags = self.policy.read_command_value_flags.get(name, ())
        subcommand = _subcommand(_values(segment), flags)
        return subcommand is None or subcommand in writers

    def _writes(self, segment: CommandSegment) -> bool:
        """Return True if the segment can write a file."""
        return (
            self._write_command(segment)
            or any(item.writes for item in segment.redirections)
            or bool(segment.write_targets)
        )

    def _unresolved_write(self, segment: CommandSegment) -> bool:
        """Return True if the guard cannot tell where a writing segment writes."""
        if segment.cwd_unknown:
            return True
        if self._write_command(segment) and (
            segment.args_from_input or any(word.unresolved for word in segment.args)
        ):
            return True
        for item in segment.redirections:
            if item.writes and (item.target is None or item.target.unresolved):
                return True
        return any(UNKNOWN in target for target in segment.write_targets)

    def _known_read(self, segment: CommandSegment) -> bool:
        """Return True if the segment is a read on the policy's list, run as such (BR1.3)."""
        executable = segment.executable
        if segment.path_changed or not executable or "/" in executable:
            return False
        if segment.env_assignments:
            # LESSOPEN, GIT_EXTERNAL_DIFF, GIT_CONFIG_* and the like make a reader run a command.
            return False
        values = _values(segment)
        denied = self.policy.read_command_denied_flags.get(executable, ())
        if denied and any(value is None or _is_denied(value, denied) for value in values):
            return False
        if executable in self.reads:
            return True
        allowed = self.subcommand_reads.get(executable)
        if allowed is None:
            return False
        flags = self.policy.read_command_value_flags.get(executable, ())
        return _subcommand(values, flags) in allowed


READ_PATTERN_MAGIC = frozenset("*?[{")
"""The characters that start the open part of a read tool's glob, braces included."""


def _fixed_part(pattern: str) -> str:
    """Return the folders of an absolute glob pattern before its first open part."""
    parts = pattern.split("/")
    for index, part in enumerate(parts):
        if READ_PATTERN_MAGIC & set(part):
            return "/".join(parts[:index]) or "/"
    return pattern


def _split_entries(entries: Iterable[str]) -> tuple[frozenset[str], dict[str, frozenset[str]]]:
    """Split a command list into plain commands and ``command subcommand`` entries."""
    plain: set[str] = set()
    subcommands: dict[str, set[str]] = {}
    for entry in entries:
        if " " in entry:
            command, subcommand = entry.split(" ", 1)
            subcommands.setdefault(command, set()).add(subcommand)
        else:
            plain.add(entry)
    return frozenset(plain), {key: frozenset(value) for key, value in subcommands.items()}


def _values(segment: CommandSegment) -> list[str | None]:
    """Return each argument's one value, or None where it has none or several."""
    return [
        None if word.unresolved or len(word.values) != 1 else word.values[0]
        for word in segment.args
    ]


def _is_denied(value: str, flags: Iterable[str]) -> bool:
    """Return True if ``value`` carries one of ``flags``.

    A flag matches itself, itself with ``=value``, and, when it is a short flag
    such as ``-o``, any cluster of short flags that holds its letter (``-Ro``,
    ``-ofile``). A flag that ends in ``*`` matches every word that starts with
    the text before it (``+*`` for ``less +command``).
    """
    for flag in flags:
        if flag.endswith("*"):
            if value.startswith(flag[:-1]):
                return True
            continue
        if value == flag or value.startswith(flag + "="):
            return True
        short = len(flag) == 2 and flag[0] == "-" and flag[1] != "-"
        if short and value.startswith("-") and not value.startswith("--") and flag[1] in value[1:]:
            return True
    return False


def _subcommand(values: Sequence[str | None], value_flags: Iterable[str]) -> str | None:
    """Return the first word after the global options, skipping the values they take.

    Return ``""`` when there is no subcommand, and None when a word before it is
    unknown until the command runs, so the subcommand cannot be told.
    """
    takes_value = frozenset(value_flags)
    index = 0
    while index < len(values):
        value = values[index]
        if value is None:
            return None
        if value in takes_value:
            index += 2
            continue
        if value.startswith("-"):
            index += 1
            continue
        return value
    return ""
