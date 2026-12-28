"""The shell analyser (GC4, SD-4): splits a shell command into the segments it runs.

The analyser reads the command in two passes, on the standard library only.

1. **Parsing.** A state machine reads the text character by character and keeps
   what the shell keeps: which characters were quoted, where each ``$(...)``,
   backtick, ``${...}`` and process substitution starts and ends, and each
   heredoc's body up to its exact terminator. ``shlex`` would split most of
   this, but it drops the quoting, and the quoting decides what the shell
   expands; so the parser keeps it.
2. **Interpreting.** The parsed commands are walked in order, as the shell would
   run them. Words are expanded (variables assigned earlier in the command,
   then the guard's environment; ``~``; braces; globs against the filesystem).
   ``cd``, ``pushd`` and ``popd`` move the working directory; the wrappers
   ``env``, ``command``, ``builtin``, ``exec``, ``nohup``, ``time``,
   ``timeout``, ``nice``, ``stdbuf``, ``sudo``, ``noglob``, ``nocorrect``,
   ``repeat`` and ``xargs`` are unwrapped to the command they run; and the
   strings given to ``sh -c``, ``bash -c``, ``zsh -c``, ``eval`` and ``trap``,
   heredocs fed to a shell, and ``find -exec`` are analysed as commands too.
   So is what a Python project's launcher starts (``launchers.started``):
   the program of ``uv run``, ``uv tool run``, ``uvx`` and ``python -m uv``,
   in every reading of their options, and the Python they start for a module,
   a script or standard input; and the program a Python runs as a module
   (``python -m azure.cli`` is ``az``). Each is a segment nested in the
   launcher's, with the launcher's input and environment, in the folders
   ``uv --directory`` moves to (unknown when ``UV_WORKING_DIR`` may be set).
   The launcher's own segment stays as it was.

Anything the analyser does not model raises :class:`UnparsedCommandError`, which the
guard blocks as ``unparsed-command`` (BR5.2): a command over the size limit,
nesting deeper than the limit, unbalanced quotes or substitutions, a heredoc
with no end, ANSI-C quoting (``$'...'``), ``case``, ``select``, functions,
arrays, arithmetic commands, a command name the guard cannot know before the
command runs, or a shell that reads its commands from a pipe.

Where the shell's behaviour depends on something only running the command can
show, the analyser assumes more rather than less: a value it cannot know is
marked unknown, quoted text is still searched for paths, and every directory a
``cd`` might leave the command in is kept.
"""

import glob
import itertools
import os
import re
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field

from sre_guard.commands import UnreadableError
from sre_guard.launchers import Launch, LaunchKind, launch_words, started
from sre_guard.model import CommandSegment, ExpandedWord, GuardLimits, Redirection
from sre_guard.paths import UNKNOWN

MAX_SEGMENTS = 512
"""The most commands one tool call may hold; past it the command is unparsed."""

MAX_CWDS = 8
"""The most working directories tracked at once; past it the directory is unknown."""

SHELLS = frozenset({"sh", "bash", "zsh", "dash", "ksh"})
RESERVED_SKIPPED = frozenset(
    {"if", "then", "else", "elif", "fi", "do", "done", "while", "until", "!", "{", "}"}
)
RESERVED_UNMODELLED = frozenset({"case", "esac", "select", "function", "coproc", "foreach"})
LOOKUP_CHANGERS = frozenset(
    {
        "alias",
        "unalias",
        "hash",
        "rehash",
        "unhash",
        "enable",
        "disable",
        "shopt",
        "setopt",
        "unsetopt",
        "functions",
        "unfunction",
        "autoload",
        "emulate",
    }
)
"""Builtins after which a command name may run something else, so no read is trusted."""

HARMLESS_TARGETS = frozenset({"/dev/null", "/dev/stdout", "/dev/stderr", "/dev/tty"})

UV_WORKING_DIR = "UV_WORKING_DIR"
"""uv's variable for ``--directory``: where it may be set, a launched program's folder
is unknown."""

_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_ASSIGNMENT = re.compile(r"([A-Za-z_][A-Za-z0-9_]*)(\+?)=")
_SPECIAL = frozenset("@*#?-$!0123456789")
_REDIRECTIONS = ("<<<", "<<-", "&>>", "<<", "&>", ">>", ">|", ">&", "<>", "<&", ">", "<")
_NUMERIC_SEQUENCE = re.compile(r"(-?\d+)\.\.(-?\d+)(?:\.\.(-?\d+))?")
_LETTER_SEQUENCE = re.compile(r"([A-Za-z])\.\.([A-Za-z])(?:\.\.(-?\d+))?")
_GLOB_CHARS = frozenset("*?[")


class UnparsedCommandError(Exception):
    """The command cannot be split with confidence (BR5.2). The text is for tests only."""


# The parsed form ------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Lit:
    text: str
    quoted: bool


@dataclass(frozen=True, slots=True)
class _Var:
    name: str
    quoted: bool


@dataclass(frozen=True, slots=True)
class _Opaque:
    """A part only running the command can give: ``$(...)``, backticks, ``${...}``, ``<(...)``."""

    quoted: bool
    nested: tuple["_Node", ...] = ()
    text: str = ""


_Part = _Lit | _Var | _Opaque


@dataclass(frozen=True, slots=True)
class _Word:
    parts: tuple[_Part, ...]
    raw: str

    def plain(self) -> str | None:
        """The word's text if it is a single unquoted literal, as a reserved word must be."""
        if len(self.parts) == 1:
            part = self.parts[0]
            if isinstance(part, _Lit) and not part.quoted:
                return part.text
        return None

    def literal(self) -> str | None:
        """The word's text if it holds no expansion, quoted or not."""
        if all(isinstance(part, _Lit) for part in self.parts):
            return "".join(part.text for part in self.parts if isinstance(part, _Lit))
        return None

    def any_quoted(self) -> bool:
        return any(isinstance(part, _Lit) and part.quoted for part in self.parts)


@dataclass(slots=True)
class _Heredoc:
    delimiter: str
    literal: bool
    strip_tabs: bool
    body: str = ""
    parts: tuple[_Part, ...] = ()


@dataclass(slots=True)
class _Redir:
    op: str
    target: _Word | None = None
    heredoc: _Heredoc | None = None


@dataclass(slots=True)
class _Simple:
    words: list[_Word]
    redirs: list[_Redir]
    piped_in: bool


@dataclass(slots=True)
class _Subshell:
    body: list["_Node"]
    redirs: list[_Redir]
    piped_in: bool


_Node = _Simple | _Subshell


@dataclass(frozen=True, slots=True)
class _RedirOp:
    op: str


# Parsing --------------------------------------------------------------------


class _Parser:
    """Reads shell text into simple commands and subshells, keeping the quoting."""

    def __init__(self, text: str, depth: int, limits: GuardLimits, budget: list[int]) -> None:
        if depth > limits.max_nesting:
            raise UnparsedCommandError("nested too deeply")
        self.text = text
        self.i = 0
        self.depth = depth
        self.limits = limits
        self.budget = budget
        self.pending: list[_Heredoc] = []

    def parse(self) -> list[_Node]:
        return self._list(stop=None)

    def _child(self, text: str, depth: int) -> "_Parser":
        return _Parser(text, depth, self.limits, self.budget)

    def _nested(self, stop: str) -> list[_Node]:
        self.depth += 1
        if self.depth > self.limits.max_nesting:
            raise UnparsedCommandError("nested too deeply")
        try:
            return self._list(stop)
        finally:
            self.depth -= 1

    def _list(self, stop: str | None) -> list[_Node]:
        nodes: list[_Node] = []
        piped = False
        needs_command = False
        while True:
            node, op = self._command(piped)
            if node is None:
                if op == "\n" and needs_command:
                    self._read_heredocs()
                    continue
                if needs_command or op in ("|", "|&", "&&", "||"):
                    raise UnparsedCommandError("an operator is missing a command")
            else:
                nodes.append(node)
                self.budget[0] += 1
                if self.budget[0] > MAX_SEGMENTS:
                    raise UnparsedCommandError("too many commands")
            needs_command = op in ("|", "|&", "&&", "||")
            piped = op in ("|", "|&")
            if op == "":
                if stop is not None:
                    raise UnparsedCommandError(f"a {stop} is missing")
                if self.pending:
                    raise UnparsedCommandError("a heredoc has no body")
                return nodes
            if op == ")":
                if stop != ")" or self.pending or needs_command:
                    raise UnparsedCommandError("an unbalanced )")
                return nodes
            if op == "\n":
                self._read_heredocs()

    def _command(self, piped: bool) -> tuple[_Node | None, str]:
        words: list[_Word] = []
        redirs: list[_Redir] = []
        body: list[_Node] | None = None
        while True:
            item = self._token()
            if isinstance(item, _Word):
                if body is not None:
                    raise UnparsedCommandError("a word follows a subshell")
                words.append(item)
            elif isinstance(item, _RedirOp):
                redirs.append(self._redirection(item))
            elif item == "(":
                if words or redirs or body is not None:
                    raise UnparsedCommandError("a function definition or an array")
                if self.text.startswith("(", self.i):
                    raise UnparsedCommandError("an arithmetic command")
                body = self._nested(")")
            else:
                break
        if body is not None:
            return _Subshell(body, redirs, piped), item
        if not words and not redirs:
            return None, item
        return _Simple(words, redirs, piped), item

    def _token(self) -> "_Word | _RedirOp | str":
        text = self.text
        while self.i < len(text):
            char = text[self.i]
            if char in " \t":
                self.i += 1
            elif text.startswith("\\\n", self.i):
                self.i += 2
            elif char == "#":
                end = text.find("\n", self.i)
                self.i = len(text) if end < 0 else end
            else:
                break
        if self.i >= len(text):
            return ""
        char = text[self.i]
        if char in "<>" and text.startswith("(", self.i + 1):
            return self._word()
        if char in "<>" or text.startswith("&>", self.i):
            return self._redirect_op()
        if char in ";&|()\n":
            return self._operator()
        word = self._word()
        if text.startswith(("<", ">"), self.i) and not text.startswith(("<(", ">("), self.i):
            plain = word.plain()
            if plain is not None and plain.isdigit():
                return self._redirect_op()
            if plain is not None and plain.startswith("{") and plain.endswith("}"):
                raise UnparsedCommandError("a {name} redirection")
        return word

    def _operator(self) -> str:
        pair = self.text[self.i : self.i + 2]
        if pair in (";;", ";&"):
            raise UnparsedCommandError("case syntax")
        if pair in ("&&", "||", "|&"):
            self.i += 2
            return pair
        char = self.text[self.i]
        self.i += 1
        return char

    def _redirect_op(self) -> _RedirOp:
        for op in _REDIRECTIONS:
            if self.text.startswith(op, self.i):
                self.i += len(op)
                return _RedirOp(op)
        raise UnparsedCommandError("a redirection")  # pragma: no cover - callers check first

    def _redirection(self, op: _RedirOp) -> _Redir:
        target = self._token()
        if not isinstance(target, _Word):
            raise UnparsedCommandError("a redirection has no target")
        if op.op in ("<<", "<<-"):
            delimiter = target.literal()
            if not delimiter:
                raise UnparsedCommandError("a heredoc delimiter the guard cannot read")
            heredoc = _Heredoc(delimiter, target.any_quoted(), strip_tabs=op.op == "<<-")
            self.pending.append(heredoc)
            return _Redir(op.op, None, heredoc)
        return _Redir(op.op, target)

    def _read_heredocs(self) -> None:
        text = self.text
        for heredoc in self.pending:
            lines: list[str] = []
            while True:
                if self.i >= len(text):
                    raise UnparsedCommandError("a heredoc has no end")
                end = text.find("\n", self.i)
                line = text[self.i :] if end < 0 else text[self.i : end]
                self.i = len(text) if end < 0 else end + 1
                if heredoc.strip_tabs:
                    line = line.lstrip("\t")
                if line == heredoc.delimiter:
                    break
                lines.append(line)
            heredoc.body = "".join(line + "\n" for line in lines)
            if not heredoc.literal:
                heredoc.parts = tuple(self._child(heredoc.body, self.depth)._double_quoted(None))
        self.pending = []

    def _word(self) -> _Word:
        text = self.text
        start = self.i
        parts: list[_Part] = []
        buffer: list[str] = []

        def flush() -> None:
            if buffer:
                parts.append(_Lit("".join(buffer), quoted=False))
                buffer.clear()

        while self.i < len(text):
            char = text[self.i]
            if char in " \t\n;&|()":
                break
            if char in "<>":
                if self.i == start and text.startswith("(", self.i + 1):
                    self.i += 2
                    parts.append(_Opaque(False, tuple(self._nested(")"))))
                    continue
                break
            if char == "\\":
                if self.i + 1 >= len(text):
                    raise UnparsedCommandError("a backslash ends the command")
                following = text[self.i + 1]
                self.i += 2
                if following != "\n":
                    flush()
                    parts.append(_Lit(following, quoted=True))
                continue
            if char == "'":
                end = text.find("'", self.i + 1)
                if end < 0:
                    raise UnparsedCommandError("an unterminated single quote")
                flush()
                parts.append(_Lit(text[self.i + 1 : end], quoted=True))
                self.i = end + 1
                continue
            if char == '"':
                self.i += 1
                flush()
                parts.extend(self._double_quoted('"'))
                continue
            if char == "`":
                flush()
                parts.append(self._backtick(quoted=False))
                continue
            if char == "$":
                flush()
                parts.extend(self._dollar(quoted=False))
                continue
            if char == "=" and self.i == start and text.startswith("(", self.i + 1):
                raise UnparsedCommandError("zsh =(...) substitution")
            buffer.append(char)
            self.i += 1
        flush()
        return _Word(tuple(parts), text[start : self.i])

    def _double_quoted(self, stop: str | None) -> list[_Part]:
        """Read a double-quoted string up to ``stop``, or an unquoted heredoc body to the end."""
        text = self.text
        parts: list[_Part] = []
        buffer: list[str] = []
        escapable = '$`\\\n"' if stop == '"' else "$`\\\n"

        def flush() -> None:
            if buffer:
                parts.append(_Lit("".join(buffer), quoted=True))
                buffer.clear()

        while True:
            if self.i >= len(text):
                if stop is None:
                    break
                raise UnparsedCommandError("an unterminated double quote")
            char = text[self.i]
            if char == stop:
                self.i += 1
                break
            if char == "\\" and text[self.i + 1 : self.i + 2] in tuple(escapable):
                if text[self.i + 1] != "\n":
                    buffer.append(text[self.i + 1])
                self.i += 2
                continue
            if char == "`":
                flush()
                parts.append(self._backtick(quoted=True))
                continue
            if char == "$" and text[self.i + 1 : self.i + 2] not in ("", "'", '"'):
                flush()
                parts.extend(self._dollar(quoted=True))
                continue
            buffer.append(char)
            self.i += 1
        flush()
        return parts or [_Lit("", quoted=True)]

    def _dollar(self, quoted: bool) -> list[_Part]:
        text = self.text
        following = text[self.i + 1 : self.i + 2]
        if following == "(":
            if text.startswith("((", self.i + 1):
                return [self._arithmetic(quoted)]
            self.i += 2
            return [_Opaque(quoted, tuple(self._nested(")")))]
        if following == "{":
            return [self._parameter(quoted)]
        if following == "[":
            raise UnparsedCommandError("$[...] arithmetic")
        if following == "'":
            raise UnparsedCommandError("ANSI-C quoting")
        if following == '"':
            self.i += 2
            return self._double_quoted('"')
        match = _NAME.match(text, self.i + 1)
        if match:
            self.i = match.end()
            return [_Var(match.group(), quoted)]
        if following and following in _SPECIAL:
            self.i += 2
            return [_Var(following, quoted)]
        self.i += 1
        return [_Lit("$", quoted)]

    def _arithmetic(self, quoted: bool) -> _Opaque:
        text = self.text
        start = self.i + 3
        depth = 2
        index = start
        while index < len(text):
            if text[index] == "(":
                depth += 1
            elif text[index] == ")":
                depth -= 1
                if depth == 0:
                    break
            index += 1
        else:
            raise UnparsedCommandError("an unterminated $((")
        inner = text[start : index - 1]
        if text[index - 1] != ")" or "`" in inner or "$(" in inner:
            raise UnparsedCommandError("arithmetic the guard does not model")
        self.i = index + 1
        return _Opaque(quoted, (), inner)

    def _parameter(self, quoted: bool) -> _Var | _Opaque:
        text = self.text
        index = self.i + 2
        depth = 1
        while index < len(text):
            char = text[index]
            if char == "\\":
                index += 2
                continue
            if char == "{":
                depth += 1
            elif char == "}":
                depth -= 1
                if depth == 0:
                    break
            index += 1
        else:
            raise UnparsedCommandError("an unterminated ${")
        inner = text[self.i + 2 : index]
        self.i = index + 1
        if _NAME.fullmatch(inner) or inner.isdigit() or (len(inner) == 1 and inner in _SPECIAL):
            return _Var(inner, quoted)
        if any(marker in inner for marker in ("$(", "`", "<(", ">(")):
            raise UnparsedCommandError("a command inside ${...}")
        return _Opaque(quoted, (), inner)

    def _backtick(self, quoted: bool) -> _Opaque:
        text = self.text
        index = self.i + 1
        inner: list[str] = []
        while index < len(text):
            char = text[index]
            following = text[index + 1 : index + 2]
            escapable = "$`\\" + ('"' if quoted else "")
            if char == "\\" and following and following in escapable:
                inner.append(following)
                index += 2
                continue
            if char == "`":
                break
            inner.append(char)
            index += 1
        else:
            raise UnparsedCommandError("an unterminated backtick")
        self.i = index + 1
        return _Opaque(quoted, tuple(self._child("".join(inner), self.depth + 1).parse()))


# Interpreting ---------------------------------------------------------------


@dataclass(slots=True)
class _State:
    """What the shell knows at one point of the command."""

    cwds: tuple[str, ...] | None
    variables: dict[str, tuple[str, ...] | None] = field(default_factory=dict)
    env_trusted: bool = True
    path_changed: bool = False
    stack: list[tuple[str, ...] | None] = field(default_factory=list)

    def copy(self) -> "_State":
        return _State(
            self.cwds, dict(self.variables), self.env_trusted, self.path_changed, list(self.stack)
        )


@dataclass(slots=True)
class _Line:
    """What one command line carries besides its words."""

    redirections: list[Redirection] = field(default_factory=list)
    data: list[str] = field(default_factory=list)
    stdin_texts: list[str] = field(default_factory=list)
    stdin_script: str | None = None
    stdin_file: bool = False
    env_names: list[str] = field(default_factory=list)
    env_values: list[ExpandedWord] = field(default_factory=list)
    extra_args: list[ExpandedWord] = field(default_factory=list)
    piped_in: bool = False
    from_input: bool = False
    path_changed: bool = False
    env_cleared: bool = False


_DOT = ExpandedWord(".", (".",))
_ECHO = ExpandedWord("echo", ("echo",))


def _is_char(piece: _Part, char: str) -> bool:
    return isinstance(piece, _Lit) and not piece.quoted and piece.text == char


def _pieces(parts: Sequence[_Part]) -> list[_Part]:
    """Split literal parts into one-character parts, for brace expansion and globbing."""
    pieces: list[_Part] = []
    for part in parts:
        if isinstance(part, _Lit):
            pieces.extend(_Lit(char, part.quoted) for char in part.text)
        else:
            pieces.append(part)
    return pieces


def _sequence(pieces: Sequence[_Part], limit: int) -> list[str] | None:
    if not all(isinstance(piece, _Lit) and not piece.quoted for piece in pieces):
        return None
    text = "".join(piece.text for piece in pieces if isinstance(piece, _Lit))
    numeric = _NUMERIC_SEQUENCE.fullmatch(text)
    letters = _LETTER_SEQUENCE.fullmatch(text)
    if numeric:
        first, last = int(numeric.group(1)), int(numeric.group(2))
        step = abs(int(numeric.group(3) or 1)) or 1
        if abs(last - first) // step + 1 > limit:
            raise UnparsedCommandError("too many brace expansions")
        direction = 1 if last >= first else -1
        return [str(value) for value in range(first, last + direction, step * direction)]
    if letters:
        first, last = ord(letters.group(1)), ord(letters.group(2))
        step = abs(int(letters.group(3) or 1)) or 1
        direction = 1 if last >= first else -1
        return [chr(value) for value in range(first, last + direction, step * direction)]
    return None


_Alternatives = tuple[int, list[list[_Part]]]


def _brace_body(pieces: Sequence[_Part], start: int, limit: int) -> _Alternatives | None:
    depth = 0
    commas: list[int] = []
    for index in range(start, len(pieces)):
        piece = pieces[index]
        if _is_char(piece, "{"):
            depth += 1
        elif _is_char(piece, "}"):
            depth -= 1
            if depth == 0:
                if commas:
                    bounds = [start, *commas, index]
                    alternatives = [
                        list(pieces[low + 1 : high]) for low, high in itertools.pairwise(bounds)
                    ]
                    return index, alternatives
                items = _sequence(pieces[start + 1 : index], limit)
                if items is None:
                    return None
                return index, [[_Lit(char, False) for char in item] for item in items]
        elif _is_char(piece, ",") and depth == 1:
            commas.append(index)
    return None


def _expand_braces(pieces: list[_Part], limit: int) -> list[list[_Part]]:
    for start, piece in enumerate(pieces):
        if not _is_char(piece, "{"):
            continue
        found = _brace_body(pieces, start, limit)
        if found is None:
            continue
        end, alternatives = found
        results: list[list[_Part]] = []
        for alternative in alternatives:
            for expanded in _expand_braces(
                [*pieces[:start], *alternative, *pieces[end + 1 :]], limit
            ):
                results.append(expanded)
                if len(results) > limit:
                    raise UnparsedCommandError("too many brace expansions")
        return results
    return [pieces]


def _escape_glob(text: str) -> str:
    return "".join(f"[{char}]" if char in _GLOB_CHARS else char for char in text)


class _Interpreter:
    """Walks parsed commands in order and builds their segments."""

    def __init__(
        self, *, home: str, env: Mapping[str, str], limits: GuardLimits, budget: list[int]
    ) -> None:
        self.home = home
        self.env = env
        self.limits = limits
        self.budget = budget

    def parse(self, text: str, depth: int) -> list[_Node]:
        if UNKNOWN in text:
            raise UnparsedCommandError("a script the guard cannot know")
        return _Parser(text, depth, self.limits, self.budget).parse()

    def run(self, nodes: Sequence[_Node], state: _State, depth: int) -> list[CommandSegment]:
        if depth > self.limits.max_nesting:
            raise UnparsedCommandError("nested too deeply")
        segments: list[CommandSegment] = []
        for node in nodes:
            if isinstance(node, _Subshell):
                segments.extend(self.run(node.body, state.copy(), depth + 1))
                if node.redirs:
                    nested: list[CommandSegment] = []
                    line = self._line(node.redirs, state, depth, nested)
                    segments.extend(nested)
                    segments.append(self._segment("", [], line, state, depth))
            else:
                segments.extend(self._simple(node, state, depth))
        return segments

    # Command lines ---------------------------------------------------------

    def _simple(self, node: _Simple, state: _State, depth: int) -> list[CommandSegment]:
        words = list(node.words)
        while words and words[0].plain() in RESERVED_SKIPPED:
            words.pop(0)
        first = words[0].plain() if words else None
        if first in RESERVED_UNMODELLED:
            raise UnparsedCommandError(f"{first} is not modelled")
        nested: list[CommandSegment] = []
        loop_variable: list[str] = []
        if first == "for":
            loop_variable.append(self._for(words, state, depth, nested))
            words = []
        assignments: list[tuple[str, bool, ExpandedWord]] = []
        while words:
            split = _split_assignment(words[0])
            if split is None:
                break
            variable, adds, source = split
            assignments.append((variable, adds, self._expand(source, state, depth, nested, True)))
            words.pop(0)
        line = self._line(node.redirs, state, depth, nested)
        line.piped_in = node.piped_in
        line.env_values = [value for _, _, value in assignments]
        expanded = [self._expand(word, state, depth, nested) for word in words]
        if not expanded:
            for name, append, value in assignments:
                self._assign(state, name, append, value)
            # A bare assignment, or a for loop's variable, changes the variable for
            # later commands, and for children too when it is already exported.
            line.env_names = [*(name for name, _, _ in assignments), *loop_variable]
            if assignments or node.redirs or loop_variable:
                nested.append(self._segment("", [], line, state, depth))
            return nested
        line.env_names = [name for name, _, _ in assignments]
        line.path_changed = "PATH" in line.env_names
        nested.extend(self._command(expanded, line, state, depth))
        return nested

    def _line(
        self, redirs: Sequence[_Redir], state: _State, depth: int, nested: list[CommandSegment]
    ) -> _Line:
        line = _Line()
        for redir in redirs:
            if redir.heredoc is not None:
                heredoc = redir.heredoc
                texts = [heredoc.body]
                if not heredoc.literal:
                    texts.append(self._heredoc_text(heredoc, state, depth, nested))
                line.stdin_texts = texts
                line.stdin_script = heredoc.body
                continue
            if redir.target is None:  # pragma: no cover - the parser always sets one
                raise UnparsedCommandError("a redirection has no target")
            target = self._expand(redir.target, state, depth, nested)
            if redir.op == "<<<":
                line.stdin_texts = list(target.values)
                line.stdin_script = target.values[0] if len(target.values) == 1 else UNKNOWN
                continue
            if redir.op == "<":
                line.stdin_file = True
            line.redirections.append(Redirection(redir.op, target, _writes(redir.op, target)))
        return line

    def _heredoc_text(
        self, heredoc: _Heredoc, state: _State, depth: int, nested: list[CommandSegment]
    ) -> str:
        pieces: list[str] = []
        for part in heredoc.parts:
            if isinstance(part, _Lit):
                pieces.append(part.text)
            elif isinstance(part, _Var):
                values = self._variable(part.name, state)
                pieces.append(UNKNOWN if values is None else "\n".join(values))
            else:
                if part.nested:
                    nested.extend(self.run(part.nested, state.copy(), depth + 1))
                pieces.append(UNKNOWN + part.text)
        return "".join(pieces)

    def _assign(self, state: _State, name: str, append: bool, value: ExpandedWord) -> None:
        known = not append and not value.unresolved
        state.variables[name] = value.values if known else None
        if name == "PATH":
            state.path_changed = True

    def _for(
        self, words: Sequence[_Word], state: _State, depth: int, nested: list[CommandSegment]
    ) -> str:
        """Follow a ``for NAME in WORDS`` line and return the loop's variable."""
        name = words[1].plain() if len(words) > 1 else None
        if name is None or not _NAME.fullmatch(name):
            raise UnparsedCommandError("a for loop the guard does not model")
        if len(words) == 2:
            state.variables[name] = None
            return name
        if words[2].plain() != "in":
            raise UnparsedCommandError("a for loop the guard does not model")
        values: list[str] = []
        unresolved = False
        for word in words[3:]:
            expanded = self._expand(word, state, depth, nested)
            unresolved = unresolved or expanded.unresolved
            values.extend(expanded.values)
        state.variables[name] = None if unresolved else tuple(dict.fromkeys(values))
        return name

    # Commands --------------------------------------------------------------

    def _command(
        self, words: Sequence[ExpandedWord], line: _Line, state: _State, depth: int
    ) -> list[CommandSegment]:
        if depth > self.limits.max_nesting:
            raise UnparsedCommandError("nested too deeply")
        executable = self._single(words[0], "the command name")
        name = executable.rsplit("/", 1)[-1]
        args = list(words[1:])
        unwrapped = self._unwrap(name, args, line)
        if unwrapped is not None:
            consumed = len(args) if unwrapped[:1] == [_ECHO] else len(args) - len(unwrapped)
            line.extra_args.extend(args[:consumed])
            if not unwrapped:
                return [self._segment(executable, [], line, state, depth)]
            return self._command(unwrapped, line, state, depth)
        if name in ("cd", "pushd", "popd"):
            segment = self._segment(executable, args, line, state, depth)
            self._change_directory(name, args, state)
            return [segment]
        if name in ("export", "declare", "typeset", "local", "readonly"):
            self._declare(args, state, line)
            return [self._segment(executable, args, line, state, depth)]
        if name in ("unset", "read", "mapfile", "readarray", "getopts"):
            self._forget(name, args, state)
            return [self._segment(executable, args, line, state, depth)]
        if name in ("source", "."):
            segment = self._segment(executable, args, line, state, depth)
            state.cwds = None
            state.env_trusted = False
            state.path_changed = True
            return [segment]
        if name in ("eval", "trap"):
            return [self._evaluate(executable, name, args, line, state, depth)]
        if name in SHELLS:
            return [self._shell(executable, args, line, state, depth)]
        if name == "find":
            return [self._find(executable, args, line, state, depth)]
        launched = self._launched(executable, args, line, state, depth)
        segment = self._segment(executable, args, line, state, depth, nested=launched)
        if name in LOOKUP_CHANGERS:
            state.path_changed = True
        return [segment]

    def _launched(
        self, executable: str, args: list[ExpandedWord], line: _Line, state: _State, depth: int
    ) -> list[CommandSegment]:
        """Return the segments of what a launcher starts; none for any other program.

        Each runs with the launcher's input and environment, in the folders uv's
        ``--directory`` moves to.
        """
        start = Launch(LaunchKind.PROGRAM, ExpandedWord(executable, (executable,)), tuple(args))
        try:
            launches = started(start, more=line.from_input, max_depth=self.limits.max_nesting)
        except UnreadableError as error:
            raise UnparsedCommandError(str(error)) from error
        nested: list[CommandSegment] = []
        for launch in launches:
            child = _Line(
                stdin_texts=list(line.stdin_texts),
                stdin_script=line.stdin_script,
                stdin_file=line.stdin_file,
                env_names=list(line.env_names),
                env_values=list(line.env_values),
                piped_in=line.piped_in,
                from_input=line.from_input,
                path_changed=line.path_changed,
                env_cleared=line.env_cleared,
            )
            moved = state.copy()
            moved.cwds = self._launch_cwds(launch, line, state)
            nested.extend(self._command(launch_words(launch), child, moved, depth + 1))
        return nested

    def _launch_cwds(self, launch: Launch, line: _Line, state: _State) -> tuple[str, ...] | None:
        """Return the folders a launched program runs in, or None when they are unknown."""
        if UV_WORKING_DIR in line.env_names or self._may_be_set(UV_WORKING_DIR, state):
            return None
        cwds = state.cwds
        for folder in launch.directories:
            if cwds is None or folder is None:
                return None
            # Each folder moves every known one, so there are never more than before.
            cwds = tuple(sorted({os.path.normpath(os.path.join(cwd, folder)) for cwd in cwds}))
        return cwds

    def _may_be_set(self, name: str, state: _State) -> bool:
        """Return True unless the variable is known to be unset or empty."""
        if name in state.variables:
            return state.variables[name] != ("",)
        return not state.env_trusted or bool(self.env.get(name))

    def _unwrap(
        self, name: str, args: list[ExpandedWord], line: _Line
    ) -> list[ExpandedWord] | None:
        """Return the words a wrapper runs, or None if ``name`` is not a wrapper here."""
        index = 0
        if name in ("nohup", "builtin", "noglob", "nocorrect"):
            return args
        if name == "repeat":
            return args[1:]
        if name == "command":
            while index < len(args) and (value := self._peek(args[index])) is not None:
                if not value.startswith("-") or value == "-":
                    break
                if "v" in value or "V" in value:
                    return None
                index += 1
            return args[index:]
        if name == "env":
            return self._unwrap_env(args, line)
        if name == "exec":
            while index < len(args) and (value := self._peek(args[index])) in ("-c", "-l", "-a"):
                line.env_cleared = line.env_cleared or value == "-c"
                index += 2 if value == "-a" else 1
            return args[index:]
        if name == "time":
            while index < len(args) and self._peek(args[index]) == "-p":
                index += 1
            return args[index:]
        if name == "timeout":
            return self._unwrap_timeout(args)
        if name == "nice":
            while index < len(args) and (value := self._peek(args[index])) is not None:
                if value == "-n":
                    index += 2
                elif value.startswith(("-n", "--adjustment")) or (
                    value.startswith("-") and value[1:].isdigit()
                ):
                    index += 1
                else:
                    break
            return args[index:]
        if name == "stdbuf":
            while index < len(args) and (value := self._peek(args[index])) is not None:
                if value in ("-i", "-o", "-e", "--input", "--output", "--error"):
                    index += 2
                elif value.startswith(("-i", "-o", "-e", "--input=", "--output=", "--error=")):
                    index += 1
                else:
                    break
            return args[index:]
        if name == "sudo":
            if args and ((value := self._peek(args[0])) is None or value.startswith("-")):
                raise UnparsedCommandError("sudo with options")
            return args
        if name == "xargs":
            line.from_input = True
            return self._unwrap_xargs(args)
        return None

    def _unwrap_env(self, args: list[ExpandedWord], line: _Line) -> list[ExpandedWord]:
        index = 0
        while index < len(args):
            value = self._peek(args[index])
            if value is None:
                raise UnparsedCommandError("env with a word the guard cannot know")
            if value in ("-i", "-", "--ignore-environment", "-0", "--null", "-v", "--debug"):
                line.env_cleared = line.env_cleared or value in ("-i", "-", "--ignore-environment")
                index += 1
            elif value in ("-u", "--unset") or value.startswith("--unset="):
                if value.startswith("--unset="):
                    unset: str | None = value[len("--unset=") :]
                    index += 1
                else:
                    unset = self._peek(args[index + 1]) if index + 1 < len(args) else None
                    index += 2
                if unset is None or not _NAME.fullmatch(unset):
                    raise UnparsedCommandError("env -u with a name the guard cannot know")
                line.env_names.append(unset)
                line.path_changed = line.path_changed or unset == "PATH"
            elif value.startswith("-"):
                raise UnparsedCommandError(f"env option {value}")
            elif match := _ASSIGNMENT.match(value):
                line.env_names.append(match.group(1))
                line.env_values.append(args[index])
                line.path_changed = line.path_changed or match.group(1) == "PATH"
                index += 1
            else:
                break
        return args[index:]

    def _unwrap_timeout(self, args: list[ExpandedWord]) -> list[ExpandedWord]:
        index = 0
        while index < len(args):
            value = self._peek(args[index])
            if value in ("-s", "--signal", "-k", "--kill-after"):
                index += 2
            elif value is not None and value.startswith("-") and len(value) > 1:
                if value[1].isdigit():
                    break
                index += 1
            else:
                break
        return args[index + 1 :]

    def _unwrap_xargs(self, args: list[ExpandedWord]) -> list[ExpandedWord]:
        """Return the command xargs runs.

        With a replace string (``-I R``, ``-J R``, ``-i``, ``--replace``), every
        word holding it gets text from the input, so the guard cannot know it.
        GNU's ``--replace``, ``--eof`` and ``--max-lines`` take a value only after
        ``=``, so they never take the next word.
        """
        with_value = {
            "-I",
            "-L",
            "-n",
            "-P",
            "-s",
            "-E",
            "-d",
            "-a",
            "-J",
            "-R",
            "-S",
            "--max-args",
            "--max-procs",
            "--max-chars",
            "--delimiter",
            "--arg-file",
            "--process-slot-var",
        }
        replace: str | None = None
        index = 0
        while index < len(args):
            value = self._peek(args[index])
            if value is None:
                raise UnparsedCommandError("xargs with a word the guard cannot know")
            if value == "--":
                index += 1
                break
            if value in ("-I", "-J"):
                replace = self._peek(args[index + 1]) if index + 1 < len(args) else None
                if replace is None:
                    raise UnparsedCommandError("xargs with a replace string the guard cannot know")
            elif value.startswith(("-I", "-J")):
                replace = value[2:]
            elif value == "-i" or value == "--replace":
                replace = "{}"
            elif value.startswith("-i"):
                replace = value[2:]
            elif value.startswith("--replace="):
                replace = value[len("--replace=") :] or "{}"
            if value in with_value:
                index += 2
            elif value.startswith("-") and len(value) > 1:
                index += 1
            else:
                break
        command = args[index:]
        if replace:
            command = [
                ExpandedWord(word.raw, (UNKNOWN,), unresolved=True) if replace in word.raw else word
                for word in command
            ]
        return command or [_ECHO]

    def _change_directory(self, name: str, args: Sequence[ExpandedWord], state: _State) -> None:
        operands: list[ExpandedWord] = []
        for word in args:
            value = self._peek(word)
            if not operands and value is not None and value.startswith("-") and len(value) > 1:
                continue
            operands.append(word)
        if name == "popd":
            state.cwds = state.stack.pop() if state.stack else None
            return
        if name == "pushd":
            if not operands:
                state.cwds = None
                return
            state.stack.append(state.cwds)
        target = self.home if not operands else self._peek(operands[0])
        if target is None or target == "-" or (name == "pushd" and target[:1] in "+-"):
            state.cwds = None
            return
        cdpath = state.variables.get("CDPATH", (self.env.get("CDPATH", ""),))
        if (cdpath is None or any(cdpath)) and not target.startswith(("/", ".")):
            state.cwds = None
            return
        if state.cwds is None:
            return
        moved = {os.path.normpath(os.path.join(cwd, target)) for cwd in state.cwds}
        cwds = tuple(sorted(set(state.cwds) | moved))
        state.cwds = cwds if len(cwds) <= MAX_CWDS else None

    def _declare(self, args: Sequence[ExpandedWord], state: _State, line: _Line) -> None:
        for word in args:
            value = self._peek(word)
            if value is None:
                state.path_changed = True
                continue
            if value.startswith(("-", "+")):
                state.path_changed = state.path_changed or "f" in value
                continue
            match = _ASSIGNMENT.match(value)
            if match:
                state.variables[match.group(1)] = (value[match.end() :],)
                state.path_changed = state.path_changed or match.group(1) == "PATH"
                line.env_values.append(word)

    def _forget(self, name: str, args: Sequence[ExpandedWord], state: _State) -> None:
        for word in args:
            value = self._peek(word)
            if value is None or value.startswith("-"):
                state.path_changed = state.path_changed or (name == "unset" and value == "-f")
                continue
            if _NAME.fullmatch(value):
                state.variables[value] = ("",) if name == "unset" else None

    def _evaluate(
        self,
        executable: str,
        name: str,
        args: list[ExpandedWord],
        line: _Line,
        state: _State,
        depth: int,
    ) -> CommandSegment:
        script_words = args
        rest: list[ExpandedWord] = []
        if name == "trap":
            flags = [(self._peek(word) or "").startswith("-") for word in args]
            options = [word for word, flag in zip(args, flags, strict=True) if flag]
            operands = [word for word, flag in zip(args, flags, strict=True) if not flag]
            script_words, rest = operands[:1], [*options, *operands[1:]]
        text = " ".join(self._single(word, f"the words given to {name}") for word in script_words)
        target = state if name == "eval" else state.copy()
        nested = self.run(self.parse(text, depth + 1), target, depth + 1) if text else []
        return self._segment(executable, rest, line, state, depth, nested=nested)

    def _shell(
        self, executable: str, args: list[ExpandedWord], line: _Line, state: _State, depth: int
    ) -> CommandSegment:
        index = 0
        command_mode = False
        stdin_mode = False
        while index < len(args):
            value = self._peek(args[index])
            if value is None:
                raise UnparsedCommandError("a shell option the guard cannot know")
            if value in ("--", "-"):
                index += 1
                break
            if value in ("-o", "+o", "-O", "+O", "--rcfile", "--init-file"):
                index += 2
            elif value.startswith("--"):
                index += 1
            elif len(value) > 1 and value[0] in "-+":
                command_mode = command_mode or (value[0] == "-" and "c" in value[1:])
                stdin_mode = stdin_mode or (value[0] == "-" and "s" in value[1:])
                index += 1
            else:
                break
        options, operands = args[:index], args[index:]
        if command_mode:
            if not operands:
                raise UnparsedCommandError("-c has no command")
            script = self._single(operands[0], "a -c command")
            nested = self.run(self.parse(script, depth + 1), state.copy(), depth + 1)
            return self._segment(
                executable, [*options, *operands[1:]], line, state, depth, nested=nested
            )
        if operands and not stdin_mode:
            return self._segment(executable, args, line, state, depth)
        if line.stdin_script is not None:
            nested = self.run(self.parse(line.stdin_script, depth + 1), state.copy(), depth + 1)
            line.stdin_texts = []
            return self._segment(executable, args, line, state, depth, nested=nested)
        if line.stdin_file:
            return self._segment(executable, args, line, state, depth)
        if line.piped_in or stdin_mode or line.from_input:
            raise UnparsedCommandError("a shell reads its commands from a pipe")
        return self._segment(executable, args, line, state, depth)

    def _find(
        self, executable: str, args: list[ExpandedWord], line: _Line, state: _State, depth: int
    ) -> CommandSegment:
        index = 0
        while index < len(args) and (value := self._peek(args[index])) is not None:
            if value in ("-H", "-L", "-P") or value.startswith("-O"):
                index += 1
            elif value == "-D":
                index += 2
            else:
                break
        starts: list[ExpandedWord] = []
        while index < len(args):
            value = self._peek(args[index])
            if value is not None and (value.startswith("-") or value in ("(", ")", "!", ",")):
                break
            starts.append(args[index])
            index += 1
        kept = list(args[:index])
        targets: list[str] = []
        nested: list[CommandSegment] = []
        while index < len(args):
            value = self._peek(args[index])
            if value in ("-exec", "-execdir", "-ok", "-okdir"):
                end = index + 1
                while end < len(args) and self._peek(args[end]) not in (";", "+"):
                    end += 1
                if end >= len(args) or end == index + 1:
                    raise UnparsedCommandError("-exec has no end")
                child = _Line(from_input=True)
                nested.extend(self._command(args[index + 1 : end], child, state.copy(), depth + 1))
                index = end + 1
                continue
            if value == "-delete":
                targets.extend(text for word in (starts or [_DOT]) for text in word.values)
            elif value in ("-fprint", "-fprint0", "-fls", "-fprintf") and index + 1 < len(args):
                targets.extend(args[index + 1].values)
            kept.append(args[index])
            index += 1
        return self._segment(
            executable, kept, line, state, depth, nested=nested, write_targets=targets
        )

    def _segment(
        self,
        executable: str,
        args: Sequence[ExpandedWord],
        line: _Line,
        state: _State,
        depth: int,
        *,
        nested: Sequence[CommandSegment] = (),
        write_targets: Sequence[str] = (),
    ) -> CommandSegment:
        self.budget[0] += 1
        if self.budget[0] > MAX_SEGMENTS:
            raise UnparsedCommandError("too many commands")
        return CommandSegment(
            executable=executable,
            env_assignments=tuple(line.env_names),
            write_targets=tuple(write_targets),
            nested=tuple(nested),
            args=(*args, *line.extra_args),
            redirections=tuple(line.redirections),
            assignment_values=tuple(line.env_values),
            data_texts=(*line.data, *line.stdin_texts),
            cwds=state.cwds or (),
            cwd_unknown=state.cwds is None,
            path_changed=state.path_changed or line.path_changed,
            args_from_input=line.from_input,
            depth=depth,
            own_args=tuple(args),
            env_cleared=line.env_cleared,
        )

    # Words -----------------------------------------------------------------

    def _peek(self, word: ExpandedWord) -> str | None:
        """Return the word's one known value, or None."""
        if word.unresolved or len(word.values) != 1:
            return None
        return word.values[0]

    def _single(self, word: ExpandedWord, what: str) -> str:
        value = self._peek(word)
        if value is None:
            raise UnparsedCommandError(f"{what} is not known before the command runs")
        return value

    def _variable(self, name: str, state: _State) -> tuple[str, ...] | None:
        if name in state.variables:
            return state.variables[name]
        if name in _SPECIAL or name.isdigit() or not state.env_trusted:
            return None
        value = self.env.get(name)
        return None if value is None else (value,)

    def _expand(
        self,
        word: _Word,
        state: _State,
        depth: int,
        nested: list[CommandSegment],
        assignment: bool = False,
    ) -> ExpandedWord:
        texts: list[str] = []
        for part in word.parts:
            if isinstance(part, _Opaque):
                if part.nested:
                    nested.extend(self.run(part.nested, state.copy(), depth + 1))
                if part.text:
                    texts.append(part.text)
        pieces = _pieces(word.parts)
        limit = self.limits.max_word_expansions
        alternatives = [pieces] if assignment else _expand_braces(pieces, limit)
        values: list[str] = []
        patterns: list[str] = []
        unresolved = False
        for alternative in alternatives:
            for text, pattern, magic in self._substitute(alternative, state):
                values.append(text)
                if UNKNOWN in text:
                    unresolved = True
                elif magic and not assignment:
                    matches, tried, complete = self._glob(pattern, state)
                    values.extend(matches)
                    patterns.extend(tried)
                    unresolved = unresolved or not complete
        return ExpandedWord(
            word.raw,
            tuple(dict.fromkeys(values)),
            tuple(dict.fromkeys(patterns)),
            unresolved,
            tuple(texts),
        )

    def _substitute(self, pieces: Sequence[_Part], state: _State) -> list[tuple[str, str, bool]]:
        """Return each (value, glob pattern, has wildcard) the pieces can give."""
        combos: list[tuple[str, str, bool]] = [("", "", False)]
        start = 0
        if pieces and _is_char(pieces[0], "~"):
            end = 1
            while (
                end < len(pieces)
                and isinstance(pieces[end], _Lit)
                and not _is_char(pieces[end], "/")
            ):
                end += 1
            prefix_pieces = pieces[1:end]
            prefix = "".join(piece.text for piece in prefix_pieces if isinstance(piece, _Lit))
            if all(isinstance(piece, _Lit) and not piece.quoted for piece in prefix_pieces):
                if prefix == "":
                    combos = [(self.home, _escape_glob(self.home), False)]
                elif prefix == "+" and state.cwds is not None and len(state.cwds) == 1:
                    combos = [(state.cwds[0], _escape_glob(state.cwds[0]), False)]
                else:
                    combos = [(UNKNOWN, UNKNOWN, False)]
                start = end
        limit = self.limits.max_word_expansions
        for piece in pieces[start:]:
            if isinstance(piece, _Lit):
                text = piece.text
                magic = not piece.quoted and text in _GLOB_CHARS
                pattern = _escape_glob(text) if piece.quoted else text
                combos = [(value + text, glob_ + pattern, m or magic) for value, glob_, m in combos]
            elif isinstance(piece, _Var):
                options = self._variable(piece.name, state)
                if options is None:
                    combos = [(v + UNKNOWN, g + UNKNOWN, m) for v, g, m in combos]
                    continue
                grown: list[tuple[str, str, bool]] = []
                for option in options:
                    pattern = _escape_glob(option) if piece.quoted else option
                    magic = not piece.quoted and bool(_GLOB_CHARS & set(option))
                    grown.extend((v + option, g + pattern, m or magic) for v, g, m in combos)
                if len(grown) > limit:
                    raise UnparsedCommandError("too many expansions")
                combos = grown
            else:
                combos = [(v + UNKNOWN, g + UNKNOWN, m) for v, g, m in combos]
        return combos

    def _glob(self, pattern: str, state: _State) -> tuple[list[str], list[str], bool]:
        """Return the files a pattern matches, the absolute patterns tried, and completeness."""
        bases: tuple[str, ...] | None = ("/",) if os.path.isabs(pattern) else state.cwds
        if bases is None:
            return [], [], False
        matches: list[str] = []
        tried: list[str] = []
        limit = self.limits.max_glob_matches
        for base in bases:
            full = os.path.join(base, pattern)
            tried.append(full)
            found = list(itertools.islice(glob.iglob(full, include_hidden=True), limit + 1))
            if len(found) > limit:
                return matches, tried, False
            matches.extend(found)
        return matches, tried, True


def _split_assignment(word: _Word) -> tuple[str, bool, _Word] | None:
    first = word.parts[0] if word.parts else None
    if not isinstance(first, _Lit) or first.quoted:
        return None
    match = _ASSIGNMENT.match(first.text)
    if not match:
        return None
    rest = first.text[match.end() :]
    parts: tuple[_Part, ...] = ((_Lit(rest, False),) if rest else ()) + word.parts[1:]
    return match.group(1), match.group(2) == "+", _Word(parts or (_Lit("", True),), word.raw)


def _writes(op: str, target: ExpandedWord) -> bool:
    """Return True if a redirection can write a file."""
    if op == "<":
        return False
    if op in ("<&", ">&") and not target.unresolved:
        if all(value == "-" or value.rstrip("-").isdigit() for value in target.values):
            return False
        if op == "<&":
            return False
    if target.unresolved:
        return True
    return not all(
        value in HARMLESS_TARGETS or value.startswith("/dev/fd/") for value in target.values
    )


def analyse(
    command: str, *, cwd: str, home: str, env: Mapping[str, str], limits: GuardLimits
) -> tuple[CommandSegment, ...]:
    """Split ``command`` into the segments it runs; raise :class:`UnparsedCommandError`."""
    if len(command.encode("utf-8", "surrogatepass")) > limits.max_command_bytes:
        raise UnparsedCommandError("the command is too long")
    if UNKNOWN in command:
        raise UnparsedCommandError("the command holds a NUL character")
    budget = [0]
    nodes = _Parser(command, 0, limits, budget).parse()
    interpreter = _Interpreter(home=home, env=env, limits=limits, budget=[0])
    return tuple(interpreter.run(nodes, _State(cwds=(cwd,)), 0))


def walk(segments: Sequence[CommandSegment]) -> Iterator[CommandSegment]:
    """Yield every segment, each followed by the segments nested in it."""
    for segment in segments:
        yield segment
        yield from walk(segment.nested)
