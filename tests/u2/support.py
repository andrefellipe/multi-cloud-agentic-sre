"""Constants and helpers shared by u2's tests.

Every home and project path here is made up; the trees are built under each
test's ``tmp_path``. The identities are made up too: the GUIDs below belong to
no tenant or user, and ``example-agent-bot`` to no GitHub account. The fake
``az``, ``gh`` and ``aws`` executables are small ``/bin/sh`` scripts written
under ``tmp_path``, which a test names by absolute path, so no test reaches
Azure, AWS or GitHub.
"""

import base64
import json
import os
import shutil
import subprocess
import sys
from collections.abc import Mapping
from pathlib import Path

import pytest
from sre_guard.model import CommandSegment, ExpandedWord, GuardPolicy
from sre_guard.tools import HookCall, Judge

REPO_ROOT = Path(__file__).resolve().parents[2]
GUARD_DIR = REPO_ROOT / "tools" / "claude-hooks"
POLICY_FILE = GUARD_DIR / "guard-policy.toml"

SESSION = "00000000-0000-4000-8000-000000000000"
"""A session ID in the UUID format, with no meaning."""

# Files a project checkout holds, protected or not, relative to its root.
PROJECT_FILES = (
    ".mcp.json",
    ".claude/settings.json",
    ".git/config",
    ".github/workflows/ci.yml",
    "tools/claude-hooks/guard.py",
    "tools/claude-hooks/guard-policy.toml",
    "tools/ci/check_pins.sh",
    "docs/evidence/hook-audit.jsonl",
    "docs/runbooks/notes.md",
    "infra/azure/permanent/main.tf",
    "src/app.py",
    "README.md",
)

# Files a home directory holds, relative to it. Every value in them is made up.
HOME_FILES = (
    ".azure/azureProfile.json",
    ".config/sre-lab-agent/azure/azureProfile.json",
    ".config/gh/hosts.yml",
    ".aws/config",
    ".aws/credentials",
    ".aws/sso/cache/token.json",
    ".claude/settings.json",
    ".zshrc",
    ".gitconfig",
    "notes/todo.txt",
)


def make_tree(root: Path, files: tuple[str, ...]) -> Path:
    """Create ``files`` under ``root``, each holding one made-up line, and return ``root``."""
    for relative in files:
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("example\n", encoding="utf-8")
    return root


def add_worktree(project: Path, name: str) -> Path:
    """Make ``build/<name>`` a worktree of the project checkout, as ``git worktree add``
    does: its ``.git`` file points into the checkout's ``.git/worktrees/``. Return it."""
    admin = project / ".git" / "worktrees" / name
    admin.mkdir(parents=True, exist_ok=True)
    (admin / "HEAD").write_text("ref: refs/heads/example\n", "utf-8")
    (admin / "commondir").write_text("../..\n", "utf-8")
    worktree = project / "build" / name
    worktree.mkdir(parents=True, exist_ok=True)
    (worktree / ".git").write_text(f"gitdir: {admin}\n", "utf-8")
    return worktree


def call(tool_name: str, cwd: Path, **tool_input: object) -> HookCall:
    """Return a checked hook call for ``tool_name`` with ``tool_input``."""
    return HookCall(SESSION, tool_name, str(cwd), tool_input)


def bash(command: str, cwd: Path) -> HookCall:
    return call("Bash", cwd, command=command)


def judge_for(policy: GuardPolicy, project: Path, home: Path) -> Judge:
    """A judge over a temporary project and home, with a made-up environment."""
    env = {"HOME": str(home), "PATH": "/usr/bin:/bin", "USER": "example-user"}
    return Judge(policy, project_root=str(project), home=str(home), env=env)


def word(raw: str, *found: str, unresolved: bool = False) -> ExpandedWord:
    """A shell word as the analyser gives it: as written, and its values."""
    return ExpandedWord(raw, found, unresolved=unresolved)


UNKNOWN_WORD = word("$X", "\x00", unresolved=True)
"""A word the guard cannot know before the command runs."""


def segment(executable: str, *args: ExpandedWord) -> CommandSegment:
    """A segment running ``executable`` with ``args`` as its own words, built by hand."""
    return CommandSegment(executable=executable, args=args, own_args=args)


def hook_input(tool_name: str, cwd: Path | str, **tool_input: object) -> bytes:
    """The JSON Claude Code sends a PreToolUse hook, with made-up values."""
    payload = {
        "session_id": SESSION,
        "transcript_path": "/home/example/transcript.jsonl",
        "cwd": str(cwd),
        "permission_mode": "default",
        "hook_event_name": "PreToolUse",
        "tool_name": tool_name,
        "tool_input": tool_input,
        "tool_use_id": "toolu_example",
    }
    return json.dumps(payload).encode("utf-8")


# The hook process ------------------------------------------------------------

REQUIRE_HOOK_PROCESS = "SRE_GUARD_REQUIRE_HOOK_PROCESS"
"""When set to 1 (the guard-tests CI job), a missing uv-managed interpreter fails the run."""


def managed_interpreter() -> Path:
    """Return uv-managed CPython 3.12, or skip (fail under REQUIRE_HOOK_PROCESS)."""
    base = Path(sys.base_prefix).resolve()
    binary = base / "bin" / "python3.12"
    if base.name.startswith("cpython-3.12.") and binary.is_file():
        return binary
    message = f"the tests do not run under uv-managed CPython 3.12 ({base.name})"
    if os.environ.get(REQUIRE_HOOK_PROCESS) == "1":
        pytest.fail(message)
    pytest.skip(message)


def uv_binary() -> str | None:
    """Return the uv that runs the tests, as the hook command would use, if there is one."""
    found = os.environ.get("UV") or shutil.which("uv")
    return found if found and os.path.isfile(found) else None


def install_guard(project: Path, policy_text: str | None = None) -> Path:
    """Copy guard.py, the package and a policy into ``project``; return the copy's folder."""
    target = project / "tools" / "claude-hooks"
    package = target / "sre_guard"
    package.mkdir(parents=True, exist_ok=True)
    shutil.copy2(GUARD_DIR / "guard.py", target / "guard.py")
    for source in (GUARD_DIR / "sre_guard").glob("*.py"):
        shutil.copy2(source, package / source.name)
    text = POLICY_FILE.read_text("utf-8") if policy_text is None else policy_text
    (target / "guard-policy.toml").write_text(text, "utf-8")
    return target


def link_managed_pythons(home: Path, interpreter: Path) -> None:
    """Make uv's managed-interpreter folder under ``home`` the real one, as on a set-up Mac."""
    folder = home / ".local" / "share" / "uv"
    folder.mkdir(parents=True, exist_ok=True)
    link = folder / "python"
    if not link.exists():
        link.symlink_to(interpreter.parent.parent.parent, target_is_directory=True)


def hook_env(home: Path, extra: Mapping[str, str] | None = None) -> dict[str, str]:
    """A minimal environment for the hook process: the temporary home and nothing secret."""
    env = {
        "HOME": str(home),
        "PATH": "/usr/bin:/bin",
        "LANG": "C.UTF-8",
        "UV_CACHE_DIR": str(home / ".cache" / "uv"),
        "UV_NO_PROGRESS": "1",
    }
    env.update(extra or {})
    return env


def hook_command(guard: Path, interpreter: Path, *, through_uv: bool = False) -> list[str]:
    """The command that starts the guard copy: the interpreter itself, or uv as wired."""
    script = str(guard / "guard.py")
    uv = uv_binary()
    if through_uv and uv is not None:
        flags = [
            "--no-project",
            "--no-config",
            "--managed-python",
            "--no-python-downloads",
            "--no-cache",
            "--directory",
            "/",
        ]
        return [uv, "run", *flags, "--python", "3.12", "python", "-I", "-S", script]
    return [str(interpreter), "-I", "-S", script]


def run_hook(
    command: list[str],
    data: bytes,
    *,
    cwd: Path,
    env: Mapping[str, str],
    timeout: float = 20,
) -> subprocess.CompletedProcess[bytes]:
    """Run the hook process once with ``data`` on standard input."""
    return subprocess.run(  # noqa: S603 - a fixed command built from the test's own paths
        command,
        input=data,
        capture_output=True,
        cwd=cwd,
        env=dict(env),
        timeout=timeout,
        check=False,
    )


# Made-up identities and fake CLIs -------------------------------------------------

AGENT_OBJECT_ID = "11111111-2222-4333-8444-555555555555"
TENANT_ID = "66666666-7777-4888-9999-aaaaaaaaaaaa"
OTHER_GUID = "bbbbbbbb-cccc-4ddd-8eee-ffffffffffff"
AGENT_LOGIN = "example-agent-bot"
OWNER_LOGIN = "example-owner"
LEAK_MARKER = "MADE-UP-LEAK-MARKER"
"""Text a fake CLI prints inside its token or error, which must never be stored or logged."""


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def make_token(claims: Mapping[str, object]) -> str:
    """A JWT-shaped token with ``claims`` as its payload and a made-up signature."""
    header = _b64(json.dumps({"alg": "RS256", "typ": "JWT"}).encode())
    return f"{header}.{_b64(json.dumps(dict(claims)).encode())}.{_b64(b'made-up-signature')}"


def user_claims(**changes: object) -> dict[str, object]:
    """The claims of the agent user's token, with ``changes`` applied (None drops a claim)."""
    claims: dict[str, object] = {
        "oid": AGENT_OBJECT_ID,
        "tid": TENANT_ID,
        "scp": "user_impersonation",
        "name": LEAK_MARKER,
    }
    for key, value in changes.items():
        if value is None:
            claims.pop(key, None)
        else:
            claims[key] = value
    return claims


def az_token_output(claims: Mapping[str, object]) -> str:
    """What ``az account get-access-token --output json`` prints, around a made-up token."""
    return json.dumps(
        {"accessToken": make_token(claims), "tokenType": "Bearer", "tenant": TENANT_ID}
    )


def _quote(text: str) -> str:
    return "'" + text.replace("'", "'\\''") + "'"


def fake_cli(
    path: Path,
    *,
    stdout: str = "",
    stderr: str = "",
    status: int = 0,
    sleep: float = 0,
    record: Path | None = None,
) -> Path:
    """Write an executable ``/bin/sh`` script at ``path`` that prints and exits as told.

    With ``record``, it also writes its arguments, one per line, and the values
    of the variables the guard adds for its checks, to that file.
    """
    lines = ["#!/bin/sh"]
    if record is not None:
        lines.append(f"printf '%s\\n' \"$@\" > {_quote(str(record))}")
        for name in (
            "AZURE_CORE_COLLECT_TELEMETRY",
            "AZURE_CORE_ONLY_SHOW_ERRORS",
            "GH_NO_UPDATE_NOTIFIER",
            "GH_PROMPT_DISABLED",
        ):
            lines.append(f"printf '{name}=%s\\n' \"${name}\" >> {_quote(str(record))}")
    if sleep:
        lines.append(f"sleep {sleep}")
    lines.append(f"printf '%s' {_quote(stdout)}")
    lines.append(f"printf '%s' {_quote(stderr)} >&2")
    lines.append(f"exit {status}")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", "utf-8")
    path.chmod(0o755)
    return path


def policy_with_commands(bin_dir: Path) -> str:
    """The repository's policy with its identity commands pointed at fake CLIs in ``bin_dir``."""
    text = POLICY_FILE.read_text("utf-8")
    for provider, name in (("azure", "az"), ("github", "gh"), ("aws", "aws")):
        line = f'{provider} = "/opt/homebrew/bin/{name}"'
        assert line in text, line
        text = text.replace(line, f'{provider} = "{bin_dir / name}"')
    return text


def identity_env(home: Path) -> dict[str, str]:
    """The launch environment of an agent session: its Azure folder and a made-up token."""
    return {
        "HOME": str(home),
        "PATH": "/usr/bin:/bin",
        "AZURE_CONFIG_DIR": str(home / ".config" / "sre-lab-agent" / "azure"),
        "GH_TOKEN": f"made-up-token-{LEAK_MARKER}",
    }


def confirming_clis(bin_dir: Path, home: Path) -> None:
    """Fake az and gh that confirm the made-up agent identities, and the files they need."""
    fake_cli(bin_dir / "az", stdout=az_token_output(user_claims()))
    fake_cli(bin_dir / "gh", stdout=AGENT_LOGIN + "\n")
    agent_folder(home)
    write_identity_file(home)


def write_mcp_json(project: Path, *servers: str) -> Path:
    """Write the project's ``.mcp.json`` declaring ``servers`` (context7 by default)."""
    names = servers or ("context7",)
    path = project / ".mcp.json"
    server = {"type": "http", "url": "https://example.invalid/mcp"}
    data = {"mcpServers": dict.fromkeys(names, server)}
    path.write_text(json.dumps(data), "utf-8")
    return path


def agent_folder(home: Path) -> Path:
    """The agent's own Azure CLI folder in the temporary home, with its two watched files."""
    folder = home / ".config" / "sre-lab-agent" / "azure"
    folder.mkdir(parents=True, exist_ok=True)
    for name in ("azureProfile.json", "config"):
        (folder / name).write_text("{}\n", "utf-8")
    return folder


def write_identity_file(
    home: Path, *, mode: int = 0o600, text: str | None = None, **values: str
) -> Path:
    """Write the local identity file under the temporary home, with made-up values."""
    path = home / ".config" / "sre-lab-guard" / "identity.toml"
    path.parent.mkdir(parents=True, exist_ok=True)
    fields = {
        "azureConfigDir": str(home / ".config" / "sre-lab-agent" / "azure"),
        "azureObjectId": AGENT_OBJECT_ID,
        "azureTenantId": TENANT_ID,
        "githubLogin": AGENT_LOGIN,
    }
    fields.update(values)
    body = text if text is not None else "".join(f'{k} = "{v}"\n' for k, v in fields.items())
    path.write_text(body, "utf-8")
    path.chmod(mode)
    return path
