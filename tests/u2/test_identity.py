"""Tests for the identity checks and the per-session gate (SD-7, BR4.1 to BR4.8, REQ-012.1).

The fake ``az``, ``gh`` and ``aws`` are ``/bin/sh`` scripts in the test's
temporary folder, named by absolute path in the gate's settings, so nothing
reaches Azure, AWS or GitHub. The fake ``az`` prints a token built from
made-up claims.
"""

import os
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sre_guard import identity as identity_module
from sre_guard.environment import ListedVariables
from sre_guard.identity import (
    CLI_ERROR,
    CLI_MISSING,
    CONFIG_DIR,
    LOGIN,
    NETWORK,
    NOT_A_USER,
    OBJECT_ID,
    SIGNED_OUT,
    TENANT,
    TIMEOUT,
    VERDICT_STORE,
    CommandResult,
    GateOutcome,
    GateSettings,
    IdentityGate,
    check_aws,
    check_azure,
    check_github,
    latest_change,
    launch_fingerprint,
    profile_account,
    run_command,
    token_claims,
)
from sre_guard.identity_file import IdentityFile, read_identity_file
from sre_guard.model import Provider, SessionIdentityVerdict, VerdictStatus
from sre_guard.verdicts import VerdictStore

from tests.u2.support import (
    AGENT_LOGIN,
    LEAK_MARKER,
    OTHER_GUID,
    OWNER_LOGIN,
    SESSION,
    agent_folder,
    az_token_output,
    fake_cli,
    make_token,
    user_claims,
    write_identity_file,
)

NOW = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)
SIGNED_OUT_NONE = (VerdictStatus.NONE, SIGNED_OUT)
STARTUP_NAMES = (
    ".zshenv",
    ".zprofile",
    ".zshrc",
    ".zlogin",
    ".bash_profile",
    ".bashrc",
    ".profile",
)
LISTED = ListedVariables(
    [
        "AZURE_*",
        "ARM_*",
        "AWS_PROFILE",
        "AWS_ACCESS_KEY_ID",
        "GH_TOKEN",
        "GITHUB_TOKEN",
        "GH_CONFIG_DIR",
    ],
    allowed=["AZURE_CORE_OUTPUT"],
)
LAUNCH = frozenset({"AZURE_CONFIG_DIR", "GH_TOKEN"})


@pytest.fixture
def identity(home: Path) -> IdentityFile:
    agent_folder(home)
    return read_identity_file(write_identity_file(home))


@pytest.fixture
def env(home: Path) -> dict[str, str]:
    return {
        "HOME": str(home),
        "PATH": "/usr/bin:/bin",
        "AZURE_CONFIG_DIR": str(home / ".config" / "sre-lab-agent" / "azure"),
        "GH_TOKEN": "made-up-token-value",
    }


@pytest.fixture
def bin_dir(tmp_path: Path) -> Path:
    return tmp_path / "fake-bin"


def settings_for(home: Path, bin_dir: Path, **changes: object) -> GateSettings:
    values: dict[str, object] = {
        "identity_file": home / ".config" / "sre-lab-guard" / "identity.toml",
        "startup_files": tuple(home / name for name in STARTUP_NAMES),
        "commands": {
            Provider.AZURE: str(bin_dir / "az"),
            Provider.GITHUB: str(bin_dir / "gh"),
            Provider.AWS: str(bin_dir / "aws"),
        },
        "listed": LISTED,
        "launch_variables": LAUNCH,
        "github_config_dir": home / ".config" / "gh",
        "aws_config_files": (home / ".aws" / "config", home / ".aws" / "credentials"),
        "aws_profile": "lab-read-only",
        "aws_role_prefix": "AWSReservedSSO_SreLabReadOnly",
    }
    values.update(changes)
    return GateSettings(**values)  # type: ignore[arg-type]


GateFactory = Callable[..., IdentityGate]


@pytest.fixture
def make_gate(home: Path, bin_dir: Path, env: dict[str, str]) -> GateFactory:
    def factory(**changes: object) -> IdentityGate:
        environment = changes.pop("env", env)
        assert isinstance(environment, dict)
        store = VerdictStore(home / "Library" / "Caches" / "sre-lab-guard")
        return IdentityGate(
            settings_for(home, bin_dir, **changes), store, environment, clock=lambda: NOW
        )

    return factory


def az_ok(bin_dir: Path, record: Path | None = None, **claims: object) -> Path:
    return fake_cli(bin_dir / "az", stdout=az_token_output(user_claims(**claims)), record=record)


# The token -----------------------------------------------------------------------


def test_req_012_1_token_claims_are_decoded_in_memory() -> None:
    """The payload is base64url JSON; the signature is not needed (SD-7, REQ-012.1)."""
    claims = token_claims(make_token({"oid": "a", "tid": "b"}))
    assert claims == {"oid": "a", "tid": "b"}


@pytest.mark.parametrize(
    "token", ["", "a.b", "a..c", "a.!!!.c", "a.e30.c.d.e", make_token({}).replace(".e30.", ".W10.")]
)
def test_req_012_1_malformed_tokens_are_refused(token: str) -> None:
    with pytest.raises(ValueError, match=r"JWT|base64url|object"):
        token_claims(token)


# The Azure check ------------------------------------------------------------------


def test_req_012_1_azure_agent_user_is_confirmed(
    identity: IdentityFile, env: dict[str, str], bin_dir: Path, tmp_path: Path
) -> None:
    """The agent's user, in its own folder, is confirmed with one fixed command (REQ-012.1)."""
    record = tmp_path / "az-args.txt"
    az = az_ok(bin_dir, record)
    result = check_azure(identity, env, str(az), run_command)
    assert result.status is VerdictStatus.CONFIRMED
    lines = record.read_text("utf-8").splitlines()
    assert lines[:4] == ["account", "get-access-token", "--output", "json"]
    assert "AZURE_CORE_COLLECT_TELEMETRY=no" in lines
    assert "AZURE_CORE_ONLY_SHOW_ERRORS=yes" in lines


@pytest.mark.parametrize(
    ("claims", "reason"),
    [
        ({"scp": None, "roles": ["x"]}, NOT_A_USER),
        ({"scp": " "}, NOT_A_USER),
        ({"oid": OTHER_GUID}, OBJECT_ID),
        ({"oid": None}, OBJECT_ID),
        ({"tid": OTHER_GUID}, TENANT),
    ],
    ids=["service-principal", "empty-scopes", "wrong-object-id", "no-object-id", "wrong-tenant"],
)
def test_req_012_1_azure_other_identities(
    identity: IdentityFile,
    env: dict[str, str],
    bin_dir: Path,
    claims: dict[str, object],
    reason: str,
) -> None:
    """A service principal, another user or another tenant is other (BR4.2, REQ-012.1)."""
    az = az_ok(bin_dir, **claims)
    result = check_azure(identity, env, str(az), run_command)
    assert (result.status, result.reason) == (VerdictStatus.OTHER, reason)


@pytest.mark.parametrize("folder", [None, "", "relative/azure", "~/.azure", "/usr/local/sbin"])
def test_req_012_1_azure_wrong_folder_is_other(
    identity: IdentityFile, env: dict[str, str], bin_dir: Path, folder: str | None
) -> None:
    """An unset or other AZURE_CONFIG_DIR is other, and az is not run (BR4.2, REQ-012.1)."""
    az = fake_cli(bin_dir / "az", status=99)
    if folder is None:
        env.pop("AZURE_CONFIG_DIR")
    else:
        env["AZURE_CONFIG_DIR"] = folder
    result = check_azure(identity, env, str(az), run_command)
    assert (result.status, result.reason) == (VerdictStatus.OTHER, CONFIG_DIR)


def test_req_012_1_azure_folder_through_a_link_is_the_same(
    identity: IdentityFile, env: dict[str, str], bin_dir: Path, tmp_path: Path
) -> None:
    link = tmp_path / "agent-link"
    link.symlink_to(env["AZURE_CONFIG_DIR"], target_is_directory=True)
    env["AZURE_CONFIG_DIR"] = str(link) + "/"
    assert check_azure(identity, env, str(az_ok(bin_dir)), run_command).status is (
        VerdictStatus.CONFIRMED
    )


@pytest.mark.parametrize(
    ("stdout", "stderr", "status", "expected"),
    [
        ("", "ERROR: Please run 'az login' to setup account.", 1, (VerdictStatus.NONE, SIGNED_OUT)),
        ("", "AADSTS70043: The refresh token has expired", 1, (VerdictStatus.NONE, SIGNED_OUT)),
        ("", "AADSTS50173: the grant was revoked", 1, (VerdictStatus.NONE, SIGNED_OUT)),
        ("", "HTTPSConnectionPool: Max retries exceeded", 1, (None, NETWORK)),
        ("", "Service Unavailable (HTTP 503)", 1, (None, NETWORK)),
        ("", "Too Many Requests: throttled", 1, (None, NETWORK)),
        ("", "something unexpected happened", 2, (VerdictStatus.NONE, CLI_ERROR)),
        ("not json", "", 0, (VerdictStatus.OTHER, "answer-shape")),
        ('{"tokenType": "Bearer"}', "", 0, (VerdictStatus.OTHER, "answer-shape")),
        ('{"accessToken": "a.b"}', "", 0, (VerdictStatus.OTHER, "answer-shape")),
    ],
    ids=[
        "signed-out",
        "expired",
        "refused",
        "network",
        "service-error",
        "throttled",
        "unknown-error",
        "not-json",
        "no-token",
        "bad-token",
    ],
)
def test_req_012_1_azure_failures_are_classified(
    identity: IdentityFile,
    env: dict[str, str],
    bin_dir: Path,
    stdout: str,
    stderr: str,
    status: int,
    expected: tuple[VerdictStatus | None, str],
) -> None:
    """Missing, expired or refused sign-ins are none; network trouble is transient (BR4.1)."""
    az = fake_cli(bin_dir / "az", stdout=stdout, stderr=stderr + " " + LEAK_MARKER, status=status)
    result = check_azure(identity, env, str(az), run_command)
    assert (result.status, result.reason) == expected
    assert LEAK_MARKER not in repr(result)


def test_req_012_1_azure_timeout_is_transient(
    identity: IdentityFile, env: dict[str, str], bin_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A check that runs over its timeout is transient and leaves no process (BR4.1)."""
    monkeypatch.setattr(identity_module, "CHECK_TIMEOUT_SECONDS", 0.3)
    az = fake_cli(bin_dir / "az", stdout=az_token_output(user_claims()), sleep=5)
    started = datetime.now(UTC)
    result = check_azure(identity, env, str(az), run_command)
    assert (result.status, result.reason) == (None, TIMEOUT)
    assert (datetime.now(UTC) - started).total_seconds() < 3


def test_req_012_1_missing_cli_is_transient(identity: IdentityFile, env: dict[str, str]) -> None:
    result = check_azure(identity, env, "/usr/local/sbin/no-such-az", run_command)
    assert (result.status, result.reason) == (None, CLI_MISSING)


def test_req_012_1_command_result_hides_its_output() -> None:
    assert LEAK_MARKER not in repr(CommandResult(0, LEAK_MARKER, LEAK_MARKER))


# The GitHub check -------------------------------------------------------------------


def test_req_012_1_github_machine_user_is_confirmed(
    identity: IdentityFile, env: dict[str, str], bin_dir: Path, tmp_path: Path
) -> None:
    """The machine user's login, in any case, is confirmed (BR4.5)."""
    record = tmp_path / "gh-args.txt"
    gh = fake_cli(bin_dir / "gh", stdout=AGENT_LOGIN.upper() + "\n", record=record)
    assert check_github(identity, env, str(gh), run_command).status is VerdictStatus.CONFIRMED
    lines = record.read_text("utf-8").splitlines()
    assert lines[:4] == ["api", "user", "--jq", ".login"]
    assert "GH_NO_UPDATE_NOTIFIER=1" in lines


@pytest.mark.parametrize(
    ("stdout", "stderr", "status", "expected"),
    [
        (OWNER_LOGIN + "\n", "", 0, (VerdictStatus.OTHER, "login")),
        ("not a login!\n", "", 0, (VerdictStatus.OTHER, "login")),
        ("", "HTTP 401: Bad credentials (https://api.github.com/user)", 1, SIGNED_OUT_NONE),
        ("", "To get started with GitHub CLI, please run:  gh auth login", 4, SIGNED_OUT_NONE),
        ("", "HTTP 403: API rate limit exceeded", 1, (None, NETWORK)),
        ("", "error connecting to api.github.com", 1, (None, NETWORK)),
    ],
    ids=["another-login", "garbled", "bad-credentials", "no-token", "rate-limit", "network"],
)
def test_req_012_1_github_other_and_failures(
    identity: IdentityFile,
    env: dict[str, str],
    bin_dir: Path,
    stdout: str,
    stderr: str,
    status: int,
    expected: tuple[VerdictStatus | None, str],
) -> None:
    """Another login is other; no token is none; rate limits are transient (BR4.5)."""
    gh = fake_cli(bin_dir / "gh", stdout=stdout, stderr=stderr, status=status)
    result = check_github(identity, env, str(gh), run_command)
    assert (result.status, result.reason) == expected


# The dormant AWS check -----------------------------------------------------------------


def _aws_config(home: Path, body: str) -> Path:
    path = home / ".aws" / "config"
    path.write_text(body, "utf-8")
    return path


SSO_CONFIG = "[profile lab-read-only]\nsso_account_id = 123456789012\nregion = us-east-1\n"
ROLE_CONFIG = "[profile lab-read-only]\nrole_arn = arn:aws:iam::210987654321:role/x\n"
CALLER = (
    '{{"Account": "{account}", '
    '"Arn": "arn:aws:sts::{account}:assumed-role/{role}/example-session"}}'
)


@pytest.mark.parametrize(
    ("config", "account", "role", "expected"),
    [
        (SSO_CONFIG, "123456789012", "AWSReservedSSO_SreLabReadOnly_abc", VerdictStatus.CONFIRMED),
        (ROLE_CONFIG, "210987654321", "AWSReservedSSO_SreLabReadOnly_abc", VerdictStatus.CONFIRMED),
        (SSO_CONFIG, "123456789012", "AWSReservedSSO_Admin_abc", VerdictStatus.OTHER),
        (SSO_CONFIG, "999999999999", "AWSReservedSSO_SreLabReadOnly_abc", VerdictStatus.OTHER),
        ("[profile other]\nregion = x\n", "123456789012", "x", VerdictStatus.NONE),
    ],
    ids=["sso", "role-arn", "wrong-role", "wrong-account", "no-profile"],
)
def test_req_015_1_dormant_aws_check(
    home: Path,
    env: dict[str, str],
    bin_dir: Path,
    config: str,
    account: str,
    role: str,
    expected: VerdictStatus,
) -> None:
    """The AWS check stays in the code, tested, until Phase 5 turns it on (REQ-015.1, REQ-011.3)."""
    config_file = _aws_config(home, config)
    aws = fake_cli(bin_dir / "aws", stdout=CALLER.format(account=account, role=role))
    result = check_aws(
        env,
        str(aws),
        run_command,
        profile="lab-read-only",
        role_prefix="AWSReservedSSO_SreLabReadOnly",
        config_file=config_file,
    )
    assert result.status is expected


def test_req_015_1_dormant_aws_check_failures(
    home: Path, env: dict[str, str], bin_dir: Path
) -> None:
    """The AWS check classifies its answers as the others do (REQ-015.1, REQ-011.3)."""
    config_file = _aws_config(home, SSO_CONFIG)

    def check(aws: Path) -> VerdictStatus | None:
        return check_aws(
            env,
            str(aws),
            run_command,
            profile="lab-read-only",
            role_prefix="AWSReservedSSO",
            config_file=config_file,
        ).status

    expired = fake_cli(bin_dir / "aws", stderr="Error: the SSO session has expired", status=255)
    assert check(expired) is VerdictStatus.NONE
    assert check(fake_cli(bin_dir / "aws", stdout="{")) is VerdictStatus.OTHER
    assert profile_account(home / "missing", "lab-read-only") is None
    assert profile_account(_aws_config(home, "[default]\nsso_account_id = 1\n"), "default") is None


# Watched files ----------------------------------------------------------------------


def test_req_012_1_latest_change_follows_writes_and_modes(tmp_path: Path) -> None:
    """A change of content or of mode moves the latest change time (BR4.8, REQ-012.1)."""
    first = tmp_path / "a"
    first.write_text("x", "utf-8")
    assert latest_change([tmp_path / "missing"]) is None
    before = latest_change([first, tmp_path / "missing"])
    assert before is not None
    later = before.timestamp() + 100
    os.utime(first, (later, later))
    moved = latest_change([first])
    assert moved is not None
    assert moved > before


# The launch fingerprint -------------------------------------------------------------------


def test_req_012_1_launch_fingerprint_is_a_digest_of_the_sign_in_variables(
    env: dict[str, str],
) -> None:
    """Only the digest leaves; the order of the environment does not matter (BR4.8)."""
    fingerprint = launch_fingerprint(env, LISTED, LAUNCH)
    assert len(fingerprint) == 64
    assert fingerprint == fingerprint.lower()
    assert int(fingerprint, 16) >= 0
    assert env["GH_TOKEN"] not in fingerprint
    assert launch_fingerprint(dict(reversed(env.items())), LISTED, LAUNCH) == fingerprint


@pytest.mark.parametrize(
    ("change", "drop"),
    [
        ({"GH_TOKEN": "another-made-up-token"}, ()),
        ({"AZURE_CONFIG_DIR": "/made-up/other/azure"}, ()),
        ({}, ("GH_TOKEN", "AZURE_CONFIG_DIR")),
        ({}, ("GH_TOKEN",)),
        ({"AWS_PROFILE": "lab-read-only"}, ()),
        ({"GH_CONFIG_DIR": "/made-up/gh"}, ()),
        ({"AZURE_SUBSCRIPTION_ID": "made-up"}, ()),
    ],
    ids=[
        "another-token",
        "another-azure-folder",
        "without-the-launch-script",
        "without-the-token",
        "a-listed-variable-added",
        "another-gh-folder",
        "a-prefixed-variable-added",
    ],
)
def test_req_012_1_launch_fingerprint_follows_the_sign_in_variables(
    env: dict[str, str], change: dict[str, str], drop: tuple[str, ...]
) -> None:
    """Another token, folder or sign-in selector gives another fingerprint (BR4.8)."""
    started = {name: value for name, value in env.items() if name not in drop}
    started.update(change)
    assert launch_fingerprint(started, LISTED, LAUNCH) != launch_fingerprint(env, LISTED, LAUNCH)


def test_req_012_1_launch_fingerprint_ignores_other_variables(env: dict[str, str]) -> None:
    """PATH, the terminal and the reviewed cloud variables do not count (BR4.8)."""
    moved = {
        **env,
        "PATH": "/opt/made-up/bin:/usr/bin:/bin",
        "TERM": "xterm-256color",
        "AZURE_CORE_OUTPUT": "table",
    }
    assert launch_fingerprint(moved, LISTED, LAUNCH) == launch_fingerprint(env, LISTED, LAUNCH)


def test_req_012_1_launch_fingerprint_keeps_names_and_values_apart() -> None:
    """A name and value that run together the same way still give two fingerprints."""
    first = launch_fingerprint({"AZURE_A": "BC"}, LISTED, LAUNCH)
    second = launch_fingerprint({"AZURE_AB": "C"}, LISTED, LAUNCH)
    assert first != second


# The gate --------------------------------------------------------------------------------


def test_req_012_1_first_azure_use_checks_then_reuses(
    make_gate: GateFactory, identity: IdentityFile, bin_dir: Path, home: Path
) -> None:
    """The first use runs the check; later uses read the stored verdict (BR4.1, REQ-012.1)."""
    az_ok(bin_dir)
    first = make_gate().require(SESSION, Provider.AZURE)
    assert (first.outcome, first.status) == (GateOutcome.ALLOWED, VerdictStatus.CONFIRMED)
    fake_cli(bin_dir / "az", stderr="must not run", status=9)
    again = make_gate().require(SESSION, Provider.AZURE)
    assert again.outcome is GateOutcome.ALLOWED
    stored = (home / "Library" / "Caches" / "sre-lab-guard").iterdir()
    assert [path.name for path in stored] == [f"{SESSION}-azure.json"]


def test_req_012_1_other_verdict_holds_for_the_session(
    make_gate: GateFactory, identity: IdentityFile, bin_dir: Path
) -> None:
    """Another identity blocks for the rest of the session (BR4.3, REQ-012.1)."""
    az_ok(bin_dir, oid=OTHER_GUID)
    refused = make_gate().require(SESSION, Provider.AZURE)
    assert (refused.outcome, refused.reason_code) == (GateOutcome.REFUSED, OBJECT_ID)
    az_ok(bin_dir)
    assert make_gate().require(SESSION, Provider.AZURE).outcome is GateOutcome.REFUSED


def test_req_012_1_missing_identity_file_is_none_without_a_command(
    make_gate: GateFactory, home: Path, bin_dir: Path, tmp_path: Path
) -> None:
    """With no trusted identity file, the verdict is none and no CLI runs (SD-7, REQ-012.1)."""
    record = tmp_path / "ran.txt"
    az_ok(bin_dir, record)
    result = make_gate().require(SESSION, Provider.AZURE)
    assert (result.outcome, result.status, result.reason_code) == (
        GateOutcome.REFUSED,
        VerdictStatus.NONE,
        "identity-file",
    )
    fake_cli(bin_dir / "gh", stdout=AGENT_LOGIN, record=record)
    assert make_gate().require(SESSION, Provider.GITHUB).reason_code == "identity-file"
    assert not record.exists()


def test_req_012_1_transient_failure_writes_no_verdict(
    make_gate: GateFactory, identity: IdentityFile, bin_dir: Path, home: Path
) -> None:
    """A transient failure blocks that call only; the next call checks again (BR4.1)."""
    fake_cli(bin_dir / "az", stderr="connection reset", status=1)
    failed = make_gate().require(SESSION, Provider.AZURE)
    assert (failed.outcome, failed.reason_code) == (GateOutcome.FAILED, NETWORK)
    assert not (home / "Library" / "Caches" / "sre-lab-guard").exists()
    az_ok(bin_dir)
    assert make_gate().require(SESSION, Provider.AZURE).outcome is GateOutcome.ALLOWED


def test_req_012_3_environment_selector_refuses_without_a_command(
    make_gate: GateFactory,
    identity: IdentityFile,
    bin_dir: Path,
    env: dict[str, str],
    tmp_path: Path,
) -> None:
    """A listed variable in the guard's environment makes the verdict other (REQ-012.3)."""
    record = tmp_path / "ran.txt"
    az_ok(bin_dir, record)
    result = make_gate(env={**env, "AWS_PROFILE": "admin"}).require(SESSION, Provider.AZURE)
    assert (result.status, result.reason_code) == (VerdictStatus.OTHER, "env-selector")
    assert not record.exists()


def test_req_012_3_startup_file_selector_refuses(
    make_gate: GateFactory, identity: IdentityFile, bin_dir: Path, home: Path
) -> None:
    """A startup file that names a listed variable makes the verdict other (REQ-012.3)."""
    (home / ".zshrc").write_text("export GH_TOKEN=$(security find-generic-password -w)\n", "utf-8")
    fake_cli(bin_dir / "gh", stdout=AGENT_LOGIN)
    result = make_gate().require(SESSION, Provider.GITHUB)
    assert (result.status, result.reason_code) == (VerdictStatus.OTHER, "startup-file-selector")


def test_req_012_1_recheck_after_a_watched_file_changes(
    make_gate: GateFactory, identity: IdentityFile, bin_dir: Path, home: Path
) -> None:
    """A change to the agent's folder after the verdict sends the check round again (BR4.8)."""
    az_ok(bin_dir)
    assert make_gate().require(SESSION, Provider.AZURE).outcome is GateOutcome.ALLOWED
    profile = home / ".config" / "sre-lab-agent" / "azure" / "azureProfile.json"
    later = profile.stat().st_mtime + 100
    os.utime(profile, (later, later))
    az_ok(bin_dir, oid=OTHER_GUID)
    rechecked = make_gate().require(SESSION, Provider.AZURE)
    assert (rechecked.outcome, rechecked.reason_code) == (GateOutcome.REFUSED, OBJECT_ID)
    assert make_gate().require(SESSION, Provider.AZURE).outcome is GateOutcome.REFUSED


def test_req_012_1_github_recheck_after_its_config_changes(
    make_gate: GateFactory, identity: IdentityFile, bin_dir: Path, home: Path
) -> None:
    """A new file under ~/.config/gh/ sends the GitHub check round again (BR4.8)."""
    fake_cli(bin_dir / "gh", stdout=AGENT_LOGIN)
    assert make_gate().require(SESSION, Provider.GITHUB).outcome is GateOutcome.ALLOWED
    hosts = home / ".config" / "gh" / "hosts.yml"
    later = hosts.stat().st_mtime + 100
    os.utime(hosts, (later, later))
    fake_cli(bin_dir / "gh", stdout=OWNER_LOGIN)
    assert make_gate().require(SESSION, Provider.GITHUB).outcome is GateOutcome.REFUSED


def _without_launch_script(env: dict[str, str]) -> dict[str, str]:
    return {name: value for name, value in env.items() if name not in LAUNCH}


def test_req_012_1_resume_without_the_launch_script_checks_again(
    make_gate: GateFactory, identity: IdentityFile, bin_dir: Path, env: dict[str, str]
) -> None:
    """A session resumed without the launch script is checked again (BR4.8, REQ-012.1).

    The case of 2026-12-27: the same session ID, no watched file changed, but
    Claude Code started without GH_TOKEN and AZURE_CONFIG_DIR, so gh used the
    owner's own login. The verdict the launch script's start left must not stand.
    """
    fake_cli(bin_dir / "gh", stdout=AGENT_LOGIN)
    az_ok(bin_dir)
    assert make_gate().require(SESSION, Provider.GITHUB).outcome is GateOutcome.ALLOWED
    assert make_gate().require(SESSION, Provider.AZURE).outcome is GateOutcome.ALLOWED
    fake_cli(bin_dir / "gh", stdout=OWNER_LOGIN)
    plain = _without_launch_script(env)
    github = make_gate(env=plain).require(SESSION, Provider.GITHUB)
    assert (github.outcome, github.reason_code) == (GateOutcome.REFUSED, LOGIN)
    azure = make_gate(env=plain).require(SESSION, Provider.AZURE)
    assert (azure.outcome, azure.reason_code) == (GateOutcome.REFUSED, CONFIG_DIR)
    assert make_gate(env=plain).require(SESSION, Provider.GITHUB).outcome is GateOutcome.REFUSED


def test_req_012_1_start_with_another_token_checks_again(
    make_gate: GateFactory, identity: IdentityFile, bin_dir: Path, env: dict[str, str]
) -> None:
    """A start with another token in GH_TOKEN does not reuse the verdict (BR4.8, BR4.5)."""
    fake_cli(bin_dir / "gh", stdout=AGENT_LOGIN)
    assert make_gate().require(SESSION, Provider.GITHUB).outcome is GateOutcome.ALLOWED
    fake_cli(bin_dir / "gh", stdout=OWNER_LOGIN)
    other = make_gate(env={**env, "GH_TOKEN": "another-made-up-token"})
    result = other.require(SESSION, Provider.GITHUB)
    assert (result.outcome, result.reason_code) == (GateOutcome.REFUSED, LOGIN)


def test_req_012_1_other_variables_do_not_send_a_recheck(
    make_gate: GateFactory,
    identity: IdentityFile,
    bin_dir: Path,
    env: dict[str, str],
    tmp_path: Path,
) -> None:
    """A start that changes only variables that pick no sign-in reuses the verdict (BR4.1)."""
    fake_cli(bin_dir / "gh", stdout=AGENT_LOGIN)
    assert make_gate().require(SESSION, Provider.GITHUB).outcome is GateOutcome.ALLOWED
    record = tmp_path / "ran.txt"
    fake_cli(bin_dir / "gh", stdout=OWNER_LOGIN, record=record)
    moved = {**env, "TERM": "xterm-256color", "AZURE_CORE_OUTPUT": "table"}
    assert make_gate(env=moved).require(SESSION, Provider.GITHUB).outcome is GateOutcome.ALLOWED
    assert not record.exists()


def test_req_012_1_start_through_the_launch_script_again_recovers(
    make_gate: GateFactory, identity: IdentityFile, bin_dir: Path, env: dict[str, str]
) -> None:
    """After a refused start, starting through the launch script checks again (BR4.8).

    Within one start a refusal still holds for the rest of it (BR4.3).
    """
    fake_cli(bin_dir / "gh", stdout=OWNER_LOGIN)
    plain = _without_launch_script(env)
    assert make_gate(env=plain).require(SESSION, Provider.GITHUB).outcome is GateOutcome.REFUSED
    fake_cli(bin_dir / "gh", stdout=AGENT_LOGIN)
    assert make_gate(env=plain).require(SESSION, Provider.GITHUB).outcome is GateOutcome.REFUSED
    assert make_gate().require(SESSION, Provider.GITHUB).outcome is GateOutcome.ALLOWED


def test_req_012_1_verdict_from_before_the_fingerprint_is_checked_again(
    make_gate: GateFactory, identity: IdentityFile, bin_dir: Path
) -> None:
    """A confirmed verdict written without a fingerprint is not reused (BR4.8, REQ-012.1).

    So the verdicts left by the guard before this change are all checked once more.
    """
    gate = make_gate()
    watched = latest_change(gate.watched(Provider.GITHUB))
    assert watched is not None
    gate.store.prepare()
    path = gate.store.path(SESSION, Provider.GITHUB)
    path.write_text(
        '{"checkedAt":"2026-01-01T00:00:00+00:00","provider":"github","reasonCode":null,'
        f'"sessionId":"{SESSION}","status":"confirmed",'
        f'"watchedFilesChangedAt":"{watched.isoformat()}"}}',
        "ascii",
    )
    path.chmod(0o600)
    fake_cli(bin_dir / "gh", stdout=OWNER_LOGIN)
    result = gate.require(SESSION, Provider.GITHUB)
    assert (result.outcome, result.reason_code) == (GateOutcome.REFUSED, LOGIN)


@pytest.mark.parametrize(
    ("first_token", "expected"),
    [("made-up-token-value", GateOutcome.ALLOWED), ("another-made-up-token", GateOutcome.REFUSED)],
    ids=["same-start-first-written-stands", "another-start-does-not-speak-for-this-one"],
)
def test_req_012_1_racing_checks_and_the_launch_fingerprint(
    make_gate: GateFactory,
    identity: IdentityFile,
    bin_dir: Path,
    env: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
    first_token: str,
    expected: GateOutcome,
) -> None:
    """A verdict written first stands only for the start it was taken in (BR4.7, BR4.8).

    The first check's verdict is in place by the time the second check writes:
    the second check read no verdict, then lost the race to put its own in place.
    """
    fake_cli(bin_dir / "gh", stdout=AGENT_LOGIN)
    first = make_gate(env={**env, "GH_TOKEN": first_token})
    assert first.require(SESSION, Provider.GITHUB).outcome is GateOutcome.ALLOWED
    real_read = VerdictStore.read
    reads: list[Provider] = []

    def first_read_misses(
        store: VerdictStore, session_id: str, provider: Provider
    ) -> SessionIdentityVerdict | None:
        reads.append(provider)
        return None if len(reads) == 1 else real_read(store, session_id, provider)

    monkeypatch.setattr(VerdictStore, "read", first_read_misses)
    fake_cli(bin_dir / "gh", stdout=OWNER_LOGIN)
    result = make_gate().require(SESSION, Provider.GITHUB)
    assert result.outcome is expected
    assert len(reads) == 2


def test_req_012_1_changed_identity_file_mode_sends_a_recheck(
    make_gate: GateFactory, identity: IdentityFile, bin_dir: Path, home: Path
) -> None:
    """Opening up the identity file after a confirmed verdict is noticed (BR4.8, REQ-012.1)."""
    fake_cli(bin_dir / "gh", stdout=AGENT_LOGIN)
    assert make_gate().require(SESSION, Provider.GITHUB).outcome is GateOutcome.ALLOWED
    path = home / ".config" / "sre-lab-guard" / "identity.toml"
    later = path.stat().st_mtime + 100
    os.utime(path, (later, later))
    path.chmod(0o644)
    result = make_gate().require(SESSION, Provider.GITHUB)
    assert (result.outcome, result.reason_code) == (GateOutcome.REFUSED, "identity-file")


def test_req_012_1_store_failure_blocks(
    make_gate: GateFactory, identity: IdentityFile, bin_dir: Path, home: Path
) -> None:
    """If the verdict cannot be stored, the call is blocked (SD-7, REQ-012.1)."""
    az_ok(bin_dir)
    caches = home / "Library" / "Caches"
    caches.mkdir(parents=True)
    caches.chmod(0o500)
    try:
        result = make_gate().require(SESSION, Provider.AZURE)
    finally:
        caches.chmod(0o700)
    assert (result.outcome, result.reason_code) == (GateOutcome.FAILED, VERDICT_STORE)


def test_req_012_1_planted_verdict_is_not_trusted(
    make_gate: GateFactory, identity: IdentityFile, bin_dir: Path, home: Path
) -> None:
    """A confirmed verdict planted with the wrong mode is ignored and replaced (BR4.7)."""
    az_ok(bin_dir, oid=OTHER_GUID)
    gate = make_gate()
    store = gate.store
    store.prepare()
    planted = store.path(SESSION, Provider.AZURE)
    planted.write_text(
        '{"checkedAt":"2026-01-01T00:00:00+00:00",'
        f'"launchFingerprint":"{gate.launch_fingerprint()}","provider":"azure","reasonCode":null,'
        f'"sessionId":"{SESSION}","status":"confirmed","watchedFilesChangedAt":null}}',
        "ascii",
    )
    planted.chmod(0o644)
    assert gate.require(SESSION, Provider.AZURE).outcome is GateOutcome.REFUSED
    assert store.read(SESSION, Provider.AZURE) is not None


def test_req_012_1_token_and_error_text_never_reach_the_verdict(
    make_gate: GateFactory,
    identity: IdentityFile,
    bin_dir: Path,
    home: Path,
    env: dict[str, str],
) -> None:
    """Neither a token, the launch variables' values nor the CLI's error text is stored."""
    az_ok(bin_dir)
    make_gate().require(SESSION, Provider.AZURE)
    fake_cli(bin_dir / "gh", stderr=f"HTTP 401: Bad credentials {LEAK_MARKER}", status=1)
    make_gate().require(SESSION, Provider.GITHUB)
    folder = home / "Library" / "Caches" / "sre-lab-guard"
    for path in folder.iterdir():
        text = path.read_text("ascii")
        assert LEAK_MARKER not in text
        assert "made-up-signature" not in text
        assert AGENT_LOGIN not in text
        assert env["GH_TOKEN"] not in text
        assert env["AZURE_CONFIG_DIR"] not in text
        assert str(home) not in text


def test_req_015_1_dormant_aws_gate(make_gate: GateFactory, home: Path, bin_dir: Path) -> None:
    """The AWS gate reads ~/.aws/config, not the identity file (REQ-015.1, REQ-011.3)."""
    _aws_config(home, SSO_CONFIG)
    caller = CALLER.format(account="123456789012", role="AWSReservedSSO_SreLabReadOnly_abc")
    fake_cli(bin_dir / "aws", stdout=caller)
    assert make_gate().require(SESSION, Provider.AWS).outcome is GateOutcome.ALLOWED
    unset = make_gate(aws_profile=None).require(
        "00000000-0000-4000-8000-000000000009", Provider.AWS
    )
    assert unset.reason_code == "aws-config"


def test_req_012_1_gate_without_a_command_path_fails(
    make_gate: GateFactory, identity: IdentityFile
) -> None:
    result = make_gate(commands={}).require(SESSION, Provider.GITHUB)
    assert (result.outcome, result.reason_code) == (GateOutcome.FAILED, CLI_MISSING)


def test_req_012_1_gate_refuses_a_session_id_that_is_not_a_uuid(make_gate: GateFactory) -> None:
    result = make_gate().require("not-a-session", Provider.AZURE)
    assert (result.outcome, result.reason_code) == (GateOutcome.FAILED, VERDICT_STORE)
