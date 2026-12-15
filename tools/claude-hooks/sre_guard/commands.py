"""What a shell segment runs, read the same way by every command rule (SD-4, BR3.1, BR3.2).

- **The program.** The executable's last path part, case-folded, because the
  default macOS file system finds ``Terraform`` as ``terraform``. A shell that
  runs a script file (``bash tools/tf.sh lab apply``, ``source x.sh``) counts
  as that script, with the script's own words.
- **The words.** Only the command's own words (``CommandSegment.own_args``),
  never those of a wrapper around it such as ``timeout 5``.
- **Flags.** :func:`readings` reads the verb words after the flags. A flag on
  the family's value-flag list takes the next word; a ``--flag=value`` word is
  one word; any other flag may or may not take a value, so both readings are
  kept, and a rule blocks if either reading is blocked.

A word the guard cannot know before the command runs (an unknown variable, a
command substitution, a brace expansion with several values) raises
:class:`UnreadableError` wherever it could change what the rule decides; the
caller blocks it as ``unparsed-command`` (BR5.2).
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass

from sre_guard.model import CommandSegment, ExpandedWord

SHELLS = frozenset({"sh", "bash", "zsh", "dash", "ksh"})
SHELL_VALUE_OPTIONS = frozenset({"-o", "+o", "-O", "+O", "--rcfile", "--init-file"})
SOURCES = frozenset({"source", "."})


class UnreadableError(Exception):
    """A word the rule needs cannot be known before the command runs."""


def program(executable: str) -> str:
    """Return the program's name: the executable's last path part, case-folded."""
    return executable.rsplit("/", 1)[-1].casefold()


def value(word: ExpandedWord) -> str | None:
    """Return the word's one known value, or None."""
    if word.unresolved or len(word.values) != 1:
        return None
    return word.values[0]


def values(words: Sequence[ExpandedWord]) -> list[str]:
    """Return every word's one known value; raise :class:`UnreadableError` if one has none."""
    found: list[str] = []
    for word in words:
        text = value(word)
        if text is None:
            raise UnreadableError("a word is not known before the command runs")
        found.append(text)
    return found


def flag_with_value(word: ExpandedWord) -> bool:
    """Return True if the word is written as ``--flag=...`` with a literal flag name.

    Such a word is one flag word whatever its value expands to, so an unknown
    value (``--context=$CTX``) does not hide a verb.
    """
    name, equals, _ = word.raw.partition("=")
    return (
        bool(equals)
        and name.startswith("-")
        and len(name) > 1
        and all(char.isalnum() or char in "-_" for char in name)
    )


@dataclass(frozen=True, slots=True)
class Command:
    """The program a segment runs and the words it gets."""

    name: str
    args: tuple[ExpandedWord, ...]
    segment: CommandSegment


def command_of(segment: CommandSegment) -> Command:
    """Return what ``segment`` runs, reading a shell that runs a script as that script."""
    name = program(segment.executable)
    args = segment.own_args
    if name in SOURCES and args:
        script = value(args[0])
        if script is None:
            raise UnreadableError("the script is not known before the command runs")
        return Command(program(script), args[1:], segment)
    if name not in SHELLS:
        return Command(name, args, segment)
    index = 0
    while index < len(args):
        text = value(args[index])
        if text is None:
            raise UnreadableError("a shell option is not known before the command runs")
        if text in ("--", "-"):
            index += 1
            break
        if text in SHELL_VALUE_OPTIONS:
            index += 2
        elif text.startswith("--"):
            index += 1
        elif len(text) > 1 and text[0] in "-+":
            if text[0] == "-" and ("c" in text[1:] or "s" in text[1:]):
                # -c: the analyser judges the string as nested segments; -s: stdin.
                return Command(name, args, segment)
            index += 1
        else:
            break
    if index >= len(args):
        return Command(name, args, segment)
    script = value(args[index])
    if script is None:
        raise UnreadableError("the script is not known before the command runs")
    return Command(program(script), args[index + 1 :], segment)


@dataclass(frozen=True, slots=True)
class Reading:
    """One way to read a command's verb words: the words, and the index after each."""

    words: tuple[str, ...]
    ends: tuple[int, ...]


def readings(
    args: Sequence[ExpandedWord],
    *,
    start: int,
    value_flags: frozenset[str],
    max_words: int,
    relevant: Callable[[tuple[str, ...]], bool],
    more_args: bool = False,
) -> list[Reading]:
    """Return every reading of the verb words of ``args`` from ``start`` (BR3.2).

    Reading stops at ``max_words`` verb words, at ``--``, at the end, or as soon
    as no further verb word could matter (``relevant`` is false). A word that is
    not known where it could matter raises :class:`UnreadableError`; so does the
    end of the words, when ``more_args`` says xargs or ``find -exec`` adds words
    the guard cannot see and a further verb word could still matter.
    """
    found: list[Reading] = []
    seen: set[tuple[int, tuple[str, ...]]] = set()
    queue: list[tuple[int, tuple[str, ...], tuple[int, ...]]] = [(start, (), ())]
    while queue:
        index, words, ends = queue.pop()
        if (index, words) in seen:
            continue
        seen.add((index, words))
        matters = len(words) < max_words and relevant(words)
        if not matters or index >= len(args):
            if matters and more_args:
                raise UnreadableError("xargs or find adds words that could hold a verb")
            found.append(Reading(words, ends))
            continue
        text = value(args[index])
        if text is None:
            if not flag_with_value(args[index]):
                raise UnreadableError("a verb word is not known before the command runs")
            queue.append((index + 1, words, ends))
            continue
        if text == "--":
            found.append(Reading(words, ends))
            continue
        if text.startswith("-") and len(text) > 1:
            if "=" in text:
                queue.append((index + 1, words, ends))
            elif text.casefold() in value_flags:
                queue.append((index + 2, words, ends))
            else:
                queue.append((index + 1, words, ends))
                queue.append((index + 2, words, ends))
            continue
        queue.append((index + 1, (*words, text.casefold()), (*ends, index + 1)))
    return found


def first_operand(words: Sequence[str], value_flags: frozenset[str]) -> int | None:
    """Return the index of the first of ``words`` that is not a flag or a flag's value."""
    index = 0
    while index < len(words):
        word = words[index]
        if not word.startswith("-") or word == "-":
            return index
        index += 2 if word in value_flags else 1
    return None


def leading_words(
    args: Sequence[ExpandedWord], count: int, value_flags: frozenset[str] = frozenset()
) -> list[str]:
    """Return up to ``count`` leading non-flag words, case-folded, skipping flags and values.

    Raises :class:`UnreadableError` for an unknown word before ``count`` are found.
    """
    found: list[str] = []
    index = 0
    while index < len(args) and len(found) < count:
        text = value(args[index])
        if text is None:
            if not flag_with_value(args[index]):
                raise UnreadableError("a command word is not known before the command runs")
            index += 1
            continue
        if text.startswith("-") and len(text) > 1:
            index += 2 if "=" not in text and text.casefold() in value_flags else 1
            continue
        found.append(text.casefold())
        index += 1
    return found
