"""Path normalisation and the protected set (SD-3, BR1.2).

Both sides of every comparison are normalised the same way:

1. ``~`` is expanded to the home directory;
2. a relative path is joined to the working directory;
3. ``.`` and ``..`` are resolved and symbolic links followed, as far as the
   path exists (``os.path.realpath``), so a path that does not exist yet is
   judged by its nearest existing parent;
4. the result is put in Unicode NFC form and case-folded, because the default
   macOS file system ignores case.

A protected path is named by a path that is the protected path itself or, for
a folder, anything under it. A path that is an ancestor of a protected path is
reported separately, because deleting or copying an ancestor reaches the
protected path too.

A protected path is also named in text, such as an interpreter's inline code
or a heredoc body, when one of its spellings appears there with no letter,
digit, ``.``, ``_`` or ``-`` on either side: its absolute path, its path
relative to the project root or the home directory, or its path relative to
the directory the command runs in.
"""

import os
import unicodedata
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from fnmatch import fnmatchcase

from sre_guard.model import PathPattern, PathScope

UNKNOWN = "\x00"
"""Stands for a part of a shell word the guard cannot know without running the command."""


def fold(text: str) -> str:
    """Return ``text`` in NFC form, case-folded, for comparisons that ignore case."""
    return unicodedata.normalize("NFC", text).casefold()


def absolute(path: str, cwd: str, home: str) -> str | None:
    """Return ``path`` made absolute, with ``~`` expanded, or None if it holds an unknown part."""
    if not path or UNKNOWN in path:
        return None
    if path == "~" or path.startswith("~/"):
        path = home + path[1:]
    if not os.path.isabs(path):
        path = os.path.join(cwd, path)
    return path


def normalise(path: str, cwd: str, home: str) -> str | None:
    """Return the resolved, case-folded form of ``path``, or None if it cannot be known."""
    joined = absolute(path, cwd, home)
    if joined is None:
        return None
    return fold(os.path.realpath(joined))


def _is_name_char(char: str) -> bool:
    return char.isalnum() or char in "._-"


def mentions(text: str, spelling: str) -> bool:
    """Return True if ``spelling`` appears in ``text`` as a whole path, not inside a longer name."""
    start = 0
    while True:
        index = text.find(spelling, start)
        if index < 0:
            return False
        end = index + len(spelling)
        before = text[index - 1] if index > 0 else ""
        after = text[end] if end < len(text) else ""
        if not (before and _is_name_char(before)) and not (after and _is_name_char(after)):
            return True
        start = index + 1


def _under(path: str, root: str) -> bool:
    """Return True if ``path`` is strictly under ``root``; both are normalised."""
    prefix = root if root.endswith("/") else root + "/"
    return path.startswith(prefix)


def lexical(path: str, cwd: str, home: str) -> str | None:
    """Return ``path`` made absolute and folded, with ``.`` and ``..`` resolved as text.

    Unlike :func:`normalise`, no link is followed: the result names the folder
    entry itself, so a link inside a protected folder that points outside it is
    still inside the folder.
    """
    joined = absolute(path, cwd, home)
    if joined is None:
        return None
    return fold(os.path.normpath(joined))


@dataclass(frozen=True, slots=True)
class ProtectedRoot:
    """One protected path, normalised, with the spellings searched for in text.

    ``path`` is the protected path with its links followed; ``written`` is the
    path as the policy writes it, made absolute, with no link followed.
    """

    pattern: PathPattern
    path: str
    spellings: tuple[str, ...]
    written: str = ""

    @property
    def credential_store(self) -> bool:
        return self.pattern.credential_store

    def contains(self, path: str) -> bool:
        """Return True if the normalised ``path`` is this path or, for a folder, under it."""
        return path == self.path or (self.pattern.is_folder and _under(path, self.path))

    def contains_entry(self, entry: str) -> bool:
        """Return True if the :func:`lexical` ``entry`` is this path or lies in this folder."""
        return any(
            entry == base or (self.pattern.is_folder and _under(entry, base))
            for base in (self.path, self.written)
            if base
        )

    def is_below(self, path: str) -> bool:
        """Return True if the normalised ``path`` is an ancestor of this protected path."""
        return _under(self.path, path)


class ProtectedSet:
    """The policy's protected paths, normalised against one project root and one home."""

    def __init__(self, patterns: Sequence[PathPattern], project_root: str, home: str) -> None:
        bases = {PathScope.PROJECT: project_root, PathScope.HOME: home, PathScope.ABSOLUTE: "/"}
        roots = []
        for pattern in patterns:
            configured = os.path.normpath(os.path.join(bases[pattern.scope], pattern.body))
            resolved = fold(os.path.realpath(configured))
            spellings = {resolved, fold(configured)}
            if pattern.scope is not PathScope.ABSOLUTE:
                spellings.add(fold(pattern.body))
            ordered = tuple(sorted(spellings, key=lambda text: (-len(text), text)))
            roots.append(ProtectedRoot(pattern, resolved, ordered, fold(configured)))
        self.roots: tuple[ProtectedRoot, ...] = tuple(roots)

    def select(self, *, credential_stores: bool) -> tuple[ProtectedRoot, ...]:
        """Return the credential stores, or the protected paths that are not credential stores."""
        return tuple(root for root in self.roots if root.credential_store == credential_stores)

    def containing(self, path: str, entry: str | None = None) -> ProtectedRoot | None:
        """Return the protected path that holds the normalised ``path``, if any.

        With ``entry``, the same path in :func:`lexical` form, a protected folder
        that holds the folder entry itself counts too, as for a link in it.
        """
        for root in self.roots:
            if root.contains(path) or (entry is not None and root.contains_entry(entry)):
                return root
        return None


GLOB_MAGIC = frozenset("*?[")


def normalise_pattern(pattern: str) -> str:
    """Resolve the folders of an absolute glob pattern up to its first wildcard, and fold it."""
    parts = os.path.normpath(pattern).split("/")
    for index, part in enumerate(parts):
        if GLOB_MAGIC & set(part):
            fixed = os.path.realpath("/".join(parts[:index]) or "/")
            return fold("/".join([fixed.rstrip("/"), *parts[index:]]))
    return fold(os.path.realpath(pattern))


def pattern_reach(pattern: str, root: ProtectedRoot) -> str:
    """Say how a normalised absolute glob pattern reaches ``root``.

    Returns ``"names"`` when the pattern can match the protected path or, for a
    folder, something under it; ``"ancestor"`` when it can match a folder above
    it; and ``""`` when it cannot reach it. A ``**`` matches any depth, as in zsh.
    """
    wanted = pattern.split("/")[1:]
    target = root.path.split("/")[1:]
    if any("**" in part for part in wanted):
        first = next(index for index, part in enumerate(wanted) if "**" in part)
        prefix = "/" + "/".join(wanted[:first])
        reachable = root.path.startswith(prefix) or prefix.startswith(root.path + "/")
        return "names" if reachable else ""
    for want, have in zip(wanted, target, strict=False):
        if not fnmatchcase(have, want):
            return ""
    if len(wanted) == len(target):
        return "names"
    if len(wanted) > len(target):
        return "names" if root.pattern.is_folder else ""
    return "ancestor"


def cwd_spellings(
    roots: Iterable[ProtectedRoot], cwds: Iterable[str]
) -> list[tuple[ProtectedRoot, str]]:
    """Return each protected path's spelling relative to each working directory it is under."""
    found = []
    for cwd in cwds:
        base = fold(os.path.realpath(cwd))
        for root in roots:
            if _under(root.path, base):
                found.append((root, root.path[len(base.rstrip("/")) + 1 :]))
    return found


def named_in_text(
    text: str, roots: Iterable[ProtectedRoot], relative: Sequence[tuple[ProtectedRoot, str]] = ()
) -> ProtectedRoot | None:
    """Return a protected path that the folded ``text`` names in one of its spellings.

    When several do, the surest spelling decides which is reported: an absolute
    spelling, then one relative to a known working directory (``relative``),
    then a bare name such as ``.claude``, which could belong to the project or
    the home; within each, the longest. So ``~/.claude/CLAUDE.md`` is reported
    as that file, not as the project's ``.claude/``, and ``.claude/hooks/x`` run
    in the project as the project's ``.claude/``, not as ``~/.claude/hooks/``.
    """
    roots = tuple(roots)
    absolute_spellings = [
        (root, spelling) for root in roots for spelling in root.spellings if spelling[:1] == "/"
    ]
    bare = [
        (root, spelling) for root in roots for spelling in root.spellings if spelling[:1] != "/"
    ]
    for pairs in (absolute_spellings, relative, bare):
        best: ProtectedRoot | None = None
        longest = 0
        for root, spelling in pairs:
            if len(spelling) > longest and mentions(text, spelling):
                best, longest = root, len(spelling)
        if best is not None:
            return best
    return None
