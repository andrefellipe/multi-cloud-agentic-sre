"""The identity checks and the per-session identity gate (GC13, SD-7, BR4.1 to BR4.8).

**The checks.** Each runs one command by the absolute path the policy names,
with a fixed argument list, the guard's own environment and a 3-second timeout
(:data:`CHECK_TIMEOUT_SECONDS`). Before any command, the guard's environment and
the shell startup files are checked (``environment``); either finding makes
the verdict ``other``.

- **Azure (REQ-012.1, BR4.2).** ``AZURE_CONFIG_DIR``, resolved, must be the
  folder the identity file names, resolved; unset or different gives
  ``other``. Then ``az account get-access-token --output json`` runs with
  ``AZURE_CORE_COLLECT_TELEMETRY=no`` and ``AZURE_CORE_ONLY_SHOW_ERRORS=yes``
  added. The token's payload is decoded in memory (base64url, then JSON) and
  only three facts are kept: whether ``oid`` and ``tid`` equal the identity
  file's, and whether it carries delegated scopes (``scp``), which only a
  user's token does. The signature is not checked: the token came straight from
  the CLI over a pipe. ``confirmed`` needs all three.
- **GitHub (BR4.5).** ``gh api user --jq .login`` must print the identity
  file's login, compared without regard to case as GitHub does.
  ``GH_NO_UPDATE_NOTIFIER=1`` and ``GH_PROMPT_DISABLED=1`` are added so the
  check neither looks for updates nor waits for input.
- **AWS (dormant until Phase 5, BR3.9).** ``aws --profile <read-only profile>
  sts get-caller-identity --output json``: the caller must be an assumed role
  whose name starts with the policy's prefix, in the account the read-only
  profile names in ``~/.aws/config``.

The token, the output and the error text are dropped at once. Only the exit
status and a classification of the error output are kept: missing, expired or
refused credentials give ``none``; a timeout, a network error, throttling or a
service error is transient and writes no verdict. An error output the guard
does not recognise gives ``none`` (``cli-error``), which fails closed.

**The gate.** :class:`IdentityGate` answers, for one session and provider,
whether the call may go on. A trusted verdict is reused only while its watched
files have not changed since it was taken and Claude Code runs under the same
launch environment (BR4.1, BR4.8). Otherwise the check runs and its verdict is
stored (``verdicts``).

The launch environment counts because a session can be resumed: ``claude
--continue`` keeps the session ID, so a verdict taken under the launch script
would otherwise stand for a later start without it, whose ``gh`` and ``az`` use
your own sign-ins. Each verdict therefore keeps a fingerprint
(:func:`launch_fingerprint`): a SHA-256 digest of the names and values of the
variables that pick a sign-in, the launch variables and every listed one. A
start with another token, another Azure folder, or none of them gives another
fingerprint, and the check runs again.

The watched files are, for Azure, the
agent's folder's ``azureProfile.json`` and ``config`` and the identity file;
for GitHub, the folder ``~/.config/gh/`` and the files in it and the identity
file; for AWS, ``~/.aws/config`` and ``~/.aws/credentials``; and for every
provider, the startup files. A file's change time is the later of its
modification and status-change times, so a changed mode counts too.
"""

import base64
import binascii
import configparser
import hashlib
import json
import os
import re
import signal
import subprocess
from collections.abc import Callable, Iterable, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from pathlib import Path

from sre_guard.environment import ListedVariables, check_environment, scan_startup_files
from sre_guard.identity_file import (
    GITHUB_LOGIN,
    IDENTITY_FILE_REASON,
    IdentityFile,
    IdentityFileError,
    read_identity_file,
)
from sre_guard.model import (
    Cloud,
    GuardPolicy,
    Provider,
    SelectorKind,
    SessionIdentityVerdict,
    VerdictStatus,
)
from sre_guard.paths import fold
from sre_guard.verdicts import StoreError, VerdictStore

CHECK_TIMEOUT_SECONDS = 3.0
MAX_WATCHED_FILES = 64
"""The most files the gate watches in ~/.config/gh/; past it the folder's own time still counts."""

AZURE_EXTRA_ENV = {"AZURE_CORE_COLLECT_TELEMETRY": "no", "AZURE_CORE_ONLY_SHOW_ERRORS": "yes"}
GITHUB_EXTRA_ENV = {"GH_NO_UPDATE_NOTIFIER": "1", "GH_PROMPT_DISABLED": "1"}
AWS_EXTRA_ENV = {"AWS_PAGER": ""}
AZURE_FOLDER_FILES = ("azureProfile.json", "config")

# Reason codes kept in a verdict file (never an identity or a value).
CONFIG_DIR = "config-dir"
NOT_A_USER = "not-a-user"
OBJECT_ID = "object-id"
TENANT = "tenant"
ANSWER_SHAPE = "answer-shape"
LOGIN = "login"
ROLE = "role"
ACCOUNT = "account"
AWS_CONFIG = "aws-config"
SIGNED_OUT = "signed-out"
CLI_ERROR = "cli-error"
TIMEOUT = "timeout"
CLI_MISSING = "cli-missing"
NETWORK = "network"
VERDICT_STORE = "verdict-store"

_NONE_MARKERS = (
    "az login",
    "not logged in",
    "not logged into",
    "no subscription found",
    "interaction_required",
    "invalid_grant",
    "aadsts50173",
    "aadsts50076",
    "aadsts50078",
    "aadsts50079",
    "aadsts65001",
    "aadsts70043",
    "aadsts700082",
    "aadsts700084",
    "token has expired",
    "has expired",
    "revoked",
    "bad credentials",
    "http 401",
    "authentication required",
    "gh auth login",
    "unable to locate credentials",
    "expiredtoken",
    "invalidclienttokenid",
    "the sso session",
    "token is invalid",
)
"""Error text that means no sign-in, or an expired or refused one: verdict ``none``."""

_TRANSIENT_MARKERS = (
    "timed out",
    "timeout",
    "connection",
    "error connecting",
    "network",
    "name resolution",
    "nodename nor servname",
    "could not resolve",
    "no such host",
    "temporarily unavailable",
    "temporary failure",
    "service unavailable",
    "bad gateway",
    "gateway timeout",
    "internal server error",
    "http 429",
    "http 500",
    "http 502",
    "http 503",
    "http 504",
    "too many requests",
    "throttl",
    "rate limit",
    "max retries exceeded",
    "dial tcp",
)
"""Error text that means the service could not be reached in time: no verdict."""

_ASSUMED_ROLE = re.compile(r"arn:aws:sts::(\d{12}):assumed-role/([^/]+)/[^/]+")
_ACCOUNT_IN_ARN = re.compile(r"arn:aws:iam::(\d{12}):")


@dataclass(frozen=True, slots=True)
class CommandResult:
    """What one identity command left: its exit status and output, or why it did not finish."""

    status: int | None
    stdout: str = ""
    stderr: str = ""
    failure: str | None = None

    def __repr__(self) -> str:
        return f"CommandResult(status={self.status}, failure={self.failure})"


Runner = Callable[[Sequence[str], Mapping[str, str], float], CommandResult]


def run_command(argv: Sequence[str], env: Mapping[str, str], timeout: float) -> CommandResult:
    """Run ``argv`` with ``env``, no input and a timeout; kill its whole group if it runs over."""
    try:
        process = subprocess.Popen(  # noqa: S603 - a fixed argument list, by the policy's absolute path
            list(argv),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=dict(env),
            close_fds=True,
            start_new_session=True,
        )
    except OSError:
        return CommandResult(None, failure=CLI_MISSING)
    try:
        stdout, stderr = process.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        return CommandResult(None, failure=TIMEOUT)
    finally:
        if process.poll() is None:
            with suppress(OSError):
                os.killpg(process.pid, signal.SIGKILL)
            with suppress(subprocess.TimeoutExpired):
                process.communicate(timeout=1)
    return CommandResult(
        process.returncode,
        stdout.decode("utf-8", "replace"),
        stderr.decode("utf-8", "replace"),
    )


@dataclass(frozen=True, slots=True)
class IdentityResult:
    """One check's result. ``status`` is None when the failure was transient."""

    status: VerdictStatus | None
    reason: str | None = None


def _failed(result: CommandResult) -> IdentityResult:
    """Classify a command that failed: ``none``, or transient (status None)."""
    if result.failure is not None:
        return IdentityResult(None, result.failure)
    text = result.stderr.casefold()
    if any(marker in text for marker in _NONE_MARKERS):
        return IdentityResult(VerdictStatus.NONE, SIGNED_OUT)
    if any(marker in text for marker in _TRANSIENT_MARKERS):
        return IdentityResult(None, NETWORK)
    return IdentityResult(VerdictStatus.NONE, CLI_ERROR)


def token_claims(token: str) -> dict[str, object]:
    """Return the claims of a JWT's payload, decoded in memory; raise ValueError if malformed."""
    parts = token.split(".")
    if len(parts) != 3 or not parts[1]:
        raise ValueError("not a signed JWT")
    payload = parts[1] + "=" * (-len(parts[1]) % 4)
    try:
        claims = json.loads(base64.urlsafe_b64decode(payload.encode("ascii")))
    except (binascii.Error, UnicodeError, json.JSONDecodeError):
        raise ValueError("the payload is not base64url JSON") from None
    if not isinstance(claims, dict):
        raise ValueError("the payload is not a JSON object")
    return claims


def _same_folder(left: str, right: str) -> bool:
    return fold(os.path.realpath(left)) == fold(os.path.realpath(right))


def check_azure(
    identity: IdentityFile, env: Mapping[str, str], az: str, runner: Runner
) -> IdentityResult:
    """The Azure identity check of SD-7: the folder, then one token read."""
    folder = env.get("AZURE_CONFIG_DIR")
    if not folder or not os.path.isabs(folder):
        return IdentityResult(VerdictStatus.OTHER, CONFIG_DIR)
    if not _same_folder(folder, identity.azure_config_dir):
        return IdentityResult(VerdictStatus.OTHER, CONFIG_DIR)
    argv = (az, "account", "get-access-token", "--output", "json")
    result = runner(argv, {**env, **AZURE_EXTRA_ENV}, CHECK_TIMEOUT_SECONDS)
    if result.status != 0:
        return _failed(result)
    try:
        answer = json.loads(result.stdout)
        token = answer.get("accessToken") if isinstance(answer, dict) else None
        if not isinstance(token, str):
            raise ValueError("no access token")
        claims = token_claims(token)
    except ValueError:
        return IdentityResult(VerdictStatus.OTHER, ANSWER_SHAPE)
    # Only these three facts leave this function; the token and the output are dropped here.
    object_id, tenant, scopes = claims.get("oid"), claims.get("tid"), claims.get("scp")
    del answer, token, claims, result
    if not isinstance(scopes, str) or not scopes.strip():
        return IdentityResult(VerdictStatus.OTHER, NOT_A_USER)
    if not isinstance(object_id, str) or object_id.lower() != identity.azure_object_id:
        return IdentityResult(VerdictStatus.OTHER, OBJECT_ID)
    if not isinstance(tenant, str) or tenant.lower() != identity.azure_tenant_id:
        return IdentityResult(VerdictStatus.OTHER, TENANT)
    return IdentityResult(VerdictStatus.CONFIRMED)


def check_github(
    identity: IdentityFile, env: Mapping[str, str], gh: str, runner: Runner
) -> IdentityResult:
    """The GitHub identity check of BR4.5: the authenticated login."""
    argv = (gh, "api", "user", "--jq", ".login")
    result = runner(argv, {**env, **GITHUB_EXTRA_ENV}, CHECK_TIMEOUT_SECONDS)
    if result.status != 0:
        return _failed(result)
    login = result.stdout.strip()
    if GITHUB_LOGIN.fullmatch(login) is None:
        return IdentityResult(VerdictStatus.OTHER, LOGIN)
    if login.casefold() != identity.github_login.casefold():
        return IdentityResult(VerdictStatus.OTHER, LOGIN)
    return IdentityResult(VerdictStatus.CONFIRMED)


def profile_account(config_file: Path, profile: str) -> str | None:
    """Return the account the read-only profile names in ``~/.aws/config``, or None."""
    parser = configparser.ConfigParser(interpolation=None, strict=False)
    try:
        with config_file.open(encoding="utf-8") as handle:
            parser.read_string(handle.read(64 * 1024))
    except (OSError, UnicodeDecodeError, configparser.Error):
        return None
    section = f"profile {profile}" if profile != "default" else "default"
    if not parser.has_section(section):
        return None
    account = parser.get(section, "sso_account_id", fallback="").strip()
    if re.fullmatch(r"\d{12}", account):
        return account
    match = _ACCOUNT_IN_ARN.match(parser.get(section, "role_arn", fallback="").strip())
    return match.group(1) if match else None


def check_aws(
    env: Mapping[str, str],
    aws: str,
    runner: Runner,
    *,
    profile: str,
    role_prefix: str,
    config_file: Path,
) -> IdentityResult:
    """The dormant AWS identity check: an assumed role with the prefix, in the profile's account."""
    account = profile_account(config_file, profile)
    if account is None:
        return IdentityResult(VerdictStatus.NONE, AWS_CONFIG)
    argv = (aws, "--profile", profile, "sts", "get-caller-identity", "--output", "json")
    result = runner(argv, {**env, **AWS_EXTRA_ENV}, CHECK_TIMEOUT_SECONDS)
    if result.status != 0:
        return _failed(result)
    try:
        answer = json.loads(result.stdout)
    except ValueError:
        return IdentityResult(VerdictStatus.OTHER, ANSWER_SHAPE)
    arn = answer.get("Arn") if isinstance(answer, dict) else None
    match = _ASSUMED_ROLE.fullmatch(arn) if isinstance(arn, str) else None
    if match is None or not match.group(2).startswith(role_prefix):
        return IdentityResult(VerdictStatus.OTHER, ROLE)
    if match.group(1) != account:
        return IdentityResult(VerdictStatus.OTHER, ACCOUNT)
    return IdentityResult(VerdictStatus.CONFIRMED)


LAUNCH_FINGERPRINT_DOMAIN = b"sre-lab-guard launch environment v1\x00"
"""Prefixed to every launch fingerprint, so the digest means nothing outside this use."""


def launch_fingerprint(
    env: Mapping[str, str], listed: ListedVariables, launch_variables: Iterable[str]
) -> str:
    """Return the SHA-256 digest of the variables in ``env`` that pick a sign-in (BR4.8).

    Each launch variable and each listed variable that is set goes in by name and
    value, in name order, each part prefixed with its length so that no two
    environments run together. Other variables, ``allowedCloudVariables``
    included, do not count. Only the digest leaves this function.
    """
    launch = frozenset(launch_variables)
    digest = hashlib.sha256(LAUNCH_FINGERPRINT_DOMAIN)
    for name in sorted(env):
        if name not in launch and name not in listed:
            continue
        for part in (name, env[name]):
            encoded = part.encode("utf-8", "surrogateescape")
            digest.update(len(encoded).to_bytes(8, "big"))
            digest.update(encoded)
    return digest.hexdigest()


def _change_ns(path: Path) -> int | None:
    times: list[int] = []
    for reader in (os.stat, os.lstat):
        with suppress(OSError):
            facts = reader(path)
            times.extend((facts.st_mtime_ns, facts.st_ctime_ns))
    return max(times) if times else None


def latest_change(paths: Sequence[Path]) -> datetime | None:
    """Return the latest change time among ``paths`` that exist, exact to the microsecond."""
    found = [ns for ns in (_change_ns(path) for path in paths) if ns is not None]
    if not found:
        return None
    return datetime(1970, 1, 1, tzinfo=UTC) + timedelta(microseconds=max(found) // 1000)


class GateOutcome(StrEnum):
    """``allowed``: the verdict is confirmed. ``refused``: other or none. ``failed``: no verdict."""

    ALLOWED = "allowed"
    REFUSED = "refused"
    FAILED = "failed"


@dataclass(frozen=True, slots=True)
class GateResult:
    """Whether a call may go on for one provider, and the verdict's reason code."""

    outcome: GateOutcome
    provider: Provider
    status: VerdictStatus | None = None
    reason_code: str | None = None


@dataclass(frozen=True, slots=True)
class GateSettings:
    """What the gate needs from the policy and the home directory."""

    identity_file: Path
    startup_files: tuple[Path, ...]
    commands: Mapping[Provider, str]
    listed: ListedVariables
    launch_variables: frozenset[str]
    github_config_dir: Path
    aws_config_files: tuple[Path, ...] = ()
    aws_profile: str | None = None
    aws_role_prefix: str | None = None


class IdentityGate:
    """Answers whether a session may use a provider's tools, checking once per session."""

    def __init__(
        self,
        settings: GateSettings,
        store: VerdictStore,
        env: Mapping[str, str],
        *,
        runner: Runner = run_command,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.settings = settings
        self.store = store
        self.env = env
        self.runner = runner
        self.clock = clock
        self._identity: IdentityFile | None = None
        self._identity_read = False

    def identity(self) -> IdentityFile | None:
        """The identity file, read once per gate; None when it cannot be trusted."""
        if not self._identity_read:
            self._identity_read = True
            with suppress(IdentityFileError):
                self._identity = read_identity_file(self.settings.identity_file)
        return self._identity

    def watched(self, provider: Provider) -> list[Path]:
        """The files a verdict for ``provider`` rests on (BR4.8)."""
        settings = self.settings
        paths = list(settings.startup_files)
        if provider is Provider.AWS:
            return [*paths, *settings.aws_config_files]
        paths.append(settings.identity_file)
        if provider is Provider.AZURE:
            identity = self.identity()
            if identity is not None:
                folder = Path(identity.azure_config_dir)
                paths.extend(folder / name for name in AZURE_FOLDER_FILES)
            return paths
        folder = settings.github_config_dir
        paths.append(folder)
        with suppress(OSError):
            entries = sorted(os.scandir(folder), key=lambda entry: entry.name)
            paths.extend(Path(entry.path) for entry in entries[:MAX_WATCHED_FILES])
        return paths

    def check(self, provider: Provider) -> IdentityResult:
        """Run the environment checks, then the provider's own check."""
        settings = self.settings
        reason = check_environment(self.env, settings.listed, settings.launch_variables)
        reason = reason or scan_startup_files(settings.startup_files, settings.listed)
        if reason is not None:
            return IdentityResult(VerdictStatus.OTHER, reason)
        command = settings.commands.get(provider)
        if command is None:
            return IdentityResult(None, CLI_MISSING)
        if provider is Provider.AWS:
            if not settings.aws_profile or not settings.aws_role_prefix:
                return IdentityResult(VerdictStatus.NONE, AWS_CONFIG)
            config = next(iter(settings.aws_config_files), Path("/nonexistent"))
            return check_aws(
                self.env,
                command,
                self.runner,
                profile=settings.aws_profile,
                role_prefix=settings.aws_role_prefix,
                config_file=config,
            )
        identity = self.identity()
        if identity is None:
            return IdentityResult(VerdictStatus.NONE, IDENTITY_FILE_REASON)
        if provider is Provider.AZURE:
            return check_azure(identity, self.env, command, self.runner)
        return check_github(identity, self.env, command, self.runner)

    def launch_fingerprint(self) -> str:
        """The fingerprint of the environment Claude Code was started with (BR4.8)."""
        settings = self.settings
        return launch_fingerprint(self.env, settings.listed, settings.launch_variables)

    def require(self, session_id: str, provider: Provider) -> GateResult:
        """Return whether the session may use ``provider``'s tools now (BR4.1, BR4.3, BR4.5)."""
        try:
            stored = self.store.read(session_id, provider)
        except StoreError:
            return GateResult(GateOutcome.FAILED, provider, None, VERDICT_STORE)
        watched = self.watched(provider)
        fingerprint = self.launch_fingerprint()
        replace = False
        if stored is not None and stored.status is not VerdictStatus.UNCHECKED:
            same_files = latest_change(watched) == stored.watched_files_changed_at
            if same_files and stored.launch_fingerprint == fingerprint:
                return _from_verdict(stored)
            replace = True
        result = self.check(provider)
        if result.status is None:
            return GateResult(GateOutcome.FAILED, provider, None, result.reason)
        verdict = SessionIdentityVerdict(
            session_id=session_id,
            provider=provider,
            status=result.status,
            checked_at=self.clock(),
            watched_files_changed_at=latest_change(watched),
            reason_code=result.reason,
            launch_fingerprint=fingerprint,
        )
        try:
            standing = self.store.write(verdict, replace=replace)
        except StoreError:
            return GateResult(GateOutcome.FAILED, provider, None, VERDICT_STORE)
        if standing.launch_fingerprint != fingerprint:
            # Another start of the same session stored its verdict first (BR4.7);
            # it does not speak for this environment, so this check's own result counts.
            return _from_verdict(verdict)
        return _from_verdict(standing)


AZURE_FOLDER_VARIABLE = "AZURE_CONFIG_DIR"
"""The variable the launch command sets to the agent's Azure CLI folder (SD-8)."""


def _home_path(path: str, home: str) -> Path:
    return Path(home + path[1:]) if path.startswith("~/") else Path(path)


def gate_for(policy: GuardPolicy, home: str, env: Mapping[str, str]) -> IdentityGate:
    """Return the identity gate the policy describes, for this home and environment."""
    listed = ListedVariables(
        [s.name for s in policy.credential_selectors if s.kind is SelectorKind.ENV_VAR],
        policy.allowed_cloud_variables,
    )
    launch = {AZURE_FOLDER_VARIABLE}
    if policy.agent_github_identity is not None:
        launch.add(policy.agent_github_identity.token_source)
    aws = [ref for ref in policy.read_only_identity_refs if ref.cloud is Cloud.AWS]
    settings = GateSettings(
        identity_file=_home_path(policy.local_identity_file, home),
        startup_files=tuple(_home_path(entry.pattern, home) for entry in policy.startup_files),
        commands=policy.identity_commands,
        listed=listed,
        launch_variables=frozenset(launch),
        github_config_dir=Path(home) / ".config" / "gh",
        aws_config_files=(Path(home) / ".aws" / "config", Path(home) / ".aws" / "credentials"),
        aws_profile=aws[0].profile_name if aws else None,
        aws_role_prefix=aws[0].role_name_prefix if aws else None,
    )
    store = VerdictStore(_home_path(policy.guard_state_dir, home))
    return IdentityGate(settings, store, env)


def _from_verdict(verdict: SessionIdentityVerdict) -> GateResult:
    outcome = (
        GateOutcome.ALLOWED if verdict.status is VerdictStatus.CONFIRMED else GateOutcome.REFUSED
    )
    return GateResult(outcome, verdict.provider, verdict.status, verdict.reason_code)
