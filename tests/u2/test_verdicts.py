"""Tests for the verdict store (SD-7, BR4.7, BR4.8, REQ-012.1).

The store lives under the temporary home. Planted files stand for what another
process or user could leave there: each is read as no verdict, so the check
runs again.
"""

import hashlib
import json
import os
import stat
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sre_guard import verdicts
from sre_guard.model import Provider, SessionIdentityVerdict, VerdictStatus
from sre_guard.verdicts import StoreError, VerdictStore, decode, encode

from tests.u2.support import SESSION

CHECKED = datetime(2026, 1, 2, 3, 4, 5, 678901, tzinfo=UTC)
WATCHED = datetime(2026, 1, 2, 3, 0, 0, 123456, tzinfo=UTC)
OTHER_SESSION = "00000000-0000-4000-8000-000000000001"
FINGERPRINT = hashlib.sha256(b"made-up launch environment").hexdigest()


def verdict(
    status: VerdictStatus = VerdictStatus.CONFIRMED,
    provider: Provider = Provider.AZURE,
    session: str = SESSION,
    reason: str | None = None,
) -> SessionIdentityVerdict:
    return SessionIdentityVerdict(
        session, provider, status, CHECKED, WATCHED, reason, launch_fingerprint=FINGERPRINT
    )


@pytest.fixture
def store(home: Path) -> VerdictStore:
    return VerdictStore(home / "Library" / "Caches" / "sre-lab-guard")


def test_req_012_1_verdict_round_trip(store: VerdictStore) -> None:
    """A written verdict reads back exactly, times to the microsecond (REQ-012.1)."""
    written = store.write(verdict(), replace=False)
    assert written == verdict()
    assert store.read(SESSION, Provider.AZURE) == verdict()
    assert store.read(SESSION, Provider.GITHUB) is None
    assert store.read(OTHER_SESSION, Provider.AZURE) is None


def test_req_012_1_store_is_owner_only(store: VerdictStore) -> None:
    """The folder is 0700 and each verdict file 0600 (BR4.7, REQ-012.1)."""
    store.write(verdict(), replace=False)
    assert stat.S_IMODE(store.directory.stat().st_mode) == 0o700
    path = store.path(SESSION, Provider.AZURE)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert [entry.name for entry in store.directory.iterdir()] == [path.name]


def test_req_012_1_verdict_file_holds_no_identity(store: VerdictStore) -> None:
    """The file holds its seven fields, a reason code among them, never an identity (BR4.7)."""
    store.write(verdict(VerdictStatus.OTHER, reason="object-id"), replace=False)
    data = json.loads(store.path(SESSION, Provider.AZURE).read_text("ascii"))
    assert set(data) == {
        "sessionId",
        "provider",
        "status",
        "checkedAt",
        "watchedFilesChangedAt",
        "reasonCode",
        "launchFingerprint",
    }
    assert data["status"] == "other"
    assert data["reasonCode"] == "object-id"
    assert data["launchFingerprint"] == FINGERPRINT


def test_req_012_1_wider_folder_is_narrowed(store: VerdictStore) -> None:
    store.directory.mkdir(parents=True)
    store.directory.chmod(0o755)
    store.write(verdict(), replace=False)
    assert stat.S_IMODE(store.directory.stat().st_mode) == 0o700


def test_req_012_1_folder_of_another_owner_is_not_trusted(store: VerdictStore) -> None:
    """A folder the guard's user does not own is neither read nor written (BR4.7)."""
    store.write(verdict(), replace=False)
    foreign = VerdictStore(store.directory, uid=os.getuid() + 1)
    assert foreign.read(SESSION, Provider.AZURE) is None
    with pytest.raises(StoreError, match="owns"):
        foreign.write(verdict(), replace=True)


def test_req_012_1_folder_that_is_a_link_is_not_trusted(
    store: VerdictStore, tmp_path: Path
) -> None:
    real = tmp_path / "elsewhere"
    real.mkdir(mode=0o700)
    store.directory.parent.mkdir(parents=True)
    store.directory.symlink_to(real, target_is_directory=True)
    assert store.read(SESSION, Provider.AZURE) is None
    with pytest.raises(StoreError):
        store.write(verdict(), replace=False)


def test_req_012_1_store_that_cannot_be_created_raises(store: VerdictStore) -> None:
    """If the folder cannot be made, the caller is told, so the call blocks (SD-7)."""
    store.directory.parent.mkdir(parents=True)
    store.directory.parent.chmod(0o500)
    try:
        with pytest.raises(StoreError, match="owner-only"):
            store.write(verdict(), replace=False)
    finally:
        store.directory.parent.chmod(0o700)


def test_req_012_1_store_that_cannot_be_written_raises(
    store: VerdictStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """If a verdict cannot be put in place, the caller is told and no file is left (SD-7)."""

    def refuse(*args: object) -> None:
        raise PermissionError("made-up refusal")

    monkeypatch.setattr(verdicts.os, "link", refuse)
    with pytest.raises(StoreError, match="cannot be written"):
        store.write(verdict(), replace=False)
    monkeypatch.undo()
    assert list(store.directory.iterdir()) == []


def test_req_012_1_short_write_and_failed_read(
    store: VerdictStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A verdict written in part is refused; a read that fails is no verdict (SD-7)."""
    real_write = verdicts.os.write
    monkeypatch.setattr(verdicts.os, "write", lambda descriptor, data: 0)
    with pytest.raises(StoreError, match="whole"):
        store.write(verdict(), replace=False)
    monkeypatch.setattr(verdicts.os, "write", real_write)
    store.write(verdict(), replace=False)

    def fail(*args: object) -> bytes:
        raise OSError("made-up failure")

    monkeypatch.setattr(verdicts.os, "read", fail)
    assert store.read(SESSION, Provider.AZURE) is None


def test_req_012_1_first_written_verdict_stands(store: VerdictStore) -> None:
    """When two first checks race, the first written verdict stands (BR4.7)."""
    first = verdict(VerdictStatus.CONFIRMED)
    second = verdict(VerdictStatus.OTHER, reason="login")
    assert store.write(first, replace=False) == first
    assert store.write(second, replace=False) == first
    assert store.read(SESSION, Provider.AZURE) == first
    assert len(list(store.directory.iterdir())) == 1


def test_req_012_1_recheck_replaces_the_verdict(store: VerdictStore) -> None:
    """A recheck replaces the old verdict by an atomic rename (BR4.8)."""
    store.write(verdict(VerdictStatus.CONFIRMED), replace=False)
    newer = verdict(VerdictStatus.NONE, reason="signed-out")
    assert store.write(newer, replace=True) == newer
    assert store.read(SESSION, Provider.AZURE) == newer
    assert len(list(store.directory.iterdir())) == 1


def _plant(store: VerdictStore, content: bytes, mode: int = 0o600) -> Path:
    store.prepare()
    path = store.path(SESSION, Provider.AZURE)
    path.write_bytes(content)
    path.chmod(mode)
    return path


@pytest.mark.parametrize(
    "content",
    [
        encode(verdict(session=OTHER_SESSION)),
        encode(verdict(provider=Provider.GITHUB)),
        b"{not json",
        b"[]",
        json.dumps({"status": "confirmed"}).encode(),
        encode(verdict())[:-1] + b',"extra":1}',
        b" " * 5000,
        json.dumps(
            {
                "sessionId": SESSION,
                "provider": "azure",
                "status": "confirmed",
                "checkedAt": None,
                "watchedFilesChangedAt": None,
                "reasonCode": None,
                "launchFingerprint": FINGERPRINT,
            }
        ).encode(),
        json.dumps({**json.loads(encode(verdict())), "checkedAt": 7}).encode(),
        json.dumps(
            {
                key: value
                for key, value in json.loads(encode(verdict())).items()
                if key != "launchFingerprint"
            }
        ).encode(),
        json.dumps({**json.loads(encode(verdict())), "launchFingerprint": "made-up"}).encode(),
        json.dumps({**json.loads(encode(verdict())), "launchFingerprint": 7}).encode(),
        json.dumps(
            {**json.loads(encode(verdict())), "launchFingerprint": FINGERPRINT.upper()}
        ).encode(),
    ],
    ids=[
        "other-session",
        "other-provider",
        "not-json",
        "not-an-object",
        "missing-keys",
        "extra-key",
        "too-large",
        "settled-without-time",
        "time-not-text",
        "written-before-the-fingerprint",
        "fingerprint-not-a-digest",
        "fingerprint-not-text",
        "fingerprint-in-capitals",
    ],
)
def test_req_012_1_planted_verdict_in_the_wrong_shape_is_ignored(
    store: VerdictStore, content: bytes
) -> None:
    """A verdict file for another session, or out of shape, reads as no verdict (BR4.7)."""
    _plant(store, content)
    assert store.read(SESSION, Provider.AZURE) is None


@pytest.mark.parametrize("mode", [0o644, 0o640, 0o400, 0o666])
def test_req_012_1_planted_verdict_with_the_wrong_mode_is_ignored(
    store: VerdictStore, mode: int
) -> None:
    _plant(store, encode(verdict()), mode)
    assert store.read(SESSION, Provider.AZURE) is None


def test_req_012_1_planted_verdict_of_another_owner_is_ignored(
    store: VerdictStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A file owned by another user is not trusted, even in the guard's own folder (BR4.7)."""
    _plant(store, encode(verdict()))
    real_fstat = os.fstat

    def foreign(descriptor: int) -> os.stat_result:
        facts = list(real_fstat(descriptor))
        facts[stat.ST_UID] = os.getuid() + 1
        return os.stat_result(facts)

    monkeypatch.setattr(verdicts.os, "fstat", foreign)
    assert store.read(SESSION, Provider.AZURE) is None


def test_req_012_1_planted_link_is_ignored_and_replaced(
    store: VerdictStore, tmp_path: Path
) -> None:
    """A link in place of a verdict file is not followed, and a new verdict replaces it."""
    target = tmp_path / "target.json"
    target.write_bytes(encode(verdict()))
    target.chmod(0o600)
    store.prepare()
    store.path(SESSION, Provider.AZURE).symlink_to(target)
    assert store.read(SESSION, Provider.AZURE) is None
    fresh = verdict(VerdictStatus.OTHER, reason="login")
    assert store.write(fresh, replace=False) == fresh
    assert store.read(SESSION, Provider.AZURE) == fresh
    assert target.read_bytes() == encode(verdict())


def test_req_012_1_untrusted_file_gives_way_to_a_first_verdict(store: VerdictStore) -> None:
    _plant(store, b"{not json")
    fresh = verdict()
    assert store.write(fresh, replace=False) == fresh
    assert store.read(SESSION, Provider.AZURE) == fresh


def test_req_012_1_session_id_must_be_a_uuid(store: VerdictStore) -> None:
    """A session ID becomes part of a file name only in the UUID format (SD-7)."""
    with pytest.raises(StoreError, match="UUID"):
        store.path("../../escape", Provider.AZURE)


def test_req_012_1_encode_and_decode_agree() -> None:
    unchecked = SessionIdentityVerdict(SESSION, Provider.GITHUB)
    assert decode(encode(unchecked)) == unchecked
    assert decode(encode(verdict(reason="env-selector"))) == verdict(reason="env-selector")
    with pytest.raises(ValueError, match="seven keys"):
        decode(b"{}")
