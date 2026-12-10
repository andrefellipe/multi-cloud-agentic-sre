"""The path rules: protected paths and credential stores (GC5, BR1.1 to BR1.5).

- **protected-path** (BR1.1): a file-edit call whose target, normalised, is a
  protected path or under a protected folder.
- **credential-store** (BR1.5, REQ-002.1): a shell segment that names a
  credential store in any spelling, whatever its command, reads included. A
  segment that names a folder above a credential store, such as ``~`` or
  ``~/.config``, counts too, unless its command only moves around or lists
  names (``cd``, ``ls``, ``echo`` and the others in
  :data:`ANCESTOR_SAFE_COMMANDS`), because a recursive read or copy of that
  folder reaches the store.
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

A segment names a path through its words, its redirection targets, the values
it gives to variables, its heredoc and here-string bodies, and the text of its
parameter expansions; the executable counts only for credential stores, so
running a protected tool such as ``tools/ci/check_pins.sh`` is not naming it.
"""

import os
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from sre_guard.model import CommandSegment, ExpandedWord, GuardPolicy
from sre_guard.paths import (
    UNKNOWN,
    ProtectedRoot,
    ProtectedSet,
    absolute,
    cwd_spellings,
    fold,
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


@dataclass(frozen=True, slots=True)
class PathFinding:
    """A path rule's block: the rule, and the protected pattern when there is one."""

    rule: str
    pattern: str | None = None


@dataclass(frozen=True, slots=True)
class _View:
    """What one segment names: folded texts, normalised paths and glob patterns."""

    segment: CommandSegment
    texts: tuple[str, ...]
    executable_text: str
    paths: tuple[str, ...]
    executable_paths: tuple[str, ...]
    patterns: tuple[str, ...]
    relative: tuple[tuple[ProtectedRoot, str], ...]


def _words(segment: CommandSegment) -> list[ExpandedWord]:
    words = [*segment.args, *segment.assignment_values]
    words.extend(item.target for item in segment.redirections if item.target is not None)
    return words


def _candidates(value: str) -> list[str]:
    """Return the parts of a word value that may be a path: the value and what follows '='."""
    found = [] if value.startswith("-") else [value]
    if "=" in value:
        after = value.split("=", 1)[1]
        if after:
            found.append(after)
    return [each for each in found if each and UNKNOWN not in each]


class PathRules:
    """Applies the path rules of one policy to file-edit and shell calls."""

    def __init__(self, policy: GuardPolicy, protected: ProtectedSet, home: str) -> None:
        self.policy = policy
        self.protected = protected
        self.home = home
        self.stores = protected.select(credential_stores=True)
        self.others = protected.select(credential_stores=False)
        self.write_commands, self.subcommand_writes = _split_entries(policy.write_commands)
        self.reads, self.subcommand_reads = _split_entries(policy.protected_path_read_commands)
        self.settings_keys = tuple((key, fold(key)) for key in policy.settings_keys)

    # File edits -------------------------------------------------------------

    def check_edit(self, paths: Iterable[str], cwd: str) -> PathFinding | None:
        """BR1.1: block an edit of a protected path, in any spelling."""
        for path in paths:
            normal = normalise(path, cwd, self.home)
            root = None if normal is None else self.protected.containing(normal)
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
        texts: list[str] = []
        for word in words:
            texts.extend(fold(value) for value in word.values)
            texts.extend(fold(text) for text in word.texts)
        texts.extend(fold(text) for text in segment.data_texts)
        texts.extend(fold(target) for target in segment.write_targets)
        values = [value for word in words for value in word.values]
        values.extend(segment.write_targets)
        patterns = [normalise_pattern(each) for word in words for each in word.glob_patterns]
        return _View(
            segment=segment,
            texts=tuple(dict.fromkeys(texts)),
            executable_text=fold(segment.executable),
            paths=self._paths(segment, values),
            executable_paths=self._paths(
                segment, [segment.executable] if segment.executable else []
            ),
            patterns=tuple(dict.fromkeys(patterns)),
            relative=tuple(cwd_spellings(self.protected.roots, segment.cwds)),
        )

    def _paths(self, segment: CommandSegment, values: Iterable[str]) -> tuple[str, ...]:
        found: list[str] = []
        for value in values:
            for candidate in _candidates(value):
                if os.path.isabs(candidate) or candidate == "~" or candidate.startswith("~/"):
                    bases: Sequence[str] = ("/",)
                elif segment.cwd_unknown:
                    continue
                else:
                    bases = segment.cwds
                for base in bases:
                    normal = normalise(candidate, base, self.home)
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
        writes = self._writes(segment)
        named = self._named(view, writes)
        if named is not None and not (not writes and self._known_read(segment)):
            return PathFinding(PROTECTED_PATH_SHELL, named)
        if writes and self._unresolved_write(segment):
            return PathFinding(PROTECTED_PATH_SHELL)
        return None

    def _named(self, view: _View, writes: bool) -> str | None:
        """Return the protected pattern or settings key the segment names, if any."""
        relative = [pair for pair in view.relative if not pair[0].credential_store]
        for text in view.texts:
            for key, folded in self.settings_keys:
                if folded in text:
                    return key
            root = named_in_text(text, self.others, relative)
            if root is not None:
                return root.pattern.pattern
        for path in view.paths:
            for root in self.others:
                if root.contains(path) or (writes and root.is_below(path)):
                    return root.pattern.pattern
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
