"""The Azure CLI read model (SD-5, BR3.8, REQ-011.2).

**The command.** The command words are the words after ``az`` up to the first
word that starts with ``-``. Anything that would change how they are read
blocks as ``unparsed-command``: a flag before them, a word the guard cannot
know (anywhere in the segment, since it could become a flag or a word), words
added by xargs or ``find -exec``, or a response file (``@file``) among them.
``--debug`` blocks as ``cloud-cli-not-read``, because it writes request
details to the error output. ``az --version``, ``az --help`` and ``az -h``
alone are allowed: they call no Azure API.

**The checks, in order:**

1. **Not a secret read.** No ``secretReads`` command is a prefix of the command
   words, and no command word matches a secret read's word pattern
   (``keys``, ``secret``, ``credential``, ``connection-string``,
   ``appsettings``, ``sas``, ``token``), case-folded and inside the word. Nor
   do the command words start with an entry of the model's
   ``deniedEvenIfRead`` list (empty for ``az`` today).
2. **A read.** The last command word is a read operation (``show``, ``list``,
   ``get``, ``query``, ``exists``, or starts with ``check-``, ``list-`` or
   ``show-``), or the command is a named read or a reviewed exception.
3. **``az rest`` only as an ARM read.** The method is GET, given or by default;
   the URL is on the model's endpoint (``https://management.azure.com/``) or a
   path the CLI resolves against it; and only the model's ``restFlags`` appear.

Everything else is ``cloud-cli-not-read``. An allowed command then needs the
session's Azure verdict (SD-7), which ``main`` checks.
"""

import re
from collections.abc import Sequence

from sre_guard.commands import Command, UnreadableError, values
from sre_guard.model import CloudCli, CloudCliReadModel, GuardPolicy, SecretReadRef
from sre_guard.reasons import CLOUD_CLI_NOT_READ

UNGATED = (["--version"], ["--help"], ["-h"])
"""Whole commands that call no Azure API, so they need no identity check."""


def is_ungated(command: Command) -> bool:
    """Return True for ``az --version`` and the help forms, which call no Azure API."""
    try:
        return values(command.args) in UNGATED
    except UnreadableError:
        return False


def denied(text: str, entries: Sequence[str]) -> bool:
    """Return True if the command words ``text`` start with an entry (``x*`` is a prefix)."""
    for entry in entries:
        folded = entry.casefold()
        if folded.endswith("*"):
            if text.startswith(folded[:-1]):
                return True
        elif text == folded or text.startswith(folded + " "):
            return True
    return False


def read_operation(word: str, operations: Sequence[str]) -> bool:
    """Return True if ``word`` is one of the read operations (``x*`` is a prefix)."""
    for operation in operations:
        folded = operation.casefold()
        if folded.endswith("*"):
            if word.startswith(folded[:-1]):
                return True
        elif word == folded:
            return True
    return False


class AzureRules:
    """The Azure read model of one policy."""

    def __init__(self, policy: GuardPolicy) -> None:
        models = [model for model in policy.cloud_cli_read_models if model.cli is CloudCli.AZ]
        self.model: CloudCliReadModel | None = models[0] if models else None
        self.secret_reads: tuple[SecretReadRef, ...] = policy.secret_reads
        self.patterns = tuple(
            re.compile(ref.cli_word_pattern, re.IGNORECASE)
            for ref in policy.secret_reads
            if ref.cli_word_pattern is not None
        )

    def check(self, command: Command) -> str | None:
        """Return ``cloud-cli-not-read`` or None; raise :class:`UnreadableError` (SD-5)."""
        if command.segment.args_from_input:
            raise UnreadableError("xargs or find adds words to an az command")
        words = values(command.args)
        if words in UNGATED:
            return None
        if "--debug" in words:
            return CLOUD_CLI_NOT_READ
        if words and words[0].startswith("-"):
            raise UnreadableError("a flag comes before the az command words")
        command_words: list[str] = []
        for word in words:
            if word.startswith("-"):
                break
            if word.startswith("@"):
                raise UnreadableError("a response file among the az command words")
            command_words.append(word.casefold())
        model = self.model
        if model is None or not command_words or self._secret(command_words):
            return CLOUD_CLI_NOT_READ
        if denied(" ".join(command_words), model.denied_even_if_read):
            return CLOUD_CLI_NOT_READ
        if command_words == ["rest"]:
            return None if self._rest(words[1:], model) else CLOUD_CLI_NOT_READ
        named = {entry.casefold() for entry in (*model.read_commands, *model.read_only_exceptions)}
        if " ".join(command_words) in named:
            return None
        if read_operation(command_words[-1], model.read_operations):
            return None
        return CLOUD_CLI_NOT_READ

    def _secret(self, command_words: list[str]) -> bool:
        for ref in self.secret_reads:
            for entry in ref.cli_commands:
                parts = entry.casefold().split()
                if command_words[: len(parts)] == parts:
                    return True
        return any(pattern.search(word) for pattern in self.patterns for word in command_words)

    def _rest(self, words: Sequence[str], model: CloudCliReadModel) -> bool:
        """Return True if an ``az rest`` call is a GET on Azure Resource Manager."""
        allowed = frozenset(flag.casefold() for flag in model.rest_flags)
        method: str | None = None
        url: str | None = None
        index = 0
        while index < len(words):
            word = words[index]
            name, equals, attached = word.partition("=")
            folded = name.casefold()
            if not word.startswith("-") or folded not in allowed:
                return False
            if equals:
                text, index = attached, index + 1
            elif index + 1 < len(words):
                text, index = words[index + 1], index + 2
            else:
                return False
            if folded in ("--method", "-m"):
                method = text
            elif folded in ("--url", "--uri", "-u"):
                url = text
        if url is None or model.rest_url_prefix is None:
            return False
        if method is not None and method.casefold() != "get":
            return False
        if url.startswith("/"):
            return not url.startswith("//")
        return url.casefold().startswith(model.rest_url_prefix.casefold())
