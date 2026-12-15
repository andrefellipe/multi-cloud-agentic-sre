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
  ``GIT_ASKPASS``), which can set a credential helper, and the variables that
  pick SSH's program, key agent or passphrase helper (``GIT_SSH``,
  ``GIT_SSH_COMMAND``, ``GIT_SSH_VARIANT``, ``GIT_PROXY_COMMAND``,
  ``SSH_ASKPASS``, ``SSH_ASKPASS_REQUIRE``, ``SSH_AUTH_SOCK``);
- **empties the environment** (``env -i``, ``exec -c``), which drops the launch
  command's ``AZURE_CONFIG_DIR`` and token;
- **runs a selector command**: ``az login``, ``az account set``, ``aws configure
  set``, ``gh auth login`` and the rest of the policy's list, and ``security``
  in any form, since the Keychain holds your own secrets and the agent's token;
- **passes a credential flag**: the Azure flags to ``az``, and to ``aws`` and the
  AWS-based tools a ``--profile`` other than the read-only profile;
- **touches git's credential settings**: ``git -c credential.*`` or
  ``--config-env`` of one, ``git config`` naming ``credential`` or ``include``,
  ``git credential``, or a ``git-credential-*`` helper;
- **uses SSH, which signs in with your own key** (BR4.6 extended): the SSH
  programs (``ssh``, ``scp``, ``sftp``, ``ssh-add``, ``ssh-agent``,
  ``ssh-keygen``, ``ssh-copy-id``); ``rsync`` to a remote or with a remote
  shell; a git word that is an SSH remote (``ssh://``, ``git+ssh://``,
  ``ext::``, ``user@host:path``, ``host.domain:path``, and any ``host:path``
  in the repository place of ``push``, ``pull``, ``fetch``, ``clone`` and
  ``ls-remote``); and git settings that redirect a remote or its transport
  (``remote.*``, ``url.*``, ``core.sshCommand``, ``core.gitProxy``,
  ``core.askPass``) given with ``-c`` or ``--config-env``, or written with
  ``git config``, whose reads with ``--get`` or ``--list`` still pass.

Heredoc and here-string bodies that are data still count (BR3.1): a body that
assigns, exports or unsets a listed variable, or that holds a selector command,
blocks too. A word the guard cannot know where it could name a listed variable
raises :class:`UnreadableError`.
"""

import re
from collections.abc import Iterable, Sequence

from sre_guard.commands import (
    Command,
    UnreadableError,
    first_operand,
    flag_with_value,
    leading_words,
    value,
    values,
)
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
        "GIT_SSH",
        "GIT_SSH_COMMAND",
        "GIT_SSH_VARIANT",
        "GIT_PROXY_COMMAND",
        "SSH_ASKPASS",
        "SSH_ASKPASS_REQUIRE",
        "SSH_AUTH_SOCK",
    ]
)
"""git's configuration variables, which can name a credential helper, and the
variables that pick SSH's program, key agent or passphrase helper (BR4.6)."""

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
GIT_REMOTE_SETTINGS = ("remote.", "url.", "core.sshcommand", "core.gitproxy", "core.askpass")
"""git settings that redirect a remote or pick its transport or password helper."""
GIT_CONFIG_READS = frozenset(
    {
        "--get",
        "--get-all",
        "--get-regexp",
        "--get-urlmatch",
        "--get-color",
        "--get-colorbool",
        "-l",
        "--list",
    }
)
"""The flags that make ``git config`` read rather than write. ``--show-origin`` and
``--show-scope`` only change how a read prints, so they do not count on their own."""
GIT_CONFIG_READ_SUBCOMMANDS = frozenset({"get", "list"})
"""The subcommands of newer git that make ``git config`` read."""
GIT_CONFIG_WRITE_SUBCOMMANDS = frozenset(
    {"set", "unset", "rename-section", "remove-section", "edit"}
)
"""The subcommands of newer git that make ``git config`` write, whatever flags follow."""
GIT_CONFIG_WRITES = frozenset(
    {
        "--add",
        "--replace-all",
        "--unset",
        "--unset-all",
        "--rename-section",
        "--remove-section",
        "--edit",
        "-e",
    }
)
"""The flags that make ``git config`` write, whatever else it carries."""
GIT_CONFIG_VALUE_FLAGS = frozenset(
    {"-f", "--file", "--blob", "-t", "--type", "--default", "--value", "--url", "--comment"}
)
"""The ``git config`` flags that take the next word as their value."""
SSH_PROGRAMS = frozenset(
    {"ssh", "scp", "sftp", "ssh-add", "ssh-agent", "ssh-keygen", "ssh-copy-id"}
)
"""Programs that use or manage SSH keys, which are yours, not the agent's."""
KEYCHAIN_PROGRAMS = frozenset({"security"})
"""The macOS Keychain's command line, blocked in every form (BR4.6 extended)."""
GIT_REMOTE_PLACES: dict[str, frozenset[str]] = {
    "push": frozenset({"-o", "--push-option", "--repo", "--receive-pack", "--exec"}),
    "fetch": frozenset(
        {
            "-o",
            "--server-option",
            "--upload-pack",
            "--depth",
            "--deepen",
            "--shallow-since",
            "--shallow-exclude",
            "-j",
            "--jobs",
            "--negotiation-tip",
            "--refmap",
        }
    ),
    "pull": frozenset(
        {
            "-o",
            "--server-option",
            "--upload-pack",
            "--depth",
            "--deepen",
            "--shallow-since",
            "--shallow-exclude",
            "-j",
            "--jobs",
            "--negotiation-tip",
            "-s",
            "--strategy",
            "-X",
            "--strategy-option",
        }
    ),
    "clone": frozenset(
        {
            "-o",
            "--origin",
            "-b",
            "--branch",
            "-u",
            "--upload-pack",
            "--reference",
            "--reference-if-able",
            "--separate-git-dir",
            "--depth",
            "--shallow-since",
            "--shallow-exclude",
            "--template",
            "-c",
            "--config",
            "-j",
            "--jobs",
            "--server-option",
            "--filter",
            "--bundle-uri",
            "--ref-format",
            "--revision",
        }
    ),
    "ls-remote": frozenset({"-o", "--server-option", "--upload-pack", "--sort"}),
    "fetch-pack": frozenset({"--upload-pack", "--exec", "--depth"}),
    "send-pack": frozenset({"--receive-pack", "--exec"}),
    "request-pull": frozenset(),
}
"""git's subcommands that take a repository as an operand, with the flags of each that
take the next word as their value. The repository is the first operand, but for
``request-pull`` (:data:`GIT_REPOSITORY_OPERANDS`)."""
GIT_REPOSITORY_OPERANDS: dict[str, tuple[int, ...]] = {"request-pull": (1,)}
"""The operands that are a repository, where it is not the first (``request-pull
<start> <url>``)."""
GIT_NESTED_PLACES: dict[str, dict[str, tuple[frozenset[str], tuple[int, ...]]]] = {
    "remote": {
        "add": (frozenset({"-t", "-m"}), (1,)),
        "set-url": (frozenset(), (1, 2)),
    },
    "submodule": {
        "add": (frozenset({"-b", "--branch", "--name", "--reference", "--depth"}), (0,)),
    },
}
"""git's subcommands whose own subcommand takes a URL: its value flags, and which of
its operands are a URL (``remote add <name> <url>``, ``submodule add <url>``)."""
GIT_REPOSITORY_FLAGS: dict[str, frozenset[str]] = {
    "push": frozenset({"--repo"}),
    "archive": frozenset({"--remote"}),
}
"""git flags whose value is a repository (``push --repo``, ``archive --remote``)."""

SSH_URL = re.compile(r"(?:ssh|git\+ssh|ssh\+git)://|ext::", re.IGNORECASE)
SCP_WITH_USER = re.compile(r"[A-Za-z0-9._-]+@[A-Za-z0-9.-]+:")
SCP_WITH_DOMAIN = re.compile(r"[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}:(?!//)")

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
        if name in KEYCHAIN_PROGRAMS or name in SSH_PROGRAMS:
            return True
        if name == "rsync":
            return _rsync_remote(command.args)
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
                if folded.startswith(("credential", *GIT_REMOTE_SETTINGS)):
                    return True
        if subcommand is None:
            return False
        rest = args[index + 1 :]
        known = [text for word in rest if (text := value(word)) is not None]
        if any(SSH_URL.match(word) for word in _word_values(known)):
            return True
        folded = subcommand.casefold()
        if folded.startswith("credential"):
            return True
        if folded == "config":
            words = values(rest)
            return any(
                setting in word.casefold() for word in words for setting in GIT_SETTINGS
            ) or _config_writes_remote(words)
        return _git_remote_place(folded, rest)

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


def _word_values(words: Iterable[str]) -> list[str]:
    """Return each word, and for a ``--flag=value`` word its value as well."""
    found: list[str] = []
    for word in words:
        found.append(word)
        if word.startswith("-") and "=" in word:
            found.append(word.split("=", 1)[1])
    return found


def _ssh_remote(word: str, *, place: bool) -> bool:
    """Return True if ``word``, in a place that takes a repository, is an SSH remote.

    Always: an ``ssh://``, ``git+ssh://`` or ``ext::`` URL, ``user@host:path``,
    and ``host.domain:path``. With ``place``, where the word can only be a
    repository, any ``host:path`` too: git reads a word with a colon and no
    slash before it as an SSH remote, as rsync does. A git word outside such a
    place (a message, a ``rev:path``, a refspec) is judged only by
    :data:`SSH_URL`, in :meth:`CredentialRules._git`.
    """
    if SSH_URL.match(word) or SCP_WITH_USER.match(word) or SCP_WITH_DOMAIN.match(word):
        return True
    host, colon, rest = word.partition(":")
    if not place or not colon or not host or "/" in host or word.startswith("-"):
        return False
    return not rest.startswith("//")


def config_writes(words: Sequence[str]) -> bool:
    """Return True unless ``git config`` with ``words`` only reads.

    It reads with the ``get`` and ``list`` subcommands, or with a read flag
    (``--get``, ``--list`` and the others in :data:`GIT_CONFIG_READS`), and no
    write flag or write subcommand. Anything else may write, the bare ``key
    value`` form included, in any scope; so does a bare ``key``, which reads but
    is not told from a write here.
    """
    folded = [word.casefold() for word in words]
    if any(word in GIT_CONFIG_WRITES for word in folded):
        return True
    operand = first_operand(folded, GIT_CONFIG_VALUE_FLAGS)
    if operand is not None and folded[operand] in GIT_CONFIG_WRITE_SUBCOMMANDS:
        return True
    if operand is not None and folded[operand] in GIT_CONFIG_READ_SUBCOMMANDS:
        return False
    return not any(word in GIT_CONFIG_READS for word in folded)


def _config_writes_remote(words: list[str]) -> bool:
    """Return True if ``git config`` with ``words`` writes a remote or transport setting."""
    if not config_writes(words):
        return False
    return any(word.casefold().startswith(GIT_REMOTE_SETTINGS) for word in words)


def _place_word(word: ExpandedWord | None) -> str:
    """Return a word that stands in a repository's place, or raise if it is unknown."""
    if word is None:
        return ""
    text = value(word)
    if text is None:
        raise UnreadableError("a git repository is not known before the command runs")
    return text


def _git_remote_place(subcommand: str, args: tuple[ExpandedWord, ...]) -> bool:
    """Return True if a git subcommand's repository is an SSH remote, in any spelling.

    The repository is the value of ``push --repo`` or ``archive --remote``; for
    the subcommands in :data:`GIT_REMOTE_PLACES` its operand after the flags;
    and the URL operands of ``remote add``, ``remote set-url`` and ``submodule
    add`` (:data:`GIT_NESTED_PLACES`). No other word is read as a repository.
    """
    flags = GIT_REPOSITORY_FLAGS.get(subcommand, frozenset())
    for index, word in enumerate(args):
        text = value(word)
        flag, equals, _ = (word.raw if text is None else text).partition("=")
        if flag in flags:
            following = args[index + 1] if index + 1 < len(args) else None
            given = _place_word(word).partition("=")[2] if equals else _place_word(following)
            if _ssh_remote(given, place=True):
                return True
    if subcommand in GIT_REMOTE_PLACES:
        wanted = GIT_REPOSITORY_OPERANDS.get(subcommand, (0,))
        return _remote_operands(args, GIT_REMOTE_PLACES[subcommand], wanted)
    nested = GIT_NESTED_PLACES.get(subcommand)
    if nested is None:
        return False
    verb = _operands(args, frozenset(), 0)
    if not verb or verb[0][1].casefold() not in nested:
        return False
    value_flags, wanted = nested[verb[0][1].casefold()]
    return _remote_operands(args[verb[0][0] + 1 :], value_flags, wanted)


def _remote_operands(
    args: Sequence[ExpandedWord], value_flags: frozenset[str], wanted: tuple[int, ...]
) -> bool:
    """Return True if one of the ``wanted`` operands of ``args`` is an SSH remote."""
    operands = _operands(args, value_flags, max(wanted))
    return any(_ssh_remote(operands[i][1], place=True) for i in wanted if i < len(operands))


def _operands(
    args: Sequence[ExpandedWord], value_flags: frozenset[str], last: int
) -> list[tuple[int, str]]:
    """Return the operands of ``args`` up to the one at position ``last``, with their indexes.

    Flags, and the next word of each flag in ``value_flags``, are skipped; every
    word after ``--`` is an operand. A word the guard cannot know before these
    operands raises :class:`UnreadableError`, since it may be one of them.
    """
    found: list[tuple[int, str]] = []
    operands_only = False
    index = 0
    while index < len(args) and len(found) <= last:
        word = args[index]
        text = value(word)
        if operands_only:
            found.append((index, _place_word(word)))
        elif text is None:
            if not flag_with_value(word):
                raise UnreadableError("a word before git's repository is not known")
        elif text == "--":
            operands_only = True
        elif text.startswith("-") and len(text) > 1:
            index += 2 if "=" not in text and text in value_flags else 1
            continue
        else:
            found.append((index, text))
        index += 1
    return found


def _rsync_remote(args: tuple[ExpandedWord, ...]) -> bool:
    """Return True if rsync reaches a remote or runs a remote shell (``-e``, ``--rsh``)."""
    for word in values(args):
        if word in ("-e", "--rsh") or word.startswith("--rsh="):
            return True
        if not word.startswith("-") and (
            word.casefold().startswith("rsync://") or _ssh_remote(word, place=True)
        ):
            return True
    return False
