"""The verb families: infrastructure, cluster, Git and GitHub writes (BR3.2 to BR3.5, BR3.7).

Each segment whose program belongs to a family is read after its flags
(``commands.readings``), and blocked with the family's rule when a reading
matches a blocked verb:

- ``terraform-write``, ``kubectl-write``, ``helm-write`` (BR3.4, REQ-010.1);
- ``git-remote-write`` and ``github-write`` (BR3.5, REQ-011.1);
- ``infra-tool-write`` (BR3.7, REQ-011.1).

Three readings are in code because they are not verb words:

- **Push destinations.** A ``git push`` operand whose destination, after a
  leading ``+``, the part after ``:`` and ``refs/heads/``, is a protected
  branch (``main``) is blocked, as ``guard-bash.sh`` blocked it.
- **gh api.** A method other than GET, or a field (``-f``, ``-F``, ``--field``,
  ``--raw-field``, ``--input``) is blocked, except a ``graphql`` call whose
  fields hold no ``mutation`` and read no file (BR3.5).
- **Dry runs (SD-4, BR3.3).** A kubectl or helm segment is exempt only when it
  carries ``--dry-run`` among its own words before ``--``, and every
  ``--dry-run`` there is bare or has the value ``client`` or ``server``; a
  segment that also gets words from xargs or find is never exempt.
"""

from collections.abc import Sequence
from dataclasses import dataclass

from sre_guard.commands import (
    Command,
    UnreadableError,
    readings,
    values,
)
from sre_guard.model import ExpandedWord, GuardPolicy, VerbFamily

ANYWHERE_WORDS = 4
"""How many verb words a verb-anywhere family looks through (func azure functionapp publish)."""

GH_API_VALUE_FLAGS = frozenset(
    {"-H", "--header", "-q", "--jq", "-t", "--template", "-p", "--preview", "--hostname", "--cache"}
)
GH_API_FIELDS = ("-f", "-F", "--field", "--raw-field")


@dataclass(frozen=True, slots=True)
class BlockedVerb:
    """One blocked-verb entry: its verb words and an optional argument condition."""

    verbs: tuple[str, ...]
    condition: str | None


def parse_entry(entry: str) -> BlockedVerb:
    words = entry.split()
    if words[-1][0] in "-+:":
        return BlockedVerb(tuple(word.casefold() for word in words[:-1]), words[-1])
    return BlockedVerb(tuple(word.casefold() for word in words), None)


def condition_holds(condition: str, words: Sequence[str]) -> bool:
    """Return True if one of ``words`` meets the entry's argument condition."""
    long = condition.casefold()
    for word in words:
        folded = word.casefold()
        if condition in ("+*", ":*"):
            if folded.startswith(condition[0]):
                return True
        elif condition.endswith("*"):
            if folded.startswith(long[:-1]):
                return True
        elif condition.startswith("--"):
            if folded == long or folded.startswith(long + "="):
                return True
        elif word.startswith("-") and not word.startswith("--") and condition[1] in word[1:]:
            return True
    return False


def push_destination(operand: str) -> str:
    """Return the branch a push refspec writes, case-folded."""
    target = operand.removeprefix("+")
    if ":" in target:
        target = target.split(":", 1)[1]
    return target.removeprefix("refs/heads/").casefold()


def pushes_to(words: Sequence[str], protected: frozenset[str], value_flags: frozenset[str]) -> bool:
    """Return True if a push operand names a protected branch as its destination."""
    index = 0
    while index < len(words):
        word = words[index]
        if word.startswith("-") and len(word) > 1:
            index += 2 if "=" not in word and word.casefold() in value_flags else 1
            continue
        if push_destination(word) in protected:
            return True
        index += 1
    return False


def gh_api_writes(words: Sequence[str]) -> bool:
    """Return True if a ``gh api`` call can write (BR3.5)."""
    method: str | None = None
    fields: list[tuple[str, str]] = []
    graphql = False
    index = 0
    while index < len(words):
        word = words[index]
        following = words[index + 1] if index + 1 < len(words) else ""
        step = 1
        if word in ("-X", "--method"):
            method, step = following, 2
        elif word.startswith("--method="):
            method = word.split("=", 1)[1]
        elif word.startswith("-X"):
            method = word[2:]
        elif word in GH_API_FIELDS:
            fields.append((word, following))
            step = 2
        elif word.startswith(("--field=", "--raw-field=")):
            flag, _, text = word.partition("=")
            fields.append((flag, text))
        elif word.startswith(("-f", "-F")) and not word.startswith("--"):
            fields.append((word[:2], word[2:]))
        elif word == "--input" or word.startswith("--input="):
            return True
        elif word in GH_API_VALUE_FLAGS:
            step = 2
        elif not word.startswith("-") and word.casefold() == "graphql":
            graphql = True
        index += step
    if method is not None and method.casefold() != "get":
        return True
    if fields and not graphql:
        return True
    for flag, text in fields:
        if "mutation" in text.casefold():
            return True
        if flag in ("-F", "--field") and "=@" in text:
            return True
    return False


def dry_run_exempt(args: Sequence[ExpandedWord], more_args: bool) -> bool:
    """Return True if the segment's own words make it a dry run (SD-4, BR3.3)."""
    if more_args:
        return False
    seen = False
    for word in args:
        if word.unresolved or len(word.values) != 1:
            return False
        text = word.values[0]
        if text == "--":
            break
        if text == "--dry-run":
            seen = True
        elif text.startswith("--dry-run="):
            seen = True
            if text.split("=", 1)[1].casefold() not in ("client", "server"):
                return False
    return seen


class VerbRules:
    """The verb families of one policy."""

    def __init__(self, policy: GuardPolicy) -> None:
        self.families: dict[str, VerbFamily] = {}
        self.entries: dict[str, tuple[BlockedVerb, ...]] = {}
        for family in policy.verb_families:
            self.entries[family.rule] = tuple(parse_entry(e) for e in family.blocked_verbs)
            for name in family.executables:
                self.families[name.casefold()] = family

    def check(self, command: Command) -> str | None:
        """Return the rule that blocks ``command``, or None. Raises :class:`UnreadableError`."""
        family = self.families.get(command.name)
        if family is None:
            return None
        if self._blocked(command, family):
            if family.dry_run_exempt and dry_run_exempt(
                command.args, command.segment.args_from_input
            ):
                return None
            return family.rule
        return None

    def _blocked(self, command: Command, family: VerbFamily) -> bool:
        entries = self.entries[family.rule]
        flags = frozenset(flag.casefold() for flag in family.value_flags)
        leading = {name.casefold(): count for name, count in family.leading_operands.items()}
        more = command.segment.args_from_input
        args = command.args
        if family.verb_anywhere:
            max_words = ANYWHERE_WORDS

            def relevant(words: tuple[str, ...]) -> bool:
                return True

        else:
            max_words = max(len(entry.verbs) for entry in entries)

            def relevant(words: tuple[str, ...]) -> bool:
                if not words:
                    return True
                return any(
                    entry.verbs[: len(words)] == words and len(entry.verbs) > len(words)
                    for entry in entries
                )

        found = readings(
            args,
            start=leading.get(command.name, 0),
            value_flags=flags,
            max_words=max_words,
            relevant=relevant,
            more_args=more,
        )
        for reading in found:
            for entry in entries:
                end = _match(entry, reading.words, reading.ends, family.verb_anywhere)
                if end is None:
                    continue
                if entry.condition is None:
                    return True
                if more:
                    raise UnreadableError("xargs or find adds words the condition depends on")
                if condition_holds(entry.condition, values(args[end:])):
                    return True
            if not reading.words:
                continue
            rest = args[reading.ends[0] :]
            first = reading.words[0]
            if family.protected_branches and first == "push":
                if more:
                    raise UnreadableError("xargs or find adds words that could name a branch")
                protected = frozenset(b.casefold() for b in family.protected_branches)
                if pushes_to(values(rest), protected, flags):
                    return True
            if command.name == "gh" and first == "api":
                if more:
                    raise UnreadableError("xargs or find adds words to gh api")
                if gh_api_writes(values(rest)):
                    return True
        return False


def _match(
    entry: BlockedVerb, words: tuple[str, ...], ends: tuple[int, ...], anywhere: bool
) -> int | None:
    """Return the index after the entry's verb words in this reading, or None."""
    if anywhere:
        for position, word in enumerate(words):
            if word == entry.verbs[0]:
                return ends[position]
        return None
    size = len(entry.verbs)
    if len(words) >= size and words[:size] == entry.verbs:
        return ends[size - 1]
    return None
