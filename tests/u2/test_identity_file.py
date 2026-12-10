"""Tests for the local identity file (SD-7, BR4.2, REQ-012.1).

Every file is written under the temporary home with made-up values; the real
``~/.config/sre-lab-guard/`` is never read.
"""

import os
from pathlib import Path

import pytest
from sre_guard import identity_file
from sre_guard.identity_file import IdentityFileError, read_identity_file

from tests.u2.support import (
    AGENT_LOGIN,
    AGENT_OBJECT_ID,
    TENANT_ID,
    write_identity_file,
)


def test_req_012_1_valid_identity_file_is_read(home: Path) -> None:
    """A file you own at 0600 with the four values in shape is trusted (REQ-012.1)."""
    path = write_identity_file(home, azureObjectId=AGENT_OBJECT_ID.upper())
    identity = read_identity_file(path)
    assert identity.azure_config_dir == str(home / ".config" / "sre-lab-agent" / "azure")
    assert identity.azure_object_id == AGENT_OBJECT_ID
    assert identity.azure_tenant_id == TENANT_ID
    assert identity.github_login == AGENT_LOGIN


def test_req_012_1_identity_values_stay_out_of_repr(home: Path) -> None:
    """The values never show in a representation that could reach a log (REQ-012.1)."""
    identity = read_identity_file(write_identity_file(home))
    assert AGENT_OBJECT_ID not in repr(identity)
    assert AGENT_LOGIN not in repr(identity)


@pytest.mark.parametrize("mode", [0o644, 0o640, 0o400, 0o700, 0o666])
def test_req_012_1_identity_file_with_another_mode_is_refused(home: Path, mode: int) -> None:
    """Only mode 0600 is trusted (SD-7, REQ-012.1)."""
    path = write_identity_file(home, mode=mode)
    with pytest.raises(IdentityFileError, match="mode"):
        read_identity_file(path)


def test_req_012_1_identity_file_of_another_owner_is_refused(home: Path) -> None:
    """A file owned by another user is not trusted (SD-7, REQ-012.1)."""
    path = write_identity_file(home)
    with pytest.raises(IdentityFileError, match="another user"):
        read_identity_file(path, uid=os.getuid() + 1)


def test_req_012_1_identity_file_through_a_link_is_refused(home: Path, tmp_path: Path) -> None:
    """A symbolic link in place of the file is not followed (REQ-012.1)."""
    real = write_identity_file(tmp_path / "elsewhere")
    link = home / ".config" / "sre-lab-guard" / "identity.toml"
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(real)
    with pytest.raises(IdentityFileError, match="cannot be opened"):
        read_identity_file(link)


def test_req_012_1_identity_file_that_cannot_be_read_is_refused(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A read that fails is refused without the file's text (REQ-012.1)."""
    path = write_identity_file(home)

    def fail(*args: object) -> bytes:
        raise OSError("made-up failure")

    monkeypatch.setattr(identity_file.os, "read", fail)
    with pytest.raises(IdentityFileError, match="cannot be read"):
        read_identity_file(path)


def test_req_012_1_missing_identity_file_is_refused(home: Path) -> None:
    with pytest.raises(IdentityFileError, match="cannot be opened"):
        read_identity_file(home / ".config" / "sre-lab-guard" / "identity.toml")


def test_req_012_1_identity_folder_in_place_of_the_file_is_refused(home: Path) -> None:
    path = home / ".config" / "sre-lab-guard" / "identity.toml"
    path.mkdir(parents=True)
    with pytest.raises(IdentityFileError):
        read_identity_file(path)


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("x" * 5000, "larger than"),
        ("azureConfigDir = \n", "not UTF-8 TOML"),
        (b"\xff\xfe".decode("latin-1"), "not UTF-8 TOML"),
        ('azureConfigDir = "/x"\n', "four keys"),
    ],
)
def test_req_012_1_identity_file_out_of_shape_is_refused(
    home: Path, text: str, message: str
) -> None:
    """A file too large, not TOML or missing keys is refused (REQ-012.1)."""
    with pytest.raises(IdentityFileError, match=message):
        read_identity_file(write_identity_file(home, text=text))


def test_req_012_1_identity_file_with_an_extra_key_is_refused(home: Path) -> None:
    path = write_identity_file(home)
    path.write_text(path.read_text("utf-8") + 'awsAccount = "x"\n', "utf-8")
    with pytest.raises(IdentityFileError, match="four keys"):
        read_identity_file(path)


def test_req_012_1_identity_file_with_a_number_is_refused(home: Path) -> None:
    text = (
        'azureConfigDir = "/x"\nazureObjectId = 1\n'
        f'azureTenantId = "{TENANT_ID}"\ngithubLogin = "{AGENT_LOGIN}"\n'
    )
    with pytest.raises(IdentityFileError, match="string"):
        read_identity_file(write_identity_file(home, text=text))


@pytest.mark.parametrize(
    ("key", "value", "message"),
    [
        ("azureConfigDir", "relative/folder", "absolute"),
        ("azureConfigDir", "~/.config/sre-lab-agent/azure", "absolute"),
        ("azureConfigDir", "/", "absolute"),
        ("azureObjectId", "not-a-guid", "GUID"),
        ("azureObjectId", AGENT_OBJECT_ID + "0", "GUID"),
        ("azureTenantId", "contoso.example", "GUID"),
        ("githubLogin", "-starts-with-a-hyphen", "login"),
        ("githubLogin", "two--hyphens", "login"),
        ("githubLogin", "x" * 40, "login"),
        ("githubLogin", "someone@example.invalid", "login"),
    ],
)
def test_req_012_1_identity_values_in_the_wrong_shape_are_refused(
    home: Path, key: str, value: str, message: str
) -> None:
    """Each value must have its shape: a folder, two GUIDs and a login (SD-7, REQ-012.1)."""
    path = write_identity_file(home, **{key: value})
    with pytest.raises(IdentityFileError, match=message) as raised:
        read_identity_file(path)
    assert value not in str(raised.value)
