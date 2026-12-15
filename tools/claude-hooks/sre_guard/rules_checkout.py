"""The live checkout: commands that rewrite it without naming a path (REQ-002.1, REQ-014.1).

The project root is the guard's own checkout: Claude Code loads its settings
and this guard from it, and CI runs from it. A git command that switches its
branch or rewrites its working tree from another commit, branch or stash
would replace ``.claude/``, ``tools/claude-hooks/`` or ``.github/`` with that
copy without naming one of them; so would a patch or an archive unpacked into
it. This rule blocks them as ``live-checkout``:

- **git, in the live checkout**: ``checkout``, ``switch``, ``reset``,
  ``merge``, ``pull``, ``rebase``, ``cherry-pick``, ``revert``, ``am``,
  ``restore``, ``read-tree``, ``checkout-index``, ``clean``, ``bisect`` and
  ``sparse-checkout`` in every form; ``apply`` but with ``--check``,
  ``--stat``, ``--numstat`` or ``--summary`` and no ``--apply``; ``stash``
  but ``list`` and ``show`` (the stash stack is shared by every worktree);
  ``submodule update``. git runs in the live checkout when the folder it works
  in, the segment's working directory after each ``-C``, is in the project but
  not inside a repository or worktree under ``build/``: a folder under
  ``build/`` that is not one (``build/scratch``) is the checkout to git. It
  counts as live, too, when the folder cannot be known, or when ``--git-dir``,
  ``--work-tree``, ``-c core.worktree`` or a ``GIT_DIR``-like variable points
  git elsewhere. A ``-c`` or ``--config-env`` that defines an alias, or that
  the guard cannot read, blocks any git command, since the subcommand is then
  not the word the guard reads.
- **git worktree** ``add`` or ``move`` to a place in the project outside
  ``build/``, or in or above a protected path, or to one it cannot know.
- **patches and archives**: ``patch``, and the extraction of ``tar``,
  ``bsdtar``, ``gtar`` (``-x``, ``--extract``), ``unzip``, ``ditto -x`` and
  ``cpio`` (``-i``, ``-p``), into a place in the project outside ``build/``,
  in or above a protected path, or one the guard cannot know: the working
  directory, or the place ``-C``, ``-d``, ``-D``, ``--directory`` or the last
  operand gives.
- setting or exporting ``GIT_DIR``, ``GIT_WORK_TREE``, ``GIT_INDEX_FILE`` or
  ``GIT_COMMON_DIR``, which would point a later git command at the checkout.

A word the guard cannot know, where it could change the decision, raises
:class:`~sre_guard.commands.UnreadableError`.
"""

import os
from collections.abc import Sequence

from sre_guard.commands import (
    Command,
    UnreadableError,
    flag_with_value,
    leading_words,
    value,
    values,
)
from sre_guard.model import CommandSegment, ExpandedWord
from sre_guard.paths import UNKNOWN, ProtectedSet, absolute, fold
from sre_guard.rules_credentials import DECLARERS, GIT_VALUE_FLAGS

GIT_REWRITES = frozenset(
    {
        "checkout",
        "switch",
        "reset",
        "merge",
        "pull",
        "rebase",
        "cherry-pick",
        "revert",
        "am",
        "restore",
        "read-tree",
        "checkout-index",
        "clean",
        "bisect",
        "sparse-checkout",
    }
)
"""git subcommands that rewrite the working tree or move its branch, in every form."""
APPLY_READS = frozenset({"--check", "--stat", "--numstat", "--summary"})
"""``git apply`` flags that only report, unless ``--apply`` comes with them."""
STASH_READS = frozenset({"list", "show"})
WORKTREE_VALUE_FLAGS = frozenset({"-b", "-B", "--reason"})
GIT_LOCATIONS = frozenset({"GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR"})
"""Variables that point git at another repository, working tree or index."""
SETTERS = DECLARERS - {"unset"}

TARS = frozenset({"tar", "bsdtar", "gtar"})
UNZIP_READS = frozenset("ltpcvzZ")
"""unzip's letters that list, test or print rather than write."""
DITTO_VALUE_FLAGS = frozenset({"--arch", "--bom", "--zlibcompressionlevel"})
CPIO_VALUE_FLAGS = frozenset(
    {"-C", "-D", "-E", "-F", "-H", "-I", "-M", "-O", "-R", "--directory", "--format", "--file"}
)


class CheckoutRules:
    """Judges whether a command rewrites the live checkout or unpacks into a protected place."""

    def __init__(self, protected: ProtectedSet, project_root: str, home: str) -> None:
        self.protected = protected
        self.home = home
        self.project = os.path.realpath(project_root)
        self.folded_project = fold(self.project)
        self.folded_build = fold(os.path.join(self.project, "build"))
        self.folded_git = fold(os.path.join(self.project, ".git"))

    def check(self, command: Command) -> bool:
        """Return True if the command rewrites the live checkout or unpacks into it."""
        name = command.name
        if name == "git":
            return self._git(command)
        if GIT_LOCATIONS & set(command.segment.env_assignments):
            return True
        if name in SETTERS:
            return any(_declares(word) for word in command.args)
        if name == "patch":
            return self._lands(command.segment, _patch_places(values(command.args)))
        if name in TARS:
            places = _tar_places(values(command.args))
            return places is not None and self._lands(command.segment, places)
        if name == "unzip":
            places = _unzip_places(values(command.args))
            return places is not None and self._lands(command.segment, places)
        if name == "ditto":
            places = _ditto_places(values(command.args))
            return places is not None and self._lands(command.segment, places)
        if name == "cpio":
            places = _cpio_places(values(command.args))
            return places is not None and self._lands(command.segment, places)
        return False

    # git ------------------------------------------------------------------

    def _git(self, command: Command) -> bool:
        segment = command.segment
        args = command.args
        changes: list[str | None] = []
        elsewhere = bool(GIT_LOCATIONS & set(segment.env_assignments))
        index = 0
        subcommand: str | None = None
        while index < len(args):
            word = args[index]
            text = value(word)
            if text is None:
                if not flag_with_value(word):
                    raise UnreadableError("a git word is not known before the command runs")
                text = word.raw
            elif not text.startswith("-") or text == "-":
                subcommand = text.casefold()
                break
            name, equals, attached = text.partition("=")
            following = value(args[index + 1]) if index + 1 < len(args) else None
            if name == "-C":
                changes.append(following)
            elif name in ("--git-dir", "--work-tree"):
                elsewhere = True
            elif name in ("-c", "--config-env"):
                effect = _setting(attached if equals else following or UNKNOWN)
                if effect == "subcommand":
                    return True
                elsewhere = elsewhere or effect == "worktree"
            index += 2 if "=" not in text and text in GIT_VALUE_FLAGS else 1
        if subcommand is None:
            return False
        rest = args[index + 1 :]
        folders = self._folders(segment, changes)
        if subcommand == "worktree":
            return self._worktree(folders, rest)
        if not _rewrites(subcommand, rest):
            return False
        return elsewhere or any(self._live(folder) for folder in folders)

    def _folders(self, segment: CommandSegment, changes: Sequence[str | None]) -> list[str | None]:
        """Return each folder git works in, after its -C changes; None for an unknown one."""
        if segment.cwd_unknown or not segment.cwds:
            return [None]
        found: list[str | None] = []
        for cwd in segment.cwds:
            place: str | None = cwd
            for change in changes:
                if change == "":
                    continue
                place = (
                    None if place is None or change is None else absolute(change, place, self.home)
                )
            found.append(place)
        return found

    def _worktree(self, folders: Sequence[str | None], rest: tuple[ExpandedWord, ...]) -> bool:
        """Return True for ``worktree add`` or ``move`` to a place it may not go."""
        verb = leading_words(rest, 1)
        if not verb or verb[0] not in ("add", "move"):
            return False
        operands = _operands(values(rest), WORKTREE_VALUE_FLAGS)
        wanted = 1 if verb[0] == "add" else 2
        if len(operands) <= wanted:
            return False
        target = operands[wanted]
        for folder in folders:
            place = None if folder is None else absolute(target, folder, self.home)
            if place is None or self._blocked_place(place):
                return True
        return False

    def _live(self, folder: str | None) -> bool:
        """Return True if git working in ``folder`` would work on the live checkout."""
        if folder is None:
            return True
        real = os.path.realpath(folder)
        folded = fold(real)
        if folded != self.folded_project and not folded.startswith(self.folded_project + "/"):
            return False
        if not folded.startswith(self.folded_build + "/"):
            return True
        current = real
        while not os.path.lexists(current):
            current = os.path.dirname(current)
        while fold(current).startswith(self.folded_build + "/"):
            marker = os.path.join(current, ".git")
            if os.path.lexists(marker):
                verdict = self._repository(marker)
                if verdict is not None:
                    return verdict
            current = os.path.dirname(current)
        return True

    def _repository(self, marker: str) -> bool | None:
        """Judge the ``.git`` git finds under ``build/``: True when it works on the live
        checkout, False when it is a worktree or repository of its own, and None when it
        is not a repository, so git goes on looking in the folders above."""
        if os.path.isdir(marker):
            head = os.path.isfile(os.path.join(marker, "HEAD"))
            objects = os.path.isdir(os.path.join(marker, "objects")) or os.path.isfile(
                os.path.join(marker, "commondir")
            )
            if not (head and objects):
                return None
            git_dir = marker
        else:
            pointed = _read(marker)
            if pointed is None or not pointed.startswith("gitdir:"):
                return True
            git_dir = os.path.join(os.path.dirname(marker), pointed[len("gitdir:") :].strip())
        folded = fold(os.path.realpath(git_dir))
        if folded.startswith(self.folded_git + "/worktrees/"):
            return False
        if folded == self.folded_git or folded.startswith(self.folded_git + "/"):
            return True
        return _sets_worktree(os.path.realpath(git_dir))

    # Places ---------------------------------------------------------------

    def _lands(self, segment: CommandSegment, places: Sequence[str]) -> bool:
        """Return True if files land in the live checkout, a protected place or an unknown one.

        ``places`` are the folders the command changes to in turn, each from the
        one before; with none, the files land in the working directory.
        """
        if segment.cwd_unknown or not segment.cwds:
            return True
        for cwd in segment.cwds:
            place: str | None = cwd
            reached = [] if places else [cwd]
            for each in places:
                place = None if place is None else absolute(each, place, self.home)
                if place is None:
                    return True
                reached.append(place)
            if any(self._blocked_place(each) for each in reached):
                return True
        return False

    def _blocked_place(self, place: str) -> bool:
        """Return True for the live checkout outside ``build/``, and in or above a protected
        path, where unpacked files would replace protected ones. ``place`` is absolute."""
        normal = fold(os.path.realpath(place))
        entry = fold(os.path.normpath(place))
        project = self.folded_project
        build = self.folded_build
        in_project = normal == project or normal.startswith(project + "/")
        in_build = normal == build or normal.startswith(build + "/")
        if in_project and not in_build:
            return True
        return any(
            root.contains(normal) or root.contains_entry(entry) or root.is_below(normal)
            for root in self.protected.roots
        )


def _rewrites(subcommand: str, rest: tuple[ExpandedWord, ...]) -> bool:
    """Return True if a git subcommand with its words rewrites the working tree."""
    if subcommand in GIT_REWRITES:
        return True
    if subcommand == "apply":
        words = [word.casefold() for word in values(rest)]
        return "--apply" in words or not any(word in APPLY_READS for word in words)
    if subcommand == "stash":
        verb = leading_words(rest, 1)
        return not verb or verb[0] not in STASH_READS
    if subcommand == "submodule":
        verb = leading_words(rest, 1)
        return bool(verb) and verb[0] == "update"
    return False


def _setting(setting: str) -> str | None:
    """Return what a ``-c`` or ``--config-env`` setting changes: ``"subcommand"`` for an
    alias or a setting the guard cannot read, ``"worktree"`` for ``core.worktree``."""
    key = setting.split("=", 1)[0].casefold()
    if key.startswith("alias.") or UNKNOWN in key:
        return "subcommand"
    return "worktree" if key == "core.worktree" else None


def _declares(word: ExpandedWord) -> bool:
    """Return True if an ``export``-like word sets or names a git location variable."""
    text = value(word)
    return (word.raw if text is None else text).split("=", 1)[0] in GIT_LOCATIONS


def _operands(words: Sequence[str], value_flags: frozenset[str]) -> list[str]:
    """Return the words that are not flags or flags' values, after a ``--`` too."""
    found: list[str] = []
    index = 0
    while index < len(words):
        word = words[index]
        if word == "--":
            found.extend(words[index + 1 :])
            break
        if word.startswith("-") and word != "-":
            index += 2 if "=" not in word and word.casefold() in value_flags else 1
            continue
        found.append(word)
        index += 1
    return found


def _patch_places(words: Sequence[str]) -> list[str]:
    """Return the folders ``patch`` changes to (``-d``, ``--directory``)."""
    places: list[str] = []
    for index, word in enumerate(words):
        if word in ("-d", "--directory"):
            if index + 1 >= len(words):
                raise UnreadableError("patch's folder is not given")
            places.append(words[index + 1])
        elif word.startswith("--directory="):
            places.append(word.split("=", 1)[1])
        elif word.startswith("-d") and not word.startswith("--"):
            places.append(word[2:])
    return places


def _tar_places(words: Sequence[str]) -> list[str] | None:
    """Return the folders tar extracts into, or None when it does not extract.

    An unknown place (a bundled ``C``, ``-P`` for absolute names) raises.
    """
    extracts = False
    unknown = False
    places: list[str] = []
    for index, word in enumerate(words):
        following = words[index + 1] if index + 1 < len(words) else ""
        if index == 0 and not word.startswith("-"):
            extracts = "x" in word
            unknown = "C" in word or "P" in word
            continue
        if word.startswith("--"):
            name, _, attached = word.partition("=")
            if name in ("--extract", "--get"):
                extracts = True
            elif name in ("--to-stdout", "--to-command"):
                return None
            elif name == "--absolute-names":
                unknown = True
            elif name in ("--directory", "--cd"):
                place = attached or following
                unknown = unknown or not place
                places.append(place)
            continue
        if not word.startswith("-") or word == "-":
            continue
        letters = word[1:]
        extracts = extracts or "x" in letters
        if "O" in letters:
            return None
        unknown = unknown or "P" in letters
        if letters.startswith("C"):
            place = letters[1:] or following
            unknown = unknown or not place
            places.append(place)
        elif "C" in letters:
            unknown = True
    if not extracts:
        return None
    if unknown:
        raise UnreadableError("tar's folder, or its names, are not known before it runs")
    return places


def _unzip_places(words: Sequence[str]) -> list[str] | None:
    """Return the folder unzip extracts into, or None when it only lists, tests or prints."""
    places: list[str] = []
    for index, word in enumerate(words):
        if not word.startswith("-") or word.startswith("--") or word == "-":
            continue
        letters = word[1:]
        if UNZIP_READS & set(letters.split("d", 1)[0]):
            return None
        if "d" in letters:
            attached = letters.split("d", 1)[1]
            place = attached or (words[index + 1] if index + 1 < len(words) else "")
            if not place:
                raise UnreadableError("unzip's folder is not given")
            places.append(place)
    return places[-1:]


def _ditto_places(words: Sequence[str]) -> list[str] | None:
    """Return the folder ``ditto -x`` extracts into, its last operand; None without -x."""
    if not any(
        word.startswith("-") and not word.startswith("--") and "x" in word for word in words
    ):
        return None
    operands = _operands(words, DITTO_VALUE_FLAGS)
    if not operands:
        raise UnreadableError("ditto's folder is not given")
    return [operands[-1]]


def _cpio_places(words: Sequence[str]) -> list[str] | None:
    """Return the folder cpio writes into: ``-D`` for ``-i``, the operand for ``-p``."""
    short = "".join(
        word[1:] for word in words if word.startswith("-") and not word.startswith("--")
    )
    extracts = "i" in short or "--extract" in words
    passes = "p" in short or "--pass-through" in words
    if not (extracts or passes):
        return None
    places: list[str] = []
    for index, word in enumerate(words):
        if word in ("-D", "--directory"):
            if index + 1 >= len(words):
                raise UnreadableError("cpio's folder is not given")
            places.append(words[index + 1])
        elif word.startswith("--directory="):
            places.append(word.split("=", 1)[1])
    if passes:
        operands = _operands(words, CPIO_VALUE_FLAGS)
        if not operands:
            raise UnreadableError("cpio's folder is not given")
        places = [operands[-1]]
    return places


def _read(path: str) -> str | None:
    """Return the first line of a small file, or None when it cannot be read."""
    try:
        with open(path, "rb") as handle:
            data = handle.read(4096)
    except OSError:
        return None
    return data.decode("utf-8", errors="replace").splitlines()[0] if data else ""


def _sets_worktree(git_dir: str) -> bool:
    """Return True if a repository's configuration moves its working tree (core.worktree),
    or cannot be read; a repository of its own under build/ otherwise works on itself."""
    configs = [os.path.join(git_dir, "config"), os.path.join(git_dir, "config.worktree")]
    common = _read(os.path.join(git_dir, "commondir"))
    if common:
        configs.append(os.path.join(git_dir, common.strip(), "config"))
    for config in configs:
        if not os.path.lexists(config):
            continue
        try:
            with open(config, "rb") as handle:
                text = handle.read(1_000_000).decode("utf-8", errors="replace")
        except OSError:
            return True
        for line in text.splitlines():
            if line.strip().casefold().replace(" ", "").startswith("worktree="):
                return True
    return False
