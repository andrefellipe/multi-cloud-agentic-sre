"""Constants and helpers shared by u2's tests.

Every home and project path here is made up; the trees are built under each
test's ``tmp_path``.
"""

import json
import os
import shutil
import subprocess
import sys
from collections.abc import Mapping
from pathlib import Path

import pytest
from sre_guard.model import GuardPolicy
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


def call(tool_name: str, cwd: Path, **tool_input: object) -> HookCall:
    """Return a checked hook call for ``tool_name`` with ``tool_input``."""
    return HookCall(SESSION, tool_name, str(cwd), tool_input)


def bash(command: str, cwd: Path) -> HookCall:
    return call("Bash", cwd, command=command)


def judge_for(policy: GuardPolicy, project: Path, home: Path) -> Judge:
    """A judge over a temporary project and home, with a made-up environment."""
    env = {"HOME": str(home), "PATH": "/usr/bin:/bin", "USER": "example-user"}
    return Judge(policy, project_root=str(project), home=str(home), env=env)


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
        flags = ["--no-project", "--no-config", "--managed-python", "--no-python-downloads"]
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
