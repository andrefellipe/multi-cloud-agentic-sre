"""The local identity file (GC14, SD-7, BR4.2, REQ-012.1).

``~/.config/sre-lab-guard/identity.toml`` names this machine's read-only
identities, so the repository holds no ID: the agent's own Azure CLI folder,
its Entra user's object ID and tenant, and the agent's GitHub machine user. The
human writes it once during setup (W9). It never enters the repository, and it
is a protected path, so the agent can change it neither by a file edit nor by a
shell command.

The file holds exactly these four keys::

    azureConfigDir = "/Users/<you>/.config/sre-lab-agent/azure"
    azureObjectId = "<the agent user's object ID, a GUID>"
    azureTenantId = "<the tenant's ID, a GUID>"
    githubLogin = "<the machine user's login>"

The guard trusts the file only when all of these hold:

- it is a regular file, opened without following a symbolic link;
- the guard's own user owns it and its mode is exactly 0600;
- it is at most 4 KiB of UTF-8 TOML with exactly those keys;
- ``azureConfigDir`` is an absolute path, the two IDs are GUIDs and
  ``githubLogin`` has the shape of a GitHub login.

Otherwise :func:`read_identity_file` raises :class:`IdentityFileError`, and
every identity check that needs the file gives ``none`` with reason
``identity-file`` (SD-7). The error names the fault, never a value from the
file.
"""

import os
import re
import stat
import tomllib
from dataclasses import dataclass
from pathlib import Path

from sre_guard.model import MAX_PATH_LENGTH

IDENTITY_FILE_REASON = "identity-file"
"""The reason code of a verdict that could not use the identity file."""

MAX_IDENTITY_BYTES = 4096

GUID = re.compile(r"[0-9a-fA-F]{8}-(?:[0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}")
GITHUB_LOGIN = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9]|-(?=[A-Za-z0-9])){0,38}")

KEYS = frozenset({"azureConfigDir", "azureObjectId", "azureTenantId", "githubLogin"})


class IdentityFileError(Exception):
    """The identity file is missing, not the user's own, too open, or out of shape."""


@dataclass(frozen=True, slots=True)
class IdentityFile:
    """The read-only identities this machine names. Never logged or written anywhere."""

    azure_config_dir: str
    azure_object_id: str
    azure_tenant_id: str
    github_login: str

    def __repr__(self) -> str:
        return "IdentityFile(<values withheld>)"


def read_identity_file(path: Path, *, uid: int | None = None) -> IdentityFile:
    """Read and check the identity file at ``path``; raise :class:`IdentityFileError`.

    ``uid`` is the owner the file must have, the guard's own user by default.
    """
    owner = os.getuid() if uid is None else uid
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except OSError:
        raise IdentityFileError("the identity file cannot be opened") from None
    try:
        facts = os.fstat(descriptor)
        if not stat.S_ISREG(facts.st_mode):
            raise IdentityFileError("the identity file is not a regular file")
        if facts.st_uid != owner:
            raise IdentityFileError("the identity file belongs to another user")
        if stat.S_IMODE(facts.st_mode) != 0o600:
            raise IdentityFileError("the identity file's mode is not 0600")
        raw = os.read(descriptor, MAX_IDENTITY_BYTES + 1)
    except OSError:
        raise IdentityFileError("the identity file cannot be read") from None
    finally:
        os.close(descriptor)
    if len(raw) > MAX_IDENTITY_BYTES:
        raise IdentityFileError("the identity file is larger than 4 KiB")
    try:
        data = tomllib.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, tomllib.TOMLDecodeError):
        raise IdentityFileError("the identity file is not UTF-8 TOML") from None
    if set(data) != KEYS:
        raise IdentityFileError("the identity file does not hold exactly the four keys")
    values = {key: data[key] for key in KEYS}
    if not all(isinstance(value, str) for value in values.values()):
        raise IdentityFileError("every value in the identity file must be a string")
    folder = values["azureConfigDir"]
    if (
        not folder.startswith("/")
        or len(folder) > MAX_PATH_LENGTH
        or "\x00" in folder
        or folder.rstrip("/") == ""
    ):
        raise IdentityFileError("azureConfigDir is not an absolute folder path")
    for key in ("azureObjectId", "azureTenantId"):
        if GUID.fullmatch(values[key]) is None:
            raise IdentityFileError(f"{key} is not a GUID")
    if GITHUB_LOGIN.fullmatch(values["githubLogin"]) is None:
        raise IdentityFileError("githubLogin is not a GitHub login")
    return IdentityFile(
        azure_config_dir=folder,
        azure_object_id=values["azureObjectId"].lower(),
        azure_tenant_id=values["azureTenantId"].lower(),
        github_login=values["githubLogin"],
    )
