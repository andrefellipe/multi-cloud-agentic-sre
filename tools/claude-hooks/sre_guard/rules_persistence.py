"""Code the agent could leave to run later outside this guard (REQ-014.1, REQ-002.1).

The guard judges the agent's own tool calls. Code the agent leaves behind runs
later without it: in your terminal with your own sign-ins, in an AI-DLC hook,
or in another Claude Code session. The path rules protect the folders such code
would sit in (``.git/``, ``.claude/``, ``~/.claude/``'s loaded folders,
``~/.local/bin/``, ``/opt/homebrew/``, ``~/Library/LaunchAgents/``); this rule
blocks, as ``persistence``, the commands that write there, or schedule code,
without naming a path:

- **git's configuration**: ``git config`` in any scope (``--local``,
  ``--global``, ``--system``, ``--worktree``, ``--file``, ``--blob``) and any
  form but a read (:func:`~sre_guard.rules_credentials.config_writes`); ``git
  maintenance`` ``start``/``stop``/``register``/``unregister``, which schedule
  jobs; ``git lfs`` ``install``/``uninstall``/``update``, which write hooks and
  settings; ``git init`` and ``git clone`` with ``--template``, ``git clone``
  with ``-c``/``--config``, and git with ``-c`` or ``--config-env``
  ``init.templateDir``, which copy hooks into a repository; and any command
  that sets or exports ``GIT_TEMPLATE_DIR``, which does the same. The
  credential rule, which runs first, keeps the remote and credential settings.
- **programs installed into a folder on PATH**: ``brew`` but ``list``,
  ``info``, ``--prefix``, ``--version``, ``config`` and ``doctor`` (and their
  aliases); ``npm``, ``pnpm``, ``yarn``, ``bun`` and ``deno`` global installs,
  ``link`` in any form, ``yarn global``, ``pnpm setup``, the self-updates and
  ``config`` writes; ``corepack enable``/``disable`` and global ``install``;
  ``pip`` or ``python -m pip`` ``install``/``uninstall`` with ``--user``, or run
  by any pip but a virtual environment's own (``<venv>/bin/pip``, where
  ``<venv>/pyvenv.cfg`` exists), and ``pip config`` writes; Python's options are
  read as CPython 3.12 reads them (``python3 -Bm pip``, ``python3 -x -m pip``),
  by the guard's one reading of them in ``launchers``; ``uv pip`` with
  ``--system`` or ``--break-system-packages``; ``uv tool update-shell`` and
  ``uv python update-shell``; ``pipx`` but ``list`` and ``--version``; ``cargo
  install``/``uninstall``/``binstall``, ``go install`` and ``gem``
  ``install``/``update``/``uninstall``. ``uv tool install`` and ``uv python
  install`` are the path rules' ``writtenBy`` commands.
- **jobs macOS starts later**: ``launchctl``, ``crontab`` but ``crontab -l``,
  ``at``, ``batch`` and ``osascript``, which can drive your terminal or add a
  login item.

Project installs stay allowed: ``uv sync``, ``uv add``, ``uv run``, and a local
``npm install``. What ``uv run``, ``uvx`` or ``python -m uv`` starts is the
analyser's own segment, judged here as the program it is: ``uv run -m pip
install --user x`` is ``python -m pip install --user x``, whose Python is not a
virtual environment's by its path. A word the guard cannot know, where it could
change the decision, raises :class:`~sre_guard.commands.UnreadableError`.
"""

import os
import re
from collections.abc import Sequence

from sre_guard.commands import (
    Command,
    UnreadableError,
    first_operand,
    flag_with_value,
    leading_words,
    readings,
    value,
    values,
)
from sre_guard.launchers import PYTHON, LaunchKind, python_launch
from sre_guard.model import CommandSegment, ExpandedWord
from sre_guard.paths import absolute
from sre_guard.rules_credentials import DECLARERS, GIT_VALUE_FLAGS, config_writes

INPUT_WORDS = "xargs or find adds words that could make the command install or write"

ALWAYS = frozenset({"launchctl", "osascript", "at", "batch"})
"""Programs that schedule code or run it through another app, blocked in every form."""

GIT_JOBS = {
    "maintenance": frozenset({"start", "stop", "register", "unregister"}),
    "lfs": frozenset({"install", "uninstall", "update"}),
}
"""git subcommands whose verbs schedule jobs or write hooks and settings."""
GIT_TEMPLATE_VARIABLE = "GIT_TEMPLATE_DIR"
GIT_TEMPLATE_SETTING = "init.templatedir"
SETTERS = DECLARERS - {"unset"}
"""The builtins that can set a variable for the commands after them."""

BREW_READS = frozenset({"list", "ls", "info", "abv", "config", "doctor", "dr"})
BREW_READ_COMMANDS = frozenset({"--prefix", "--version"})
"""The flags brew runs as commands when they come first."""

NODE_MANAGERS = frozenset({"npm", "pnpm", "yarn", "bun", "deno"})
NODE_WRITES = frozenset(
    {
        "add",
        "a",
        "install",
        "i",
        "in",
        "ins",
        "inst",
        "insta",
        "instal",
        "isnt",
        "isnta",
        "isntal",
        "isntall",
        "update",
        "up",
        "upgrade",
        "udpate",
        "uninstall",
        "unlink",
        "remove",
        "rm",
        "r",
        "un",
        "ci",
    }
)
"""The node package managers' subcommands (and npm's aliases) that install or remove."""
NODE_LINKS = frozenset({"link", "ln"})
NODE_SELF_UPDATES = {"bun": "upgrade", "deno": "upgrade", "pnpm": "self-update"}
NODE_GLOBAL_FLAGS = frozenset({"-g", "--global", "--location=global"})
NODE_VALUE_FLAGS = frozenset(
    {
        "--prefix",
        "-c",
        "--dir",
        "--cwd",
        "--registry",
        "--location",
        "-w",
        "--workspace",
        "--filter",
        "-f",
        "--userconfig",
        "--globalconfig",
        "--cache",
    }
)
NODE_CONFIG_WRITES = frozenset({"set", "delete", "unset", "edit", "fix", "rm"})
YARN_GLOBAL_READS = frozenset({"list", "bin", "dir"})

PIP = re.compile(r"pip(?:3(?:\.\d+)?)?")
PIP_MODULES = frozenset({"pip", "pip.__main__"})
"""The modules a Python runs pip by (``python -m pip``)."""
PIP_WRITES = frozenset({"install", "uninstall"})
PIP_CONFIG_WRITES = frozenset({"set", "unset", "edit"})
PIP_VALUE_FLAGS = frozenset(
    {
        "--python",
        "--log",
        "--proxy",
        "--cert",
        "--client-cert",
        "--cache-dir",
        "--timeout",
        "--retries",
        "--exists-action",
        "--trusted-host",
        "--keyring-provider",
        "--use-feature",
        "--use-deprecated",
    }
)
UV_BLOCKED = (("tool", "update-shell"), ("python", "update-shell"))
UV_PIP = (("pip", "install"), ("pip", "uninstall"), ("pip", "sync"))
UV_SYSTEM_FLAGS = frozenset({"--system", "--break-system-packages"})

INSTALLERS: dict[str, tuple[tuple[str, ...], ...]] = {
    "cargo": (("install",), ("uninstall",), ("binstall",)),
    "go": (("install",),),
    "gem": (("install",), ("update",), ("uninstall",)),
    "corepack": (("enable",), ("disable",)),
}
"""Programs whose first words install into a folder on PATH."""


class PersistenceRules:
    """Judges whether a command leaves code to run later outside the guard."""

    def __init__(self, home: str) -> None:
        self.home = home

    def check(self, command: Command) -> bool:
        """Return True if the command leaves code to run later outside the guard."""
        name = command.name
        args = command.args
        segment = command.segment
        more = segment.args_from_input
        if name in ALWAYS or GIT_TEMPLATE_VARIABLE in segment.env_assignments:
            return True
        if name in SETTERS:
            return any(_declares_template(word) for word in args)
        if name == "crontab":
            return [value(word) for word in args] != ["-l"]
        if name == "git":
            return _git(args)
        if name == "brew":
            return _brew(args)
        if name in NODE_MANAGERS:
            return _node(name, args, more)
        if name == "corepack" and _node_global(values(args)):
            return True
        if name == "pipx":
            return _pipx(args)
        if name == "uv":
            return _uv(args, more)
        if PIP.fullmatch(name) or PYTHON.fullmatch(name):
            return self._pip(command, more)
        entries = INSTALLERS.get(name)
        if entries is None:
            return False
        if name == "cargo" and args and (value(args[0]) or "").startswith("+"):
            args = args[1:]
        return _starts_with(args, more, entries)

    def _pip(self, command: Command, more: bool) -> bool:
        pip_args = command.args if PIP.fullmatch(command.name) else _module_pip(command.args, more)
        if pip_args is None:
            return False
        words = leading_words(pip_args, 1, PIP_VALUE_FLAGS)
        if not words:
            if more:
                raise UnreadableError(INPUT_WORDS)
            return False
        if words[0] == "config":
            words = leading_words(pip_args, 2, PIP_VALUE_FLAGS)
            if len(words) < 2 and more:
                raise UnreadableError(INPUT_WORDS)
            return len(words) > 1 and words[1] in PIP_CONFIG_WRITES
        if words[0] not in PIP_WRITES:
            return False
        if not self._venv_program(command.segment):
            return True
        if any(word.casefold() == "--user" for word in values(pip_args)):
            return True
        if more:
            raise UnreadableError(INPUT_WORDS)
        return False

    def _venv_program(self, segment: CommandSegment) -> bool:
        """Return True if the segment's program is a virtual environment's own.

        The program must be given by a path ``<venv>/bin/<name>``, and
        ``<venv>/pyvenv.cfg`` must exist. The path is read as written, with no
        link followed, since a virtual environment's ``python`` links out of it.
        """
        executable = segment.executable
        if "/" not in executable:
            return False
        absolute_path = executable.startswith(("/", "~"))
        if not absolute_path and segment.cwd_unknown:
            return False
        bases: Sequence[str] = ("/",) if absolute_path else segment.cwds
        if not bases:
            return False
        for base in bases:
            path = absolute(executable, base, self.home)
            if path is None:
                return False
            folder = os.path.dirname(os.path.normpath(path))
            if os.path.basename(folder) != "bin":
                return False
            if not os.path.isfile(os.path.join(os.path.dirname(folder), "pyvenv.cfg")):
                return False
        return True


def _git(args: tuple[ExpandedWord, ...]) -> bool:
    """Return True if a git command changes its configuration or schedules jobs."""
    index = 0
    subcommand: str | None = None
    while index < len(args):
        text = value(args[index])
        if text is None:
            raise UnreadableError("a git option is not known before the command runs")
        if not text.startswith("-") or text == "-":
            subcommand = text.casefold()
            break
        setting: str | None = None
        if text in ("-c", "--config-env"):
            setting = value(args[index + 1]) if index + 1 < len(args) else ""
            if setting is None:
                raise UnreadableError("a git setting is not known before the command runs")
        elif text.startswith("--config-env="):
            setting = text.split("=", 1)[1]
        if setting is not None and setting.casefold().startswith(GIT_TEMPLATE_SETTING):
            return True
        index += 2 if "=" not in text and text in GIT_VALUE_FLAGS else 1
    if subcommand is None:
        return False
    rest = args[index + 1 :]
    if subcommand == "config":
        return config_writes(values(rest))
    jobs = GIT_JOBS.get(subcommand)
    if jobs is not None:
        verb = leading_words(rest, 1)
        return bool(verb) and verb[0] in jobs
    if subcommand in ("init", "clone"):
        return _template(subcommand, rest)
    return False


def _template(subcommand: str, args: tuple[ExpandedWord, ...]) -> bool:
    """Return True if ``git init`` or ``git clone`` copies hooks or settings in."""
    for word in args:
        text = value(word)
        if text is None:
            if not flag_with_value(word):
                raise UnreadableError("a git word is not known before the command runs")
            text = word.raw
        folded = text.casefold()
        flag = folded.split("=", 1)[0]
        if flag == "--template":
            return True
        if subcommand == "clone" and (
            flag == "--config" or (folded.startswith("-c") and not folded.startswith("--"))
        ):
            return True
    return False


def _brew(args: tuple[ExpandedWord, ...]) -> bool:
    """Return True unless brew only lists, shows or checks."""
    if not args:
        return True
    first = value(args[0])
    if first is None and not flag_with_value(args[0]):
        raise UnreadableError("a brew word is not known before the command runs")
    if first in BREW_READ_COMMANDS or (first == "-v" and len(args) == 1):
        return False
    words = leading_words(args, 1)
    return not words or words[0] not in BREW_READS


def _node_global(words: Sequence[str]) -> bool:
    """Return True if a node package manager's words ask for a global install."""
    folded = [word.casefold() for word in words]
    for index, word in enumerate(folded):
        if word in NODE_GLOBAL_FLAGS:
            return True
        if word == "--location" and index + 1 < len(folded) and folded[index + 1] == "global":
            return True
        if word.startswith("-") and not word.startswith("--") and "g" in word[1:]:
            return True
    return False


def _node(name: str, args: tuple[ExpandedWord, ...], more: bool) -> bool:
    """Return True if a node package manager installs globally, links or changes settings.

    With ``more`` (xargs or ``find -exec`` adds words), a command the added words
    could make global or a write raises :class:`UnreadableError`.
    """
    words = [word.casefold() for word in values(args)]
    first = first_operand(words, NODE_VALUE_FLAGS)
    if first is None:
        if more:
            raise UnreadableError(INPUT_WORDS)
        return False
    subcommand = words[first]
    after = words[first + 1 :]
    second = first_operand(after, NODE_VALUE_FLAGS)
    following = None if second is None else after[second]
    if subcommand in NODE_LINKS or NODE_SELF_UPDATES.get(name) == subcommand:
        return True
    if subcommand in NODE_WRITES and _node_global(words):
        return True
    if name == "yarn" and subcommand == "global":
        return following not in YARN_GLOBAL_READS
    if name == "pnpm" and subcommand == "setup":
        return True
    if subcommand in ("config", "c"):
        if following is None and more:
            raise UnreadableError(INPUT_WORDS)
        return following in NODE_CONFIG_WRITES
    if subcommand in NODE_WRITES and more:
        raise UnreadableError(INPUT_WORDS)
    return False


def _pipx(args: tuple[ExpandedWord, ...]) -> bool:
    """Return True unless pipx only lists or prints its version."""
    words = leading_words(args, 1)
    if words:
        return words[0] != "list"
    return [value(word) for word in args] != ["--version"]


def _module_pip(args: tuple[ExpandedWord, ...], more: bool) -> tuple[ExpandedWord, ...] | None:
    """Return pip's words when Python runs ``-m pip``, or None when it runs anything else.

    Python's options are read as CPython 3.12 reads them, by the guard's one reading
    of them (:func:`~sre_guard.launchers.python_launch`): case-sensitive, with
    clusters (``-Bm pip``), and ``-W``, ``-X`` and ``--check-hash-based-pycs``
    taking a value.
    """
    launch = python_launch(args, more=more)
    if launch is None or launch.kind is not LaunchKind.MODULE or launch.target is None:
        return None
    module = value(launch.target)
    if module is None:
        raise UnreadableError("the Python module is not known before the command runs")
    return launch.args if module in PIP_MODULES else None


def _uv(args: tuple[ExpandedWord, ...], more: bool) -> bool:
    """Return True for uv's shell updates, and uv pip outside a virtual environment."""
    if _starts_with(args, more, UV_BLOCKED):
        return True
    if not _starts_with(args, more, UV_PIP):
        return False
    if any(word.casefold() in UV_SYSTEM_FLAGS for word in values(args)):
        return True
    if more:
        raise UnreadableError(INPUT_WORDS)
    return False


def _declares_template(word: ExpandedWord) -> bool:
    """Return True if an ``export``-like word sets or names ``GIT_TEMPLATE_DIR``."""
    text = value(word)
    return (word.raw if text is None else text).split("=", 1)[0] == GIT_TEMPLATE_VARIABLE


def _starts_with(
    args: tuple[ExpandedWord, ...], more: bool, entries: Sequence[tuple[str, ...]]
) -> bool:
    """Return True if any reading of the first words of ``args`` starts with an entry."""

    def relevant(words: tuple[str, ...]) -> bool:
        return any(len(words) < len(entry) and entry[: len(words)] == words for entry in entries)

    found = readings(
        args,
        start=0,
        value_flags=frozenset(),
        max_words=max(len(entry) for entry in entries),
        relevant=relevant,
        more_args=more,
    )
    return any(reading.words[: len(entry)] == entry for reading in found for entry in entries)
