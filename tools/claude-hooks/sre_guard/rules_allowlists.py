"""The allow-list rules: a tool the agent may run only with a listed first word (LSD-5).

Today the policy holds one, ``lab-tool-write``: u3's lab tool, the script
``tools/lab/labctl.py`` and its package ``sre_lab``, may be run with ``status``,
``-h`` or ``--help`` first, and with nothing else (BR8.2, REQ-011.4). Its writing
commands are the human's, and a command the tool gains later stays blocked
until the policy names it.

**When a segment runs the tool.** The rule reads what each segment finally runs,
through ``uv run``, ``uvx`` and a Python interpreter (``launchers``), after the
analyser has unwrapped the shell's own wrappers and nested commands. What a
launcher starts is also a segment of its own (``shell``), in the folder
``uv run --directory`` gives, which the rule reads in turn. It is the
tool when the program, or the script Python runs, names it at any path: the
path's last part is a listed script or program (``labctl.py``, ``labctl``), or
such a name or the package without ``.py``, or a folder on the path is the
package (``tools/lab/sre_lab/__main__.py``); or when a module names it: any of
its dotted parts is the package or a script's or program's name (``-m sre_lab``,
``-m tools.lab.labctl``). A script's path, and a program's path with a ``/``,
are read from each folder the segment runs in, so ``python3 __main__.py`` inside
the package's folder counts; only the part below the project root is compared,
so a folder above the checkout never names the tool. Names are compared
ignoring case and the difference between ``-`` and ``_``. A path that another
program only reads, such as ``cat tools/lab/labctl.py`` or ``uv run ruff check
tools/lab``, does not count.

**The first word.** The first word after the tool's name decides, compared
exactly with the list: anything else, a flag before it (``labctl.py --verbose
status``) or no word at all is blocked.

**What else it reads, as the stricter reading of LSD-5.** Where a program runs
Python named in its words, the rule cannot tell the tool's first word there, so
it searches those words for the tool's names and blocks when it finds one:

- Python code: ``-c``'s code and the words after it, and the code a Python
  with no script reads from a heredoc or here-string;
- the standard library's runners of a script or module (``pdb``, ``cProfile``,
  ``profile``, ``trace``, ``timeit``) and ``coverage``;
- a shell or a wrapper that a launcher starts (``uv run bash -c '...'``,
  ``uv run env X=1 ...``): the analyser unwraps it in the launched segment too,
  but the launcher's own segment is still searched, the stricter reading.

A word the guard cannot know where it could name the tool, or be its first
word, raises :class:`~sre_guard.commands.UnreadableError`, and the caller
blocks it as ``unparsed-command``. So do the words xargs or ``find -exec`` add
where they could, ``find``'s ``{}``, which stands for a path found at run time,
and a relative script path after a ``cd`` the analyser cannot follow.
"""

import posixpath
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Self

from sre_guard.commands import (
    SHELLS,
    SOURCES,
    Command,
    UnreadableError,
    flag_with_value,
    program,
    value,
)
from sre_guard.launchers import Launch, LaunchKind, final_launches, start_of
from sre_guard.model import CommandAllowList, CommandSegment, ExpandedWord, GuardPolicy

TOKEN = re.compile(r"[A-Za-z0-9_.~/-]+")
"""The words of a text that could name a path or a module."""

RUNNER_MODULES = frozenset({"pdb", "cprofile", "profile", "trace", "timeit", "coverage"})
"""Modules that run a Python script, module or code named in their words (case-folded)."""

RUNNER_PROGRAMS = frozenset({"coverage"})

WRAPPERS = (
    SHELLS
    | SOURCES
    | frozenset(
        {
            "env",
            "nohup",
            "builtin",
            "noglob",
            "nocorrect",
            "repeat",
            "command",
            "exec",
            "eval",
            "time",
            "timeout",
            "nice",
            "stdbuf",
            "sudo",
            "xargs",
            "find",
        }
    )
)
"""The shells and wrappers the analyser unwraps; a launcher's segment searches their words."""

FIND_PATH = "{}"
"""What ``find -exec`` replaces with each path it finds."""

UNKNOWN = "\x00"


def _fold(name: str) -> str:
    return name.casefold().replace("-", "_")


@dataclass(frozen=True, slots=True)
class AllowListTool:
    """One allow-list, with its names folded for matching."""

    rule: str
    allowed: frozenset[str]
    files: frozenset[str]
    """Whole file names: the scripts and the programs (``labctl.py``, ``labctl``)."""
    names: frozenset[str]
    """Names without ``.py``: the scripts', the programs' and the packages'."""
    packages: frozenset[str]

    @classmethod
    def of(cls, entry: CommandAllowList) -> Self:
        scripts = {_fold(name) for name in entry.scripts}
        programs = {_fold(name) for name in entry.programs}
        packages = frozenset(_fold(name) for name in entry.modules)
        stems = {name.removesuffix(".py") for name in scripts}
        return cls(
            rule=entry.rule,
            allowed=frozenset(entry.allowed_first_words),
            files=frozenset(scripts | programs),
            names=frozenset(stems | programs | packages),
            packages=packages,
        )

    def names_path(self, path: str) -> bool:
        """Return True if ``path`` is the tool's script, program or package, at any path."""
        parts = [_fold(part) for part in path.split("/") if part not in ("", ".", "..")]
        if not parts:
            return False
        last = parts[-1]
        if last in self.files or last.removesuffix(".py") in self.names:
            return True
        return any(part in self.packages for part in parts[:-1])

    def names_module(self, module: str) -> bool:
        """Return True if one of the dotted parts of ``module`` is one of the tool's names."""
        return any(_fold(part) in self.names for part in module.split("."))

    def named_in(self, text: str) -> bool:
        """Return True if a word of ``text`` names the tool, as a path or as a module."""
        return any(
            self.names_path(token) or self.names_module(token) for token in TOKEN.findall(text)
        )


class AllowListRules:
    """Judges every reading of what a segment runs against the policy's allow-lists."""

    def __init__(self, policy: GuardPolicy, project_root: str) -> None:
        self.tools = tuple(AllowListTool.of(entry) for entry in policy.command_allow_lists)
        self.max_depth = policy.limits.max_nesting
        self.root = posixpath.normpath(project_root)

    def check(self, command: Command) -> str | None:
        """Return the rule of the allow-list that blocks ``command``, or None."""
        if not self.tools:
            return None
        segment = command.segment
        launches = final_launches(
            start_of(command),
            more=segment.args_from_input,
            stdin=segment.data_texts,
            max_depth=self.max_depth,
        )
        for launch in launches:
            for tool in self.tools:
                if self._blocks(tool, launch, segment):
                    return tool.rule
        return None

    def _blocks(self, tool: AllowListTool, launch: Launch, segment: CommandSegment) -> bool:
        """Return True if ``launch`` runs ``tool`` with a first word its list does not hold."""
        more = segment.args_from_input
        target = launch.target
        if target is None or launch.kind is LaunchKind.CODE:
            words = launch.args if target is None else (target, *launch.args)
            return _search(tool, words, launch.stdin, more)
        if self._names(tool, target, launch.kind, segment):
            return not _first_word_allowed(tool, launch.args, more)
        name = value(target)
        if name is None:
            return False
        if launch.kind is LaunchKind.MODULE:
            runner = name.split(".")[0].casefold() in RUNNER_MODULES
        elif launch.kind is LaunchKind.PROGRAM:
            name = program(name)
            runner = name in RUNNER_PROGRAMS or (launch.depth > 0 and name in WRAPPERS)
        else:
            runner = False
        return runner and _search(tool, launch.args, (), more)

    def _names(
        self, tool: AllowListTool, word: ExpandedWord, kind: LaunchKind, segment: CommandSegment
    ) -> bool:
        """Return True if a value of ``word`` names the tool; raise if an unknown one could."""
        unknown = word.unresolved or not word.values
        for raw in word.values:
            if UNKNOWN in raw or (segment.args_from_input and FIND_PATH in raw):
                unknown = True
            text = raw.replace(UNKNOWN, " ")
            if kind is LaunchKind.MODULE:
                if tool.names_module(text):
                    return True
                continue
            paths, folder_unknown = self._paths(text, kind, segment)
            unknown = unknown or folder_unknown
            if any(tool.names_path(path) for path in paths):
                return True
        if unknown:
            raise UnreadableError("the program or module is not known before the command runs")
        return False

    def _paths(
        self, text: str, kind: LaunchKind, segment: CommandSegment
    ) -> tuple[list[str], bool]:
        """Return the paths a program or script word names, below the project root.

        A bare program name is found on PATH, so it is read as written. Also
        return True when the word is relative to a folder the guard cannot know.
        """
        if text.startswith("/"):
            return [self._below_root(posixpath.normpath(text))], False
        if kind is LaunchKind.PROGRAM and "/" not in text:
            return [text], False
        if segment.cwd_unknown or not segment.cwds:
            return [text], True
        return [
            self._below_root(posixpath.normpath(posixpath.join(cwd, text))) for cwd in segment.cwds
        ], False

    def _below_root(self, path: str) -> str:
        """Return ``path`` relative to the project root when it lies inside it."""
        prefix = self.root.rstrip("/") + "/"
        if path.casefold() == self.root.casefold():
            return ""
        if path.casefold().startswith(prefix.casefold()):
            return path[len(prefix) :]
        return path


def _first_word_allowed(tool: AllowListTool, args: Sequence[ExpandedWord], more: bool) -> bool:
    """Return True if the tool's first word is on its list; raise if it cannot be known."""
    if not args:
        if more:
            raise UnreadableError("xargs or find adds the tool's words")
        return False
    word = args[0]
    known = [text for text in word.values if UNKNOWN not in text]
    if any(text not in tool.allowed for text in known):
        return False
    if word.unresolved or not known or len(known) != len(word.values):
        if flag_with_value(word):
            return False
        raise UnreadableError("the tool's first word is not known before the command runs")
    return True


def _search(
    tool: AllowListTool, words: Sequence[ExpandedWord], texts: Sequence[str], more: bool
) -> bool:
    """Return True if a word or text names the tool; raise if an unknown part could."""
    unknown = more
    for word in words:
        unknown = unknown or word.unresolved
        for text in (*word.values, *word.texts):
            unknown = unknown or UNKNOWN in text
            if tool.named_in(text):
                return True
    if any(tool.named_in(text) for text in texts):
        return True
    if unknown:
        raise UnreadableError("words that could name the tool are not known before it runs")
    return False
