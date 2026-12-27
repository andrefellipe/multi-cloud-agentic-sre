"""The verdict store (GC13, SD-7, BR4.7, BR4.8, REQ-012.1).

Each identity verdict is one small JSON file per session and provider in the
guard's state folder, ``~/Library/Caches/sre-lab-guard/``, outside the
repository. The folder is owner-only (0700) and a protected path, so neither a
file edit nor a shell command of the agent can write it; only the guard does.

- **What a file holds.** The session ID, the provider, the status, the time of
  the check, the latest change time of the files the verdict rests on, a
  reason code, and the launch fingerprint: a SHA-256 digest of the launch
  environment the check ran under (see :func:`sre_guard.identity.launch_fingerprint`).
  Never an identity, an ID other than the session's, or a token. A file without
  the fingerprint, as written before it was added, is out of shape and so reads
  as no verdict.
- **Writing.** The verdict is written whole to a new temporary file, created
  exclusively at mode 0600, and then put in place. A first verdict is linked
  into place, which fails if another check got there first: the first written
  verdict stands and the other check reads it (BR4.7). A recheck replaces the
  old verdict by an atomic rename (BR4.8).
- **Trust.** A file counts only if it is a regular file the guard's user owns,
  its mode is exactly 0600, and the session and provider inside it match.
  Anything else, a missing or damaged file included, reads as no verdict, so
  the check runs again.
- **Failures.** If the folder cannot be made owner-only or a file cannot be
  written, :class:`StoreError` is raised and the call is blocked (SD-7).

Session IDs reach this module only after the hook input check, which requires
the UUID format (SD-14); :meth:`VerdictStore.path` checks it again.
"""

import json
import os
import secrets
import stat
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from sre_guard.model import (
    SESSION_ID,
    ModelError,
    Provider,
    SessionIdentityVerdict,
    VerdictStatus,
)

MAX_VERDICT_BYTES = 4096
FOLDER_MODE = 0o700
FILE_MODE = 0o600
KEYS = frozenset(
    {
        "sessionId",
        "provider",
        "status",
        "checkedAt",
        "watchedFilesChangedAt",
        "reasonCode",
        "launchFingerprint",
    }
)


class StoreError(Exception):
    """The verdict store cannot be made safe or written."""


def _time(moment: datetime | None) -> str | None:
    return None if moment is None else moment.isoformat()


def _parse_time(value: object) -> datetime | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("a time must be text")
    return datetime.fromisoformat(value)


def encode(verdict: SessionIdentityVerdict) -> bytes:
    """Return the verdict as the JSON a verdict file holds."""
    data = {
        "sessionId": verdict.session_id,
        "provider": str(verdict.provider),
        "status": str(verdict.status),
        "checkedAt": _time(verdict.checked_at),
        "watchedFilesChangedAt": _time(verdict.watched_files_changed_at),
        "reasonCode": verdict.reason_code,
        "launchFingerprint": verdict.launch_fingerprint,
    }
    return json.dumps(data, sort_keys=True, separators=(",", ":")).encode("ascii")


def decode(raw: bytes) -> SessionIdentityVerdict:
    """Return the verdict a file holds; raise ValueError if it is out of shape."""
    data = json.loads(raw.decode("ascii"))
    if not isinstance(data, dict) or set(data) != KEYS:
        raise ValueError("a verdict file holds exactly its seven keys")
    try:
        return SessionIdentityVerdict(
            session_id=data["sessionId"],
            provider=Provider(data["provider"]),
            status=VerdictStatus(data["status"]),
            checked_at=_parse_time(data["checkedAt"]),
            watched_files_changed_at=_parse_time(data["watchedFilesChangedAt"]),
            reason_code=data["reasonCode"],
            launch_fingerprint=data["launchFingerprint"],
        )
    except ModelError as error:
        raise ValueError(str(error)) from None


@dataclass(slots=True)
class VerdictStore:
    """The verdict files of one user, in one folder."""

    directory: Path
    uid: int = field(default_factory=os.getuid)

    def path(self, session_id: str, provider: Provider) -> Path:
        """Return the file for ``session_id`` and ``provider``."""
        if SESSION_ID.fullmatch(session_id) is None:
            raise StoreError("the session ID is not in the UUID format")
        return self.directory / f"{session_id.lower()}-{provider.value}.json"

    def _folder_is_safe(self) -> bool:
        try:
            facts = os.lstat(self.directory)
        except OSError:
            return False
        return stat.S_ISDIR(facts.st_mode) and facts.st_uid == self.uid

    def prepare(self) -> None:
        """Create the folder if needed and make it owner-only; raise :class:`StoreError`."""
        try:
            if not os.path.lexists(self.directory):
                self.directory.parent.mkdir(parents=True, exist_ok=True)
                os.mkdir(self.directory, FOLDER_MODE)
            if not self._folder_is_safe():
                raise StoreError("the verdict folder is not a folder the guard's user owns")
            if stat.S_IMODE(os.lstat(self.directory).st_mode) != FOLDER_MODE:
                os.chmod(self.directory, FOLDER_MODE)
        except OSError:
            raise StoreError("the verdict folder cannot be made owner-only") from None

    def read(self, session_id: str, provider: Provider) -> SessionIdentityVerdict | None:
        """Return the trusted verdict for the session and provider, or None.

        Raises :class:`StoreError` only for a session ID out of the UUID format.
        """
        path = self.path(session_id, provider)
        if not self._folder_is_safe():
            return None
        try:
            descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
        except OSError:
            return None
        try:
            facts = os.fstat(descriptor)
            if (
                not stat.S_ISREG(facts.st_mode)
                or facts.st_uid != self.uid
                or stat.S_IMODE(facts.st_mode) != FILE_MODE
            ):
                return None
            raw = os.read(descriptor, MAX_VERDICT_BYTES + 1)
        except OSError:
            return None
        finally:
            os.close(descriptor)
        if len(raw) > MAX_VERDICT_BYTES:
            return None
        try:
            verdict = decode(raw)
        except (ValueError, UnicodeDecodeError):
            return None
        if verdict.session_id.lower() != session_id.lower() or verdict.provider is not provider:
            return None
        return verdict

    def write(self, verdict: SessionIdentityVerdict, *, replace: bool) -> SessionIdentityVerdict:
        """Store ``verdict`` and return the verdict that stands.

        With ``replace`` false, a trusted settled verdict already in place stands
        (the first written wins); an untrusted file is replaced. With ``replace``
        true, the new verdict replaces whatever is there.
        """
        self.prepare()
        final = self.path(verdict.session_id, verdict.provider)
        temporary = self.directory / f".{final.name}.{secrets.token_hex(8)}.tmp"
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC
        try:
            descriptor = os.open(temporary, flags, FILE_MODE)
            try:
                os.fchmod(descriptor, FILE_MODE)
                data = encode(verdict)
                if os.write(descriptor, data) != len(data):
                    raise StoreError("the verdict was not written whole")
            finally:
                os.close(descriptor)
            if replace:
                os.replace(temporary, final)
                return verdict
            try:
                os.link(temporary, final)
            except FileExistsError:
                standing = self.read(verdict.session_id, verdict.provider)
                if standing is not None and standing.status is not VerdictStatus.UNCHECKED:
                    return standing
                os.replace(temporary, final)
            return verdict
        except OSError:
            raise StoreError("the verdict cannot be written") from None
        finally:
            with suppress(OSError):
                os.unlink(temporary)
