"""Tests for tools/claude-hooks/start-claude.sh, the launch script (plan Step 50, SD-8).

Each test copies the script into a temporary checkout, with a temporary home that
holds the identity file and the agent's Azure CLI folder. bash sources the copy
and swaps in stub commands after it loads: ``security`` is a stub script that
prints a made-up token, and ``claude`` a stub on the PATH that writes what it
was started with to a record file. Nothing reaches the Keychain, Azure or
GitHub, and the real ``claude`` never runs.

The made-up token has the prefix of a personal access token (classic), which the
script requires, then a short phrase in plain words: it is far shorter than a real
token, so no scanner takes it for one.
"""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.u2.support import AGENT_LOGIN, GUARD_DIR, LEAK_MARKER, write_identity_file

SCRIPT = GUARD_DIR / "start-claude.sh"
FAKE_TOKEN = "ghp_madeUpTestValueNotAToken"  # noqa: S105 - made up, and far shorter than a token
PLACEHOLDER = "pending-rollout-step-9"

POLLUTING = {
    "AWS_PROFILE": "example-admin",
    "AWS_ACCESS_KEY_ID": "example-key",
    "AWS_AIDLC_DEFAULT_SCOPE": "classic",
    "AZURE_CLIENT_SECRET": "example-secret",
    "AZURE_CONFIG_DIR": "/elsewhere/azure",
    "AZURE_CORE_OUTPUT": "json",
    "ARM_CLIENT_ID": "example-client",
    "UV_PYTHON": "/elsewhere/python",
    "UV_PYTHON_INSTALL_DIR": "/elsewhere/pythons",
    "GH_TOKEN": "example-old-value",
    "GITHUB_TOKEN": "example-old-value",
    "GH_CONFIG_DIR": "/elsewhere/gh",
    "GH_ENTERPRISE_TOKEN": "example-old-value",
    "GITHUB_ENTERPRISE_TOKEN": "example-old-value",
    "VIRTUAL_ENV": "/elsewhere/venv",
    "CONDA_PREFIX": "/elsewhere/conda",
    "SSH_AUTH_SOCK": "/elsewhere/agent.sock",
    "SSH_AGENT_PID": "4242",
}
"""Variables the script must clear, each with a made-up value."""

KEPT = {"EXAMPLE_KEPT": "kept", "LANG": "C.UTF-8"}


class Launch:
    """A temporary checkout, home and stub commands for one run of the script."""

    def __init__(self, tmp_path: Path) -> None:
        self.tmp = tmp_path
        self.root = tmp_path / "checkout"
        self.script = self.root / "tools" / "claude-hooks" / "start-claude.sh"
        self.script.parent.mkdir(parents=True)
        shutil.copy2(SCRIPT, self.script)
        self.settings = self.root / ".claude" / "settings.json"
        self.settings.parent.mkdir(parents=True)
        self.settings.write_text(
            '{"hooks": {"PreToolUse": [{"matcher": "*", "hooks": [{"type": "command", '
            '"command": "/opt/homebrew/bin/uv", "args": ["run", "python", "-I", "-S", '
            '"${CLAUDE_PROJECT_DIR}/tools/claude-hooks/guard.py"]}]}]}}\n',
            "utf-8",
        )
        self.home = tmp_path / "home" / "example"
        self.folder = self.home / ".config" / "sre-lab-agent" / "azure"
        self.folder.mkdir(parents=True)
        self.folder.chmod(0o700)
        self.identity = write_identity_file(self.home)
        self.bin = tmp_path / "bin"
        self.bin.mkdir()
        self.record = tmp_path / "claude-record.txt"
        self.security_record = tmp_path / "security-record.txt"
        self.security = tmp_path / "stub-security"
        self.stub_security(stdout=FAKE_TOKEN + "\n")
        self.claude = self.bin / "claude"
        _write_script(
            self.claude,
            "{\n"
            '  printf "cwd=%s\\n" "$(pwd -P)"\n'
            '  for arg in "$@"; do printf "arg=%s\\n" "$arg"; done\n'
            '  printf "AZURE_CONFIG_DIR=%s\\n" "${AZURE_CONFIG_DIR-<unset>}"\n'
            '  printf "GH_TOKEN=%s\\n" "${GH_TOKEN-<unset>}"\n'
            '  printf "GIT_SSH_COMMAND=%s\\n" "${GIT_SSH_COMMAND-<unset>}"\n'
            "  env | cut -d= -f1 | sed 's/^/name=/'\n"
            f"}} > '{self.record}'\n",
        )

    def stub_security(self, *, stdout: str = "", stderr: str = "", status: int = 0) -> None:
        """Write the Keychain stub: it records its arguments, prints and exits as told."""
        _write_script(
            self.security,
            f"printf '%s\\n' \"$@\" > '{self.security_record}'\n"
            f"printf '%s' '{stdout}'\n"
            f"printf '%s' '{stderr}' >&2\n"
            f"exit {status}\n",
        )

    def env(self, **extra: str) -> dict[str, str]:
        env = {"HOME": str(self.home), "PATH": f"{self.bin}:/usr/bin:/bin", **POLLUTING, **KEPT}
        env.update(extra)
        return env

    def run(
        self,
        *args: str,
        env: dict[str, str] | None = None,
        before: str = "",
        trace: bool = False,
    ) -> subprocess.CompletedProcess[str]:
        """Source the copy, swap in the stubs, run sc_main, and print a line if it returns."""
        program = (
            'source "$1" || exit 90\n'
            'SC_SECURITY="$2"\n'
            f"{before}\n"
            'shift 2\nsc_main "$@"\nstatus=$?\necho "sc_main returned $status"\nexit 1\n'
        )
        bash = ["/bin/bash", "-x"] if trace else ["/bin/bash"]
        return subprocess.run(  # noqa: S603 - a fixed command with the test's own paths
            [*bash, "-c", program, "bash", str(self.script), str(self.security), *args],
            capture_output=True,
            text=True,
            env=env if env is not None else self.env(),
            cwd=self.tmp,
            timeout=30,
            check=False,
        )

    def recorded(self) -> list[str]:
        return self.record.read_text("utf-8").splitlines()


def _write_script(path: Path, body: str) -> None:
    path.write_text("#!/bin/sh\n" + body, "utf-8")
    path.chmod(0o755)


@pytest.fixture
def launch(tmp_path: Path) -> Launch:
    return Launch(tmp_path)


def _output(done: subprocess.CompletedProcess[str]) -> str:
    return done.stdout + done.stderr


def _stopped(done: subprocess.CompletedProcess[str], message: str) -> None:
    assert done.returncode == 1, _output(done)
    assert done.stderr.startswith("start-claude: ")
    assert message in done.stderr
    assert "sc_main returned 1" in done.stdout
    assert FAKE_TOKEN not in _output(done)


def test_req_014_1_launch_sets_the_two_selectors_and_clears_the_rest(launch: Launch) -> None:
    """The script exports the agent's folder and token, clears every listed variable,
    moves to the checkout's root and replaces itself with claude (REQ-014.1, REQ-005.2).
    """
    done = launch.run("--model", "example model", "")
    assert done.returncode == 0, _output(done)
    assert "sc_main returned" not in done.stdout
    assert FAKE_TOKEN not in _output(done)
    lines = launch.recorded()
    assert f"cwd={launch.root.resolve()}" in lines
    assert [line for line in lines if line.startswith("arg=")] == [
        "arg=--model",
        "arg=example model",
        "arg=",
    ]
    assert f"AZURE_CONFIG_DIR={launch.folder}" in lines
    assert f"GH_TOKEN={FAKE_TOKEN}" in lines
    names = {line.removeprefix("name=") for line in lines if line.startswith("name=")}
    assert names.isdisjoint(set(POLLUTING) - {"AZURE_CONFIG_DIR", "GH_TOKEN"})
    assert {"AZURE_CONFIG_DIR", "GH_TOKEN", *KEPT} <= names
    assert not any(n.startswith(("UV_", "AWS_", "ARM_")) for n in names)
    assert [n for n in names if n.startswith("AZURE_")] == ["AZURE_CONFIG_DIR"]
    assert launch.security_record.read_text("utf-8").splitlines() == [
        "find-generic-password",
        "-a",
        "sre-lab-coding-agent",
        "-s",
        "sre-lab-coding-agent-github",
        "-w",
    ]


@pytest.mark.parametrize("before", [{}, {"GIT_SSH_COMMAND": "ssh -i /elsewhere/key"}])
def test_req_014_1_the_session_cannot_reach_github_over_ssh(
    launch: Launch, before: dict[str, str]
) -> None:
    """The SSH agent's variables are cleared, and git's SSH command is /usr/bin/false, set
    or replaced, so git in the session cannot push with the owner's key (REQ-014.1).
    """
    done = launch.run(env=launch.env(**before))
    assert done.returncode == 0, _output(done)
    lines = launch.recorded()
    assert "GIT_SSH_COMMAND=/usr/bin/false" in lines
    names = {line.removeprefix("name=") for line in lines if line.startswith("name=")}
    assert names.isdisjoint({"SSH_AUTH_SOCK", "SSH_AGENT_PID"})
    assert "GIT_SSH_COMMAND" in names


def test_req_014_1_a_git_ssh_command_it_cannot_replace_stops_the_launch(launch: Launch) -> None:
    """A read-only GIT_SSH_COMMAND in the shell that sources it stops the launch (REQ-014.1)."""
    done = launch.run(before="readonly GIT_SSH_COMMAND=ssh")
    _stopped(done, "cannot set GIT_SSH_COMMAND")
    assert not launch.record.exists()


def test_req_014_1_the_token_never_reaches_output_or_a_file(launch: Launch) -> None:
    """Even under bash -x the token is never printed, and no file holds it (REQ-014.1)."""
    done = launch.run(trace=True)
    assert done.returncode == 0, _output(done)
    assert FAKE_TOKEN not in _output(done)
    for path in [*launch.home.rglob("*"), *launch.root.rglob("*")]:
        if path.is_file():
            assert FAKE_TOKEN not in path.read_text("utf-8", "replace"), path


NOT_CLASSIC = "does not hold a classic personal access token (ghp_...)"


@pytest.mark.parametrize(
    ("stdout", "stderr", "status", "message"),
    [
        ("", LEAK_MARKER, 44, "the Keychain holds no token under sre-lab-coding-agent-github"),
        ("", "", 0, NOT_CLASSIC),
        (f"{FAKE_TOKEN} {LEAK_MARKER}\n", "", 0, NOT_CLASSIC),
        ("ghp_\n", "", 0, NOT_CLASSIC),
        ("ghp_made_up_value\n", "", 0, NOT_CLASSIC),
        ("github_pat_madeUpTestValue\n", "", 0, NOT_CLASSIC),
        ("gho_madeUpTestValue\n", "", 0, NOT_CLASSIC),
        ("madeUpTestValueNoPrefix\n", "", 0, NOT_CLASSIC),
        ("GHP_madeUpTestValue\n", "", 0, NOT_CLASSIC),
    ],
    ids=[
        "read-fails",
        "empty",
        "wrong-shape",
        "prefix-alone",
        "underscore-after-prefix",
        "fine-grained",
        "oauth",
        "no-prefix",
        "upper-case-prefix",
    ],
)
def test_req_014_1_a_failed_keychain_read_stops_the_launch(
    launch: Launch, stdout: str, stderr: str, status: int, message: str
) -> None:
    """A Keychain read that fails, or gives anything but a personal access token
    (classic), stops it, and never shows what the Keychain gave (REQ-014.1).
    """
    launch.stub_security(stdout=stdout, stderr=stderr, status=status)
    done = launch.run()
    _stopped(done, message)
    assert LEAK_MARKER not in _output(done)
    if stdout.strip():
        assert stdout.strip() not in _output(done).replace(message, "")
    assert not launch.record.exists()


def _set_line(identity: Path, key: str, value: str) -> None:
    text = identity.read_text("utf-8").splitlines()
    identity.write_text(
        "".join(f'{key} = "{value}"\n' if line.startswith(key) else line + "\n" for line in text),
        "utf-8",
    )


IDENTITY_FAULTS = [
    ("missing", "the identity file is missing"),
    ("link", "the identity file is a symbolic link"),
    ("folder", "the identity file is not a regular file"),
    ("mode-644", "the identity file's mode is not 0600"),
    ("mode-640", "the identity file's mode is not 0600"),
    ("too-big", "the identity file is larger than 4 KiB"),
    ("extra-key", "the identity file holds a key other than the four"),
    ("missing-key", "the identity file does not hold exactly the four keys"),
    ("twice", "the identity file gives githubLogin twice"),
    ("single-quotes", 'the identity file holds a line that is not key = "value"'),
    ("relative-folder", "azureConfigDir is not an absolute folder path"),
    ("root-folder", "azureConfigDir is not an absolute folder path"),
    ("bad-object-id", "azureObjectId is not a GUID"),
    ("bad-tenant", "azureTenantId is not a GUID"),
    ("bad-login", "githubLogin is not a GitHub login"),
    ("long-login", "githubLogin is not a GitHub login"),
    ("placeholder", "the identity file still holds the placeholder login"),
]


def _break_identity(launch: Launch, fault: str) -> None:
    identity = launch.identity
    good = identity.read_text("utf-8")
    if fault == "missing":
        identity.unlink()
    elif fault == "link":
        target = launch.tmp / "elsewhere.toml"
        identity.rename(target)
        identity.symlink_to(target)
    elif fault == "folder":
        identity.unlink()
        identity.mkdir()
    elif fault.startswith("mode-"):
        identity.chmod(int(fault.removeprefix("mode-"), 8))
    elif fault == "too-big":
        identity.write_text(good + "#" * 4096 + "\n", "utf-8")
    elif fault == "extra-key":
        identity.write_text(good + 'awsProfile = "example"\n', "utf-8")
    elif fault == "missing-key":
        identity.write_text(
            "".join(line + "\n" for line in good.splitlines() if "Tenant" not in line), "utf-8"
        )
    elif fault == "twice":
        identity.write_text(good + f'githubLogin = "{AGENT_LOGIN}"\n', "utf-8")
    elif fault == "single-quotes":
        _set_line(identity, "githubLogin", "x")
        identity.write_text(
            identity.read_text("utf-8").replace('githubLogin = "x"', "githubLogin = 'x'"), "utf-8"
        )
    elif fault == "relative-folder":
        _set_line(identity, "azureConfigDir", "relative/azure")
    elif fault == "root-folder":
        _set_line(identity, "azureConfigDir", "///")
    elif fault == "bad-object-id":
        _set_line(identity, "azureObjectId", "not-a-guid")
    elif fault == "bad-tenant":
        _set_line(identity, "azureTenantId", "11111111-2222-4333-8444-55555555555")
    elif fault == "bad-login":
        _set_line(identity, "githubLogin", "example--bot")
    elif fault == "long-login":
        _set_line(identity, "githubLogin", "a" * 40)
    elif fault == "placeholder":
        _set_line(identity, "githubLogin", PLACEHOLDER)


@pytest.mark.parametrize(("fault", "message"), IDENTITY_FAULTS, ids=[f for f, _ in IDENTITY_FAULTS])
def test_req_014_1_a_missing_or_insecure_identity_file_stops_the_launch(
    launch: Launch, fault: str, message: str
) -> None:
    """The identity file is read with identity_file.py's checks; any fault stops it
    before the Keychain is read (REQ-014.1, REQ-012.1).
    """
    _break_identity(launch, fault)
    done = launch.run()
    _stopped(done, message)
    assert not launch.security_record.exists()
    assert not launch.record.exists()


def test_req_014_1_blank_lines_and_comments_in_the_identity_file_are_accepted(
    launch: Launch,
) -> None:
    """TOML comments and blank lines are fine, as for the guard's reader (REQ-014.1)."""
    text = launch.identity.read_text("utf-8")
    launch.identity.write_text(
        "# made-up identities\n\n" + text.replace("\n", "  # note\n", 1), "utf-8"
    )
    done = launch.run()
    assert done.returncode == 0, _output(done)


def test_req_014_1_an_identity_file_of_another_user_stops_the_launch(launch: Launch) -> None:
    """A file not owned by you stops it; id is swapped for a stub that names another user."""
    done = launch.run(before="id() { echo 4242; }")
    _stopped(done, "the identity file belongs to another user")


FOLDER_FAULTS = [
    ("missing", "the agent's Azure CLI folder is missing"),
    ("link", "the agent's Azure CLI folder is a symbolic link"),
    ("file", "the agent's Azure CLI folder is not a folder"),
    ("mode-755", "the agent's Azure CLI folder is open to others"),
    ("mode-710", "the agent's Azure CLI folder is open to others"),
    ("mode-701", "the agent's Azure CLI folder is open to others"),
]


@pytest.mark.parametrize(("fault", "message"), FOLDER_FAULTS, ids=[f for f, _ in FOLDER_FAULTS])
def test_req_014_1_a_missing_or_open_agent_folder_stops_the_launch(
    launch: Launch, fault: str, message: str
) -> None:
    """The agent's Azure CLI folder must be a folder of yours, closed to others (REQ-014.1)."""
    folder = launch.folder
    if fault == "missing":
        folder.rmdir()
    elif fault == "link":
        target = launch.tmp / "elsewhere-azure"
        folder.rename(target)
        folder.symlink_to(target, target_is_directory=True)
    elif fault == "file":
        folder.rmdir()
        folder.write_text("example\n", "utf-8")
    else:
        folder.chmod(int(fault.removeprefix("mode-"), 8))
    done = launch.run()
    _stopped(done, message)
    assert not launch.security_record.exists()


def test_req_014_1_an_agent_folder_of_another_user_stops_the_launch(launch: Launch) -> None:
    """The folder check compares the owner with you; the file check passes first."""
    me = os.getuid()
    done = launch.run(
        before=f'id() {{ if [ "$SC_AZURE_DIR" ]; then echo 4242; else echo {me}; fi; }}'
    )
    _stopped(done, "the agent's Azure CLI folder belongs to another user")


def test_req_014_1_without_claude_on_the_path_it_stops_before_the_keychain(
    launch: Launch,
) -> None:
    """claude missing from PATH stops it, and the Keychain is never read (REQ-014.1)."""
    launch.claude.unlink()
    done = launch.run()
    _stopped(done, "claude is not on PATH")
    assert not launch.security_record.exists()


def test_req_014_1_a_claude_function_is_not_taken_for_the_program(launch: Launch) -> None:
    """Only a program on PATH counts as claude, never a shell function."""
    launch.claude.unlink()
    done = launch.run(before="claude() { echo function-ran; }")
    _stopped(done, "claude is not on PATH")
    assert "function-ran" not in done.stdout


def test_req_014_1_inside_claude_code_it_refuses_to_start(launch: Launch) -> None:
    """Run from a Claude Code session, which sets CLAUDECODE, it stops at once."""
    done = launch.run(env=launch.env(CLAUDECODE="1"))
    _stopped(done, "this runs from your own terminal, not inside Claude Code")
    assert not launch.security_record.exists()


@pytest.mark.parametrize(
    ("where", "text", "message"),
    [
        ("project", '{"hooks": {}}\n', "does not start the guard"),
        ("absent", "", "does not start the guard"),
        (
            "project",
            '{"disableAllHooks": true, "command": "tools/claude-hooks/guard.py"}\n',
            "turns hooks off: this checkout's .claude/settings.json",
        ),
        (
            "local",
            '{"disableAllHooks": true}\n',
            "turns hooks off: this checkout's .claude/settings.local.json",
        ),
        (
            "user",
            '{"allowManagedHooksOnly": true}\n',
            "turns hooks off: your ~/.claude/settings.json",
        ),
    ],
)
def test_req_009_1_settings_without_the_guard_stop_the_launch(
    launch: Launch, where: str, text: str, message: str
) -> None:
    """The checkout's settings must start the guard, and no settings file may turn hooks off
    (REQ-009.1, REQ-005.1).
    """
    if where == "project":
        launch.settings.write_text(text, "utf-8")
    elif where == "absent":
        launch.settings.unlink()
    elif where == "local":
        (launch.root / ".claude" / "settings.local.json").write_text(text, "utf-8")
    else:
        user = launch.home / ".claude" / "settings.json"
        user.parent.mkdir(parents=True)
        user.write_text(text, "utf-8")
    done = launch.run()
    _stopped(done, message)
    assert not launch.security_record.exists()


def test_req_014_1_run_directly_it_stops_with_status_1(launch: Launch) -> None:
    """Run as a program, not sourced, a stop exits 1 with its one line (REQ-014.1)."""
    launch.identity.unlink()
    done = subprocess.run(  # noqa: S603 - a fixed command with the test's own paths
        ["/bin/bash", str(launch.script), "--example"],
        capture_output=True,
        text=True,
        env=launch.env(),
        cwd=launch.tmp,
        timeout=30,
        check=False,
    )
    assert done.returncode == 1
    assert done.stdout == ""
    assert done.stderr.startswith("start-claude: the identity file is missing")
    assert not launch.record.exists()


def test_req_014_1_the_script_is_executable_and_names_the_fixed_keychain_entry() -> None:
    """The committed script can be run as a program and holds the fixed service name (SD-8)."""
    assert os.access(SCRIPT, os.X_OK)
    text = SCRIPT.read_text("utf-8")
    assert 'SC_KEYCHAIN_SERVICE="sre-lab-coding-agent-github"' in text
    assert 'SC_SECURITY="/usr/bin/security"' in text
    assert "set -x" not in text.replace("set +x", "")
