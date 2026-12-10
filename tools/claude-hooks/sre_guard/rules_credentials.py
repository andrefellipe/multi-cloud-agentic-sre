"""Credential selection and stored-credential reads (SD-7, BR4.4, BR4.6, REQ-012.2).

A segment is blocked as ``credential-switch`` when it:

- **sets, exports or unsets a listed variable** in any form the analyser sees:
  ``VAR=x cmd``, a bare ``VAR=x``, ``env VAR=x``, ``env -u VAR``, ``export``,
  ``declare``, ``typeset``, ``local``, ``readonly``, ``unset``, ``read``,
  ``getopts``, ``mapfile``, ``readarray``, ``printf -v``, a ``for`` loop's
  variable, or ``${VAR:=x}``. The listed variables are the policy's
  environment-variable selectors (``AZURE_*`` and ``ARM_*`` less the reviewed
  ``allowedCloudVariables``, the AWS selectors, and GitHub's token and folder
  variables), plus git's own configuration variables (``GIT_CONFIG_*``,
  ``GIT_ASKPASS``), which can set a credential helper;
- **empties the environment** (``env -i``, ``exec -c``), which drops the launch
  command's ``AZURE_CONFIG_DIR`` and token;
- **runs a selector command**: ``az login``, ``az account set``, ``aws configure
  set``, ``gh auth login`` and the rest of the policy's list, and the Keychain
  reads (``security find-generic-password`` and the others, and ``security``'s
  interactive mode);
- **passes a credential flag**: the Azure flags to ``az``, and to ``aws`` and the
  AWS-based tools a ``--profile`` other than the read-only profile;
- **touches git's credential settings**: ``git -c credential.*`` or
  ``--config-env`` of one, ``git config`` naming ``credential`` or ``include``,
  ``git credential``, or a ``git-credential-*`` helper.

Heredoc and here-string bodies that are data still count (BR3.1): a body that
assigns, exports or unsets a listed variable, or that holds a selector command,
blocks too. A word the guard cannot know where it could name a listed variable
raises :class:`UnreadableError`.
"""

import re
from collections.abc import Iterable

from sre_guard.commands import Command, UnreadableError, leading_words, value, values
from sre_guard.environment import ListedVariables
from sre_guard.model import (
    CloudCli,
    CredentialProvider,
    ExpandedWord,
    GuardPolicy,
    SelectorKind,
)

GIT_VARIABLES = ListedVariables(
    [
        "GIT_CONFIG_PARAMETERS",
        "GIT_CONFIG_COUNT",
        "GIT_CONFIG_KEY_*",
        "GIT_CONFIG_VALUE_*",
        "GIT_CONFIG_GLOBAL",
        "GIT_CONFIG_SYSTEM",
        "GIT_ASKPASS",
    ]
)
"""git's configuration variables, which can name a credential helper (BR4.6)."""

PROGRAMS = {
    CredentialProvider.AZURE: frozenset({"az"}),
    CredentialProvider.AWS: frozenset(
        {"aws", "cdk", "sam", "copilot", "eksctl", "serverless", "sls"}
    ),
    CredentialProvider.GITHUB: frozenset({"gh"}),
    CredentialProvider.KEYCHAIN: frozenset({"security"}),
}
"""The programs a provider's flag selectors apply to."""

DECLARERS = frozenset({"export", "declare", "typeset", "local", "readonly", "unset"})
READERS = frozenset({"read", "getopts", "mapfile", "readarray"})
GIT_VALUE_FLAGS = frozenset(
    {"-c", "-C", "--git-dir", "--work-tree", "--namespace", "--super-prefix", "--config-env"}
)
GIT_SETTINGS = ("credential", "include")
SECURITY_INTERACTIVE = frozenset({"-i", "-p"})

ASSIGNMENT = re.compile(r"([A-Za-z_][A-Za-z0-9_]*)\+?=")
NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
DEFAULT_ASSIGNMENT = re.compile(r"([A-Za-z_][A-Za-z0-9_]*):?=")
TEXT_DECLARATION = re.compile(
    r"\b(?:export|unset|declare|typeset|local|readonly)\b([^\n;&|]*)", re.IGNORECASE
)
TEXT_UNSET = re.compile(r"(?:\s-u|--unset)[=\s]+([A-Za-z_][A-Za-z0-9_]*)")
TEXT_GIT_CREDENTIAL = re.compile(r"\bgit\b[^\n]*credential|git-credential-", re.IGNORECASE)


class CredentialRules:
    """The credential selectors of one policy."""

    def __init__(self, policy: GuardPolicy) -> None:
        selectors = policy.credential_selectors
        self.listed = ListedVariables(
            [s.name for s in selectors if s.kind is SelectorKind.ENV_VAR],
            policy.allowed_cloud_variables,
        )
        self.flags: dict[str, list[tuple[str, str | None]]] = {}
        self.commands: dict[str, list[tuple[str, ...]]] = {}
        patterns: list[str] = []
        for selector in selectors:
            if selector.kind is SelectorKind.FLAG:
                for name in PROGRAMS[selector.provider]:
                    entry = (selector.name.casefold(), selector.allowed_value)
                    self.flags.setdefault(name, []).append(entry)
            elif selector.kind is SelectorKind.COMMAND:
                words = tuple(word.casefold() for word in selector.name.split())
                self.commands.setdefault(words[0], []).append(words[1:])
                spaced = r"\s+".join(re.escape(word) for word in words)
                patterns.append(rf"(?<![\w./-]){spaced}(?![\w-])")
        self.text_commands = re.compile("|".join(patterns), re.IGNORECASE) if patterns else None
        aws = [m for m in policy.cloud_cli_read_models if m.cli is CloudCli.AWS]
        families = {name.casefold(): f for f in policy.verb_families for name in f.executables}
        self.value_flags: dict[str, frozenset[str]] = {
            "aws": frozenset(flag.casefold() for flag in (aws[0].value_flags if aws else ())),
        }
        for name, family in families.items():
            self.value_flags.setdefault(name, frozenset(f.casefold() for f in family.value_flags))

    def is_listed(self, name: str) -> bool:
        return name in self.listed or name in GIT_VARIABLES

    def check(self, command: Command) -> bool:
        """Return True if the command picks credentials or reads stored ones."""
        segment = command.segment
        if segment.env_cleared or any(self.is_listed(n) for n in segment.env_assignments):
            return True
        words = (*segment.args, *segment.assignment_values)
        if any(self._defaults(word) for word in words):
            return True
        if any(self._text(text) for text in segment.data_texts):
            return True
        name = command.name
        if name in DECLARERS or name in READERS:
            return any(self._names(word) for word in command.args)
        if name == "printf":
            return self._printf(command.args)
        if name.startswith("git-credential-"):
            return True
        if name == "git":
            return self._git(command.args)
        if name == "security" and self._interactive(command.args):
            return True
        return self._flags(name, command.args) or self._command(name, command.args)

    def _names(self, word: ExpandedWord) -> bool:
        text = value(word)
        if text is None:
            match = ASSIGNMENT.match(word.raw)
            if match is None:
                if word.raw.startswith("-"):
                    return False
                raise UnreadableError("a variable name is not known before the command runs")
            return self.is_listed(match.group(1))
        if text.startswith(("-", "+")):
            return False
        match = ASSIGNMENT.match(text)
        return self.is_listed(match.group(1) if match else text)

    def _defaults(self, word: ExpandedWord) -> bool:
        for text in word.texts:
            match = DEFAULT_ASSIGNMENT.match(text)
            if match and self.is_listed(match.group(1)):
                return True
        return False

    def _printf(self, args: tuple[ExpandedWord, ...]) -> bool:
        words = [value(word) for word in args]
        for index, text in enumerate(words):
            if text == "-v":
                following = words[index + 1] if index + 1 < len(words) else None
                if following is None:
                    raise UnreadableError("printf -v names a variable the guard cannot know")
                if self.is_listed(following):
                    return True
            elif text is not None and text.startswith("-v") and self.is_listed(text[2:]):
                return True
        return False

    def _git(self, args: tuple[ExpandedWord, ...]) -> bool:
        subcommand: str | None = None
        index = 0
        while index < len(args):
            text = value(args[index])
            if text is None:
                raise UnreadableError("a git option is not known before the command runs")
            if not text.startswith("-") or text == "-":
                subcommand = text
                break
            setting: str | None = None
            if text in ("-c", "--config-env"):
                following = args[index + 1] if index + 1 < len(args) else None
                setting = value(following) if following is not None else ""
                if setting is None:
                    raise UnreadableError("a git setting is not known before the command runs")
                index += 2
            else:
                if text.startswith("-c") and text != "-C":
                    setting = text[2:]
                elif text.startswith("--config-env="):
                    setting = text.split("=", 1)[1]
                index += 2 if "=" not in text and text in GIT_VALUE_FLAGS else 1
            if setting is not None:
                folded = setting.casefold()
                if folded.startswith("alias."):
                    raise UnreadableError("a git alias set on the command line")
                if folded.startswith("credential"):
                    return True
        if subcommand is None:
            return False
        folded = subcommand.casefold()
        if folded.startswith("credential"):
            return True
        if folded == "config":
            return any(
                setting in word.casefold()
                for word in values(args[index + 1 :])
                for setting in GIT_SETTINGS
            )
        return False

    def _interactive(self, args: tuple[ExpandedWord, ...]) -> bool:
        for word in args:
            text = value(word)
            if text is None or not text.startswith("-") or text == "-":
                return False
            if text in SECURITY_INTERACTIVE or (not text.startswith("--") and "i" in text[1:]):
                return True
        return False

    def _flags(self, name: str, args: tuple[ExpandedWord, ...]) -> bool:
        entries = self.flags.get(name)
        if not entries:
            return False
        words = values(args)
        for index, word in enumerate(words):
            flag, equals, attached = word.partition("=")
            folded = flag.casefold()
            for selector, allowed in entries:
                if folded != selector:
                    continue
                if allowed is None:
                    return True
                given = attached if equals else (words[index + 1] if index + 1 < len(words) else "")
                if given != allowed:
                    return True
        return False

    def _command(self, name: str, args: tuple[ExpandedWord, ...]) -> bool:
        entries = self.commands.get(name)
        if not entries:
            return False
        longest = max(len(entry) for entry in entries)
        words = leading_words(args, longest, self.value_flags.get(name, frozenset()))
        return any(tuple(words[: len(entry)]) == entry for entry in entries)

    def _text(self, text: str) -> bool:
        """Return True if a data body assigns, exports or unsets a listed variable, or signs in."""
        names: Iterable[str] = (
            *(match.group(1) for match in ASSIGNMENT.finditer(text)),
            *(match.group(1) for match in TEXT_UNSET.finditer(text)),
            *(
                name
                for match in TEXT_DECLARATION.finditer(text)
                for name in NAME.findall(match.group(1))
            ),
        )
        if any(self.is_listed(name) for name in names):
            return True
        if TEXT_GIT_CREDENTIAL.search(text):
            return True
        return self.text_commands is not None and self.text_commands.search(text) is not None
