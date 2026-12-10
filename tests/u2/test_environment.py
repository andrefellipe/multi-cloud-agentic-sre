"""Tests for the environment the identity checks see (SD-7, BR8.2, REQ-012.3).

The startup files are written under the temporary home; the real ones are
never read.
"""

from pathlib import Path

import pytest
from sre_guard.environment import (
    ENV_SELECTOR,
    MAX_STARTUP_BYTES,
    STARTUP_FILE_SELECTOR,
    ListedVariables,
    check_environment,
    scan_startup_files,
)

LISTED = ListedVariables(
    ["AZURE_*", "ARM_*", "AWS_PROFILE", "AWS_ACCESS_KEY_ID", "GH_TOKEN", "GITHUB_TOKEN"],
    allowed=["AZURE_CORE_OUTPUT"],
)
LAUNCH = ("AZURE_CONFIG_DIR", "GH_TOKEN")


@pytest.mark.parametrize(
    ("name", "listed"),
    [
        ("AZURE_CONFIG_DIR", True),
        ("AZURE_CLIENT_SECRET", True),
        ("ARM_USE_OIDC", True),
        ("AWS_PROFILE", True),
        ("GH_TOKEN", True),
        ("AZURE_CORE_OUTPUT", False),
        ("AWS_REGION", False),
        ("MY_AZURE_THING", False),
        ("azure_config_dir", False),
        ("PATH", False),
    ],
)
def test_req_012_2_listed_variables(name: str, listed: bool) -> None:
    """Exact names, prefixes and the reviewed allowed list decide what is listed (REQ-012.2)."""
    assert (name in LISTED) is listed


def test_req_012_2_listed_variables_named_in_text() -> None:
    assert LISTED.named_in("export AZURE_CONFIG_DIR=/x")
    assert LISTED.named_in("echo ${GH_TOKEN}")
    assert not LISTED.named_in("echo MY_GH_TOKEN_X AZURE_CORE_OUTPUT")
    assert 7 not in LISTED


def test_req_012_3_launch_environment_passes() -> None:
    """The two variables the launch command sets, and unlisted ones, pass (SD-7, REQ-012.3)."""
    env = {
        "AZURE_CONFIG_DIR": "/x",
        "GH_TOKEN": "made-up",
        "PATH": "/bin",
        "AZURE_CORE_OUTPUT": "json",
    }
    assert check_environment(env, LISTED, LAUNCH) is None


@pytest.mark.parametrize(
    "name", ["AZURE_CLIENT_ID", "ARM_CLIENT_SECRET", "AWS_PROFILE", "GITHUB_TOKEN"]
)
def test_req_012_3_other_listed_variable_in_the_environment(name: str) -> None:
    """Any other listed variable in the guard's environment gives env-selector (REQ-012.3)."""
    env = {"AZURE_CONFIG_DIR": "/x", name: "made-up"}
    assert check_environment(env, LISTED, LAUNCH) == ENV_SELECTOR


def _startup(home: Path, name: str, text: str) -> Path:
    path = home / name
    path.write_text(text, "utf-8")
    return path


@pytest.mark.parametrize(
    "line",
    [
        "export AZURE_CONFIG_DIR=$HOME/.azure",
        "  AWS_PROFILE=admin",
        "unset GH_TOKEN",
        'alias az="AZURE_CONFIG_DIR=~/.azure az"',
        "echo hi # GITHUB_TOKEN in a trailing comment still counts",
    ],
)
def test_req_012_3_startup_file_that_names_a_variable(home: Path, line: str) -> None:
    """A line naming a listed variable outside a whole-line comment is found (REQ-012.3)."""
    files = [_startup(home, ".zshrc", f"# setup\n{line}\n"), home / ".profile"]
    assert scan_startup_files(files, LISTED) == STARTUP_FILE_SELECTOR


def test_req_012_3_startup_file_names_it_only_in_comments(home: Path) -> None:
    """Whole-line comments, indented or not, do not count (SD-7, REQ-012.3)."""
    text = (
        "# export AZURE_CONFIG_DIR=x\n   # GH_TOKEN=y\nexport EDITOR=vim\nAZURE_CORE_OUTPUT=json\n"
    )
    files = [_startup(home, ".zshrc", text), _startup(home, ".bashrc", "")]
    assert scan_startup_files(files, LISTED) is None


def test_req_012_3_missing_startup_files_pass(home: Path) -> None:
    files = [home / ".zshenv", home / ".zlogin", home / "no-folder" / ".profile"]
    assert scan_startup_files(files, LISTED) is None


def test_req_012_3_unreadable_startup_file_counts(home: Path) -> None:
    """A startup file the guard cannot read fails closed (REQ-012.3)."""
    path = _startup(home, ".zprofile", "export EDITOR=vim\n")
    path.chmod(0o000)
    try:
        assert scan_startup_files([path], LISTED) == STARTUP_FILE_SELECTOR
    finally:
        path.chmod(0o600)


def test_req_012_3_oversized_or_odd_startup_file_counts(home: Path) -> None:
    big = _startup(home, ".bash_profile", "#" * (MAX_STARTUP_BYTES + 1))
    assert scan_startup_files([big], LISTED) == STARTUP_FILE_SELECTOR
    folder = home / ".zlogin"
    folder.mkdir()
    assert scan_startup_files([folder], LISTED) == STARTUP_FILE_SELECTOR


def test_req_012_3_startup_file_that_is_not_utf8(home: Path) -> None:
    path = home / ".zshenv"
    path.write_bytes(b"\xff\xfe export GH_TOKEN=x\n")
    assert scan_startup_files([path], LISTED) == STARTUP_FILE_SELECTOR
