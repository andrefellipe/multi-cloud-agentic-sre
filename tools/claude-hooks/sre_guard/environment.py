"""The environment the identity checks see (GC15, SD-7, BR8.2, REQ-012.3).

The guard runs as a hook, so it has the environment Claude Code was started
with: the launch command's (SD-8). The agent's shell adds the shell startup
files on top of it. So before each identity check the guard looks at both:

- **Its own environment.** It may hold no listed variable other than the two
  the launch command sets, ``AZURE_CONFIG_DIR`` and the agent's token variable
  (``GH_TOKEN``). Any other one gives the reason ``env-selector``.
- **The startup files.** Each is read as text, never run. A line that names a
  listed variable outside a whole-line comment gives the reason
  ``startup-file-selector``. Naming is enough; no assignment is parsed. A
  startup file the guard cannot read, or one over 1 MiB, counts as naming one.

Both reasons make the verdict ``other``.

The listed variables are the policy's environment-variable credential
selectors (BR4.4, BR4.6). A name ending in ``*`` stands for every variable that
starts with the text before it, such as ``AZURE_*``; a name on the reviewed
``allowedCloudVariables`` list is never listed.
"""

import re
from collections.abc import Iterable, Mapping
from pathlib import Path

ENV_SELECTOR = "env-selector"
STARTUP_FILE_SELECTOR = "startup-file-selector"

MAX_STARTUP_BYTES = 1024 * 1024
"""The largest startup file the guard reads; a larger one counts as naming a variable."""

WORD = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


class ListedVariables:
    """The variables that pick a credential, a CLI folder or a sign-in (SD-7)."""

    def __init__(self, names: Iterable[str], allowed: Iterable[str] = ()) -> None:
        exact: set[str] = set()
        prefixes: set[str] = set()
        for name in names:
            if name.endswith("*"):
                prefixes.add(name[:-1])
            else:
                exact.add(name)
        self.exact = frozenset(exact)
        self.prefixes = tuple(sorted(prefixes))
        self.allowed = frozenset(allowed)

    def __contains__(self, name: object) -> bool:
        if not isinstance(name, str) or name in self.allowed:
            return False
        return name in self.exact or name.startswith(self.prefixes)

    def named_in(self, text: str) -> bool:
        """Return True if ``text`` names a listed variable as a whole word."""
        return any(word in self for word in WORD.findall(text))


def check_environment(
    env: Mapping[str, str], listed: ListedVariables, launch_variables: Iterable[str]
) -> str | None:
    """Return ``env-selector`` if the guard's environment holds a listed variable it should not."""
    allowed = frozenset(launch_variables)
    for name in env:
        if name in listed and name not in allowed:
            return ENV_SELECTOR
    return None


def _startup_text(path: Path) -> str | None:
    """Return the file's text, "" if it does not exist, or None if it cannot be trusted."""
    try:
        with path.open("rb") as handle:
            raw = handle.read(MAX_STARTUP_BYTES + 1)
    except (FileNotFoundError, NotADirectoryError):
        return ""
    except OSError:
        return None
    if len(raw) > MAX_STARTUP_BYTES:
        return None
    return raw.decode("utf-8", "replace")


def scan_startup_files(paths: Iterable[Path], listed: ListedVariables) -> str | None:
    """Return ``startup-file-selector`` if a startup file names a listed variable."""
    for path in paths:
        text = _startup_text(path)
        if text is None:
            return STARTUP_FILE_SELECTOR
        for line in text.splitlines():
            if line.lstrip().startswith("#"):
                continue
            if listed.named_in(line):
                return STARTUP_FILE_SELECTOR
    return None
