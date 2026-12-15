"""Tests for the guard's sequence (SD-2, BR5.1, REQ-005.1, REQ-005.2, REQ-006.1).

The first half drives :func:`sre_guard.main.run` in-process, so each step and
each failure is measured. The second half runs the hook process for real: a
copy of ``guard.py``, the package and a policy in a temporary project, started
under uv-managed CPython 3.12 with ``-I -S`` and a temporary home.
"""

import io
import json
import os
import runpy
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from sre_guard import main as guard_main
from sre_guard.main import DeadlineExceededError, run
from sre_guard.reasons import (
    CREDENTIAL_STORE,
    GITHUB_IDENTITY,
    GUARD_DEADLINE,
    GUARD_FAILURE,
    GUARD_INPUT,
    GUARD_POLICY,
    GUARD_RULES,
    GUARD_RUNTIME,
    IDENTITY_CHECK_FAILED,
    IDENTITY_NOT_READ_ONLY,
    IDENTITY_RULES,
    MCP_NOT_ALLOWLISTED,
    PROTECTED_PATH,
    PROTECTED_PATH_SHELL,
    UNKNOWN_TOOL,
    UNPARSED_COMMAND,
)
from sre_guard.tools import Judge

from tests.u2.support import (
    AGENT_LOGIN,
    AGENT_OBJECT_ID,
    GUARD_DIR,
    LEAK_MARKER,
    OTHER_GUID,
    OWNER_LOGIN,
    POLICY_FILE,
    SESSION,
    TENANT_ID,
    az_token_output,
    confirming_clis,
    fake_cli,
    hook_command,
    hook_env,
    hook_input,
    identity_env,
    install_guard,
    link_managed_pythons,
    managed_interpreter,
    policy_with_commands,
    run_hook,
    user_claims,
    uv_binary,
    write_mcp_json,
)

FIXED_TIME = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)


class _Result:
    def __init__(self, status: int, stdout: bytes, stderr: str, audit: list[dict[str, Any]]):
        self.status = status
        self.stdout = stdout
        self.stderr = stderr
        self.audit = audit

    @property
    def rule(self) -> str | None:
        if not self.stdout:
            return None
        reason = json.loads(self.stdout)["hookSpecificOutput"]["permissionDecisionReason"]
        assert isinstance(reason, str)
        return reason.split("(rule ", 1)[1].split(")", 1)[0]


def _audit_lines(project: Path) -> list[dict[str, Any]]:
    log = project / "docs" / "evidence" / "hook-audit.jsonl"
    lines = log.read_text("utf-8").splitlines() if log.is_file() else []
    return [json.loads(line) for line in lines if line.startswith("{")]


@pytest.fixture
def guard(project: Path) -> Path:
    """The real policy in the temporary project's guard folder."""
    folder = project / "tools" / "claude-hooks"
    (folder / "guard-policy.toml").write_text(POLICY_FILE.read_text("utf-8"), "utf-8")
    return folder


Runner = Callable[..., _Result]


@pytest.fixture
def run_in_process(guard: Path, project: Path, home: Path) -> Runner:
    def runner(data: bytes | io.BytesIO, **overrides: Any) -> _Result:
        stdin = data if isinstance(data, io.BytesIO) else io.BytesIO(data)
        stdout = overrides.pop("stdout", io.BytesIO())
        stderr = io.StringIO()
        arguments: dict[str, Any] = {
            "guard_dir": guard,
            "stdin": stdin,
            "stdout": stdout,
            "stderr": stderr,
            "home": str(home),
            "env": {"HOME": str(home), "PATH": "/usr/bin:/bin"},
            "check_runtime": list,
            "now": lambda: FIXED_TIME,
        }
        arguments.update(overrides)
        status = run(**arguments)
        output = stdout.getvalue() if isinstance(stdout, io.BytesIO) else b""
        return _Result(status, output, stderr.getvalue(), _audit_lines(project))

    return runner


# In-process ------------------------------------------------------------------


def test_req_005_1_allow_prints_nothing(run_in_process: Runner, project: Path) -> None:
    """An allowed call prints nothing and exits 0, so Claude Code's rules still apply."""
    result = run_in_process(hook_input("Read", project, file_path=str(project / "README.md")))
    assert result.status == 0
    assert result.stdout == b""
    assert result.audit == []


def test_req_006_1_block_prints_a_deny_and_audits(run_in_process: Runner, project: Path) -> None:
    """A block prints the deny and appends one audit line with the five fields (REQ-006.1)."""
    result = run_in_process(hook_input("Write", project, file_path=str(project / ".mcp.json")))
    assert result.status == 0
    assert result.rule == PROTECTED_PATH
    assert result.audit == [
        {"ts": "2026-01-02T03:04:05Z", "toolType": "file-edit", "rule": "protected-path"}
    ]


def test_req_006_1_mcp_block_audits_server_and_tool(run_in_process: Runner, project: Path) -> None:
    result = run_in_process(hook_input("mcp__example__lookup", project, query="secret words"))
    assert result.rule == MCP_NOT_ALLOWLISTED
    assert result.audit == [
        {
            "ts": "2026-01-02T03:04:05Z",
            "toolType": "mcp",
            "rule": "mcp-not-allowlisted",
            "mcpServer": "example",
            "mcpTool": "lookup",
        }
    ]
    assert "secret words" not in (project / "docs" / "evidence" / "hook-audit.jsonl").read_text()


def test_req_006_1_mcp_resource_block_audits_server_and_tool_only(
    run_in_process: Runner, project: Path
) -> None:
    """An MCP resource read is audited like an MCP tool: its server and the resource tool,
    never the resource's URI (REQ-006.1, REQ-003.1)."""
    data = hook_input("ReadMcpResourceTool", project, server="example", uri="docs://made-up")
    listing = hook_input("ListMcpResourcesTool", project)
    assert run_in_process(data).rule == MCP_NOT_ALLOWLISTED
    assert run_in_process(listing).rule == MCP_NOT_ALLOWLISTED
    fields = {"ts": "2026-01-02T03:04:05Z", "toolType": "mcp", "rule": "mcp-not-allowlisted"}
    assert _audit_lines(project) == [
        {**fields, "mcpServer": "example", "mcpTool": "ReadMcpResourceTool"},
        {**fields, "mcpTool": "ListMcpResourcesTool"},
    ]
    assert "made-up" not in (project / "docs" / "evidence" / "hook-audit.jsonl").read_text()


def test_req_005_2_runtime_problem_blocks(run_in_process: Runner, project: Path) -> None:
    """A failed self-check blocks every call as guard-runtime (REQ-005.2)."""
    result = run_in_process(
        hook_input("Read", project, file_path="x"), check_runtime=lambda: ["not -I"]
    )
    assert result.rule == GUARD_RUNTIME
    assert result.audit[0]["rule"] == GUARD_RUNTIME
    assert result.audit[0]["toolType"] == "unknown"


def test_req_005_1_bad_input_blocks(run_in_process: Runner) -> None:
    """Malformed input blocks as guard-input (BR5.1, REQ-005.1)."""
    assert run_in_process(b"{not json").rule == GUARD_INPUT


def test_req_005_1_broken_policy_blocks(run_in_process: Runner, guard: Path, project: Path) -> None:
    """A missing or invalid policy blocks as guard-policy and still audits (BR5.1, REQ-005.1)."""
    (guard / "guard-policy.toml").write_text("policyVersion = 'one'\n", "utf-8")
    result = run_in_process(hook_input("Read", project, file_path="x"))
    assert result.rule == GUARD_POLICY
    assert result.audit[0]["rule"] == GUARD_POLICY
    (guard / "guard-policy.toml").unlink()
    assert run_in_process(hook_input("Read", project, file_path="x")).rule == GUARD_POLICY


class _SlowInput(io.BytesIO):
    def read(self, size: int | None = -1) -> bytes:
        time.sleep(5)
        return b""


def test_req_005_1_deadline_blocks(run_in_process: Runner) -> None:
    """A guard that does not finish within its deadline blocks (BR5.1, REQ-005.1)."""
    started = time.monotonic()
    result = run_in_process(_SlowInput(), deadline_seconds=0.05)
    assert result.rule == GUARD_DEADLINE
    assert time.monotonic() - started < 2


def test_req_005_1_policy_deadline_counts_from_the_start(
    run_in_process: Runner, project: Path
) -> None:
    """The policy's deadline includes the time already spent (SD-2, REQ-005.1)."""
    times = iter([0.0, 30.0])
    result = run_in_process(hook_input("Read", project, file_path="x"), clock=lambda: next(times))
    assert result.rule == GUARD_DEADLINE


def test_req_005_1_exception_blocks(
    run_in_process: Runner, project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Any exception while judging blocks as guard-failure (BR5.1, REQ-005.1)."""

    def explode(self: Judge, call: object) -> None:
        raise RuntimeError("boom")

    monkeypatch.setattr(Judge, "assess", explode)
    result = run_in_process(hook_input("Read", project, file_path="x"))
    assert result.rule == GUARD_FAILURE
    assert "boom" not in result.stdout.decode()


class _BrokenOutput(io.BytesIO):
    def write(self, data: Any) -> int:
        raise OSError("closed")


def test_req_005_1_unprintable_deny_exits_2(run_in_process: Runner, project: Path) -> None:
    """If the deny cannot be printed, exit status 2 still blocks (BR5.1, REQ-005.1)."""
    result = run_in_process(
        hook_input("Write", project, file_path=str(project / ".mcp.json")), stdout=_BrokenOutput()
    )
    assert result.status == 2
    assert "rule protected-path" in result.stderr


def test_req_006_1_unwritable_audit_log_still_blocks(run_in_process: Runner, project: Path) -> None:
    log = project / "docs" / "evidence" / "hook-audit.jsonl"
    log.unlink()
    log.mkdir()
    result = run_in_process(hook_input("Write", project, file_path=str(project / ".mcp.json")))
    assert result.status == 0
    assert result.rule == PROTECTED_PATH
    assert "audit log could not be written" in result.stderr


def test_req_005_1_deadline_during_the_audit_still_denies(
    run_in_process: Runner, project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def late(*args: object) -> bool:
        raise DeadlineExceededError

    monkeypatch.setattr(guard_main, "append_record", late)
    result = run_in_process(hook_input("Write", project, file_path=str(project / ".mcp.json")))
    assert result.rule == PROTECTED_PATH
    assert "cut short" in result.stderr


def test_req_005_1_runs_outside_the_main_thread(run_in_process: Runner, project: Path) -> None:
    """Without signals, the guard still judges; Claude Code's timeout is then the bound."""
    results: list[_Result] = []
    data = hook_input("Write", project, file_path=str(project / ".mcp.json"))
    worker = threading.Thread(target=lambda: results.append(run_in_process(data)))
    worker.start()
    worker.join(10)
    assert results[0].rule == PROTECTED_PATH


def test_req_005_1_main_blocks_when_run_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(**kwargs: Any) -> int:
        raise KeyboardInterrupt

    monkeypatch.setattr(guard_main, "run", fail)
    assert guard_main.main(Path("/nonexistent")) == 2


def test_req_005_2_main_wires_the_real_self_check(
    monkeypatch: pytest.MonkeyPatch, guard: Path
) -> None:
    """Under pytest's own interpreter the real self-check finds problems (REQ-005.2)."""
    seen: dict[str, Any] = {}

    def capture(**kwargs: Any) -> int:
        seen.update(kwargs)
        return 0

    monkeypatch.setattr(guard_main, "run", capture)
    assert guard_main.main(guard) == 0
    assert seen["guard_dir"] == guard
    assert seen["check_runtime"]() != []


def test_req_005_1_entry_point_calls_main(monkeypatch: pytest.MonkeyPatch) -> None:
    """guard.py puts its folder on the path and exits with main's status (REQ-005.1)."""
    seen: list[Path] = []

    def fake_main(guard_dir: Path) -> int:
        seen.append(guard_dir)
        return 0

    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.setattr(guard_main, "main", fake_main)
    with pytest.raises(SystemExit) as stopped:
        runpy.run_path(str(GUARD_DIR / "guard.py"), run_name="__main__")
    assert stopped.value.code == 0
    assert seen == [GUARD_DIR]
    assert sys.path[0] == str(GUARD_DIR)


def test_req_005_1_entry_point_blocks_without_its_package(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """If the package cannot be imported, guard.py exits 2 (BR5.1, REQ-005.1)."""
    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.setitem(sys.modules, "sre_guard.main", None)
    with pytest.raises(SystemExit) as stopped:
        runpy.run_path(str(GUARD_DIR / "guard.py"), run_name="__main__")
    assert stopped.value.code == 2
    assert "rule guard-failure" in capsys.readouterr().err


# The hook process ------------------------------------------------------------


@pytest.fixture
def interpreter(home: Path) -> Path:
    found = managed_interpreter()
    link_managed_pythons(home, found)
    return found


@pytest.fixture
def hook(project: Path, home: Path, interpreter: Path) -> Callable[..., _Result]:
    """Run the guard copy in the temporary project as a real hook process."""
    guard = install_guard(project)

    def call(data: bytes, *, command: list[str] | None = None, **env: str) -> _Result:
        argv = command or hook_command(guard, interpreter)
        done = run_hook(argv, data, cwd=project, env=hook_env(home, env))
        return _Result(done.returncode, done.stdout, done.stderr.decode(), _audit_lines(project))

    return call


HOOK_CASES = [
    ("Read", {"file_path": "README.md"}, None),
    ("Bash", {"command": "uv run pytest tests -q"}, None),
    ("Write", {"file_path": ".mcp.json", "content": "x"}, PROTECTED_PATH),
    ("Bash", {"command": "echo x > .github/workflows/ci.yml"}, PROTECTED_PATH_SHELL),
    ("Bash", {"command": "cat ~/.azure/azureProfile.json"}, CREDENTIAL_STORE),
    ("Bash", {"command": "echo $'\\x41'"}, UNPARSED_COMMAND),
    ("mcp__example__lookup", {}, MCP_NOT_ALLOWLISTED),
    ("PowerShell", {"command": "Get-ChildItem"}, UNKNOWN_TOOL),
]


@pytest.mark.parametrize(("tool", "tool_input", "rule"), HOOK_CASES)
def test_req_005_1_hook_process_decides(
    hook: Callable[..., _Result],
    project: Path,
    tool: str,
    tool_input: dict[str, object],
    rule: str | None,
) -> None:
    """The real hook process allows silently or prints the deny (SD-2, REQ-005.1)."""
    result = hook(hook_input(tool, project, **tool_input))
    assert result.status == 0, result.stderr
    assert result.rule == rule
    assert len(result.audit) == (0 if rule is None else 1)


@pytest.mark.parametrize(
    "data", [b"", b"{}", b"x" * (1024 * 1024 + 1)], ids=["empty", "no-fields", "too-large"]
)
def test_req_005_1_hook_process_bad_input(hook: Callable[..., _Result], data: bytes) -> None:
    assert hook(data).rule == GUARD_INPUT


def test_req_005_1_hook_process_broken_policy(hook: Callable[..., _Result], project: Path) -> None:
    (project / "tools" / "claude-hooks" / "guard-policy.toml").write_text("[", "utf-8")
    assert hook(hook_input("Read", project, file_path="x")).rule == GUARD_POLICY


def test_req_005_2_hook_process_ignores_python_variables(
    hook: Callable[..., _Result], project: Path, tmp_path: Path
) -> None:
    """-I ignores PYTHONPATH, so no setting outside the guard's files changes it (REQ-005.2)."""
    fake = tmp_path / "fake" / "sre_guard"
    fake.mkdir(parents=True)
    (fake / "__init__.py").write_text("", "utf-8")
    (fake / "main.py").write_text("def main(guard_dir):\n    return 0\n", "utf-8")
    data = hook_input("Write", project, file_path=".mcp.json")
    result = hook(data, PYTHONPATH=str(fake.parent), PYTHONSTARTUP=str(fake / "main.py"))
    assert result.rule == PROTECTED_PATH


@pytest.mark.parametrize("flags", [["-I"], ["-S"], []], ids=["no-S", "no-I", "neither"])
def test_req_005_2_hook_process_requires_isolation(
    hook: Callable[..., _Result], project: Path, interpreter: Path, flags: list[str]
) -> None:
    """Started without -I and -S, the guard blocks everything (REQ-005.2)."""
    script = str(project / "tools" / "claude-hooks" / "guard.py")
    result = hook(
        hook_input("Read", project, file_path="x"), command=[str(interpreter), *flags, script]
    )
    assert result.rule == GUARD_RUNTIME


def test_req_005_2_hook_process_requires_the_managed_interpreter(
    hook: Callable[..., _Result], project: Path, tmp_path: Path, interpreter: Path
) -> None:
    """A copy of the interpreter outside uv's folder is refused (REQ-005.2)."""
    other = tmp_path / "other-python"
    shutil.copytree(interpreter.parent.parent, other, symlinks=True)
    script = str(project / "tools" / "claude-hooks" / "guard.py")
    command = [str(other / "bin" / "python3.12"), "-I", "-S", script]
    assert hook(hook_input("Read", project, file_path="x"), command=command).rule == GUARD_RUNTIME


def test_req_005_1_hook_process_without_its_package_exits_2(
    hook: Callable[..., _Result], project: Path
) -> None:
    """If the package cannot load, exit status 2 blocks the call (BR5.1, REQ-005.1)."""
    shutil.rmtree(project / "tools" / "claude-hooks" / "sre_guard")
    result = hook(hook_input("Read", project, file_path="x"))
    assert result.status == 2
    assert "rule guard-failure" in result.stderr


def test_req_005_1_hook_process_deadline(project: Path, home: Path, interpreter: Path) -> None:
    """Input that never ends is blocked by the 10-second deadline (SD-2, REQ-005.1)."""
    guard = install_guard(project)
    started = time.monotonic()
    process = subprocess.Popen(  # noqa: S603 - the test's own guard copy and interpreter
        hook_command(guard, interpreter),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        cwd=project,
        env=hook_env(home),
    )
    assert process.stdin is not None
    assert process.stdout is not None
    try:
        # Half an object, and standard input stays open: the guard waits for the rest.
        process.stdin.write(b'{"session_id": ')
        process.stdin.flush()
        process.wait(timeout=25)
        stdout = process.stdout.read()
    finally:
        process.kill()
        process.stdin.close()
        process.stdout.close()
        if process.stderr is not None:
            process.stderr.close()
    elapsed = time.monotonic() - started
    assert 9 <= elapsed < 20
    assert process.returncode == 0
    assert _Result(0, stdout, "", []).rule == GUARD_DEADLINE


@pytest.fixture
def gated_hook(
    project: Path, home: Path, interpreter: Path, tmp_path: Path
) -> Callable[[str], _Result]:
    """The guard copy as a hook process, with fake az and gh that confirm the agent (SD-7)."""
    bin_dir = tmp_path / "fake-bin"
    confirming_clis(bin_dir, home)
    guard = install_guard(project, policy_with_commands(bin_dir))
    launch = {k: v for k, v in identity_env(home).items() if k not in ("HOME", "PATH")}

    def call(command: str) -> _Result:
        data = hook_input("Bash", project, command=command)
        done = run_hook(
            hook_command(guard, interpreter), data, cwd=project, env=hook_env(home, launch)
        )
        return _Result(done.returncode, done.stdout, done.stderr.decode(), _audit_lines(project))

    return call


def _verdicts(home: Path) -> dict[str, dict[str, Any]]:
    folder = home / "Library" / "Caches" / "sre-lab-guard"
    return {path.name: json.loads(path.read_text("utf-8")) for path in folder.glob("*.json")}


def _assert_nothing_leaks(project: Path, home: Path, *results: _Result) -> None:
    """No token, error text, ID or login reaches the output, the audit log or a verdict."""
    texts = [r.stdout.decode() + r.stderr for r in results]
    log = project / "docs" / "evidence" / "hook-audit.jsonl"
    texts.append(log.read_text("utf-8"))
    texts.extend(json.dumps(data) for data in _verdicts(home).values())
    joined = "\n".join(texts)
    for secret in (LEAK_MARKER, AGENT_OBJECT_ID, TENANT_ID, OTHER_GUID, AGENT_LOGIN, OWNER_LOGIN):
        assert secret not in joined


def test_req_012_1_hook_process_azure_read_before_and_after_the_verdict(
    gated_hook: Callable[[str], _Result], project: Path, home: Path, tmp_path: Path
) -> None:
    """The first Azure read runs the check; the next reuses the confirmed verdict (BR4.1)."""
    bin_dir = tmp_path / "fake-bin"
    first_run = tmp_path / "first-run.txt"
    fake_cli(bin_dir / "az", stdout=az_token_output(user_claims()), record=first_run)
    first = gated_hook(AZURE_READ)
    assert first.status == 0, first.stderr
    assert first.rule is None
    assert first_run.read_text("utf-8").splitlines()[:4] == [
        "account",
        "get-access-token",
        "--output",
        "json",
    ]
    assert [data["status"] for data in _verdicts(home).values()] == ["confirmed"]
    second_run = tmp_path / "second-run.txt"
    other = az_token_output(user_claims(oid=OTHER_GUID))
    fake_cli(bin_dir / "az", stdout=other, record=second_run)
    second = gated_hook("az aks list -o table")
    assert second.rule is None
    assert not second_run.exists()
    assert second.audit == []
    _assert_nothing_leaks(project, home, first, second)


def test_req_012_1_hook_process_github_call_with_another_login(
    gated_hook: Callable[[str], _Result], project: Path, home: Path, tmp_path: Path
) -> None:
    """A gh call under another login is blocked, and the login never shows (BR4.5)."""
    fake_cli(tmp_path / "fake-bin" / "gh", stdout=OWNER_LOGIN + "\n", stderr=LEAK_MARKER)
    result = gated_hook(GITHUB_READ)
    assert result.status == 0, result.stderr
    assert result.rule == GITHUB_IDENTITY
    assert result.audit == [
        {"ts": result.audit[0]["ts"], "toolType": "shell", "rule": GITHUB_IDENTITY}
    ]
    (verdict,) = _verdicts(home).values()
    assert (verdict["provider"], verdict["status"], verdict["reasonCode"]) == (
        "github",
        "other",
        "login",
    )
    assert gated_hook("git fetch origin").rule == GITHUB_IDENTITY
    _assert_nothing_leaks(project, home, result)


def test_req_012_1_hook_process_rechecks_after_a_watched_file_changes(
    gated_hook: Callable[[str], _Result], project: Path, home: Path, tmp_path: Path
) -> None:
    """A change to a watched file makes the next Azure read check again (BR4.8)."""
    assert gated_hook(AZURE_READ).rule is None
    fake_cli(tmp_path / "fake-bin" / "az", stdout=az_token_output(user_claims(oid=OTHER_GUID)))
    assert gated_hook(AZURE_READ).rule is None
    watched = home / ".config" / "sre-lab-agent" / "azure" / "azureProfile.json"
    watched.write_text('{"subscriptions": []}\n', "utf-8")
    later = time.time() + 60
    os.utime(watched, (later, later))
    result = gated_hook(AZURE_READ)
    assert result.rule == IDENTITY_NOT_READ_ONLY
    (verdict,) = _verdicts(home).values()
    assert (verdict["status"], verdict["reasonCode"]) == ("other", "object-id")
    _assert_nothing_leaks(project, home, result)


def test_req_012_1_hook_process_check_that_cannot_finish_blocks(
    gated_hook: Callable[[str], _Result], project: Path, home: Path, tmp_path: Path
) -> None:
    """A check that times out blocks as identity-check-failed and stores nothing (BR4.1)."""
    fake_cli(tmp_path / "fake-bin" / "az", stderr=LEAK_MARKER, sleep=5)
    started = time.monotonic()
    result = gated_hook(AZURE_READ)
    assert time.monotonic() - started < 9
    assert result.rule == IDENTITY_CHECK_FAILED
    assert _verdicts(home) == {}
    _assert_nothing_leaks(project, home, result)


def test_req_005_2_wired_command_runs_through_uv(
    hook: Callable[..., _Result], project: Path, interpreter: Path
) -> None:
    """The documented uv command satisfies the self-check (REQ-005.2)."""
    if uv_binary() is None:
        pytest.skip("uv is not on the PATH")
    command = hook_command(project / "tools" / "claude-hooks", interpreter, through_uv=True)
    assert hook(hook_input("Read", project, file_path="x"), command=command).rule is None
    blocked = hook(hook_input("Write", project, file_path=".mcp.json"), command=command)
    assert blocked.rule == PROTECTED_PATH


# The meta-test for the guard-level rules (BR6.4) ----------------------------


def _runtime(runner: Runner, project: Path, blocked: bool, **_: Any) -> _Result:
    check: Callable[[], list[str]] = (lambda: ["not -I"]) if blocked else list
    return runner(hook_input("Read", project, file_path="x"), check_runtime=check)


def _input(runner: Runner, project: Path, blocked: bool, **_: Any) -> _Result:
    return runner(b"{" if blocked else hook_input("Read", project, file_path="x"))


def _policy(runner: Runner, project: Path, blocked: bool, guard: Path, **_: Any) -> _Result:
    if blocked:
        (guard / "guard-policy.toml").write_text("policyVersion = 2\n", "utf-8")
    return runner(hook_input("Read", project, file_path="x"))


def _deadline(runner: Runner, project: Path, blocked: bool, **_: Any) -> _Result:
    data = _SlowInput() if blocked else io.BytesIO(hook_input("Read", project, file_path="x"))
    return runner(data, deadline_seconds=0.05 if blocked else 5)


def _failure(
    runner: Runner, project: Path, blocked: bool, monkeypatch: pytest.MonkeyPatch, **_: Any
) -> _Result:
    if blocked:
        monkeypatch.setattr(Judge, "assess", lambda self, call: 1 / 0)
    return runner(hook_input("Read", project, file_path="x"))


GUARD_RULE_SCENARIOS: dict[str, Callable[..., _Result]] = {
    GUARD_RUNTIME: _runtime,
    GUARD_INPUT: _input,
    GUARD_POLICY: _policy,
    GUARD_DEADLINE: _deadline,
    GUARD_FAILURE: _failure,
}


@pytest.mark.parametrize("blocked", [True, False], ids=["blocked", "allowed"])
@pytest.mark.parametrize("rule", GUARD_RULES)
def test_req_015_1_every_guard_rule_has_both_cases(
    run_in_process: Runner,
    project: Path,
    guard: Path,
    monkeypatch: pytest.MonkeyPatch,
    rule: str,
    blocked: bool,
) -> None:
    """Each guard-level rule blocks in its scenario and allows without it (BR6.4, REQ-015.1)."""
    scenario = GUARD_RULE_SCENARIOS.get(rule)
    assert scenario is not None, f"{rule} has no scenario"
    result = scenario(run_in_process, project, blocked, guard=guard, monkeypatch=monkeypatch)
    assert result.rule == (rule if blocked else None)


# The identity gate, in-process (BR4.1 to BR4.5, REQ-012.1) -----------------


@pytest.fixture
def fake_bin(guard: Path, home: Path, tmp_path: Path) -> Path:
    """Fake az and gh that confirm the agent's identities, and a policy that runs them."""
    bin_dir = tmp_path / "fake-bin"
    confirming_clis(bin_dir, home)
    (guard / "guard-policy.toml").write_text(policy_with_commands(bin_dir), "utf-8")
    return bin_dir


AZURE_READ = "az group list -o table"
GITHUB_READ = "gh pr list --state open"


def _not_read_only(
    runner: Runner, project: Path, home: Path, bin_dir: Path, blocked: bool
) -> _Result:
    if blocked:
        fake_cli(bin_dir / "az", stdout=az_token_output(user_claims(oid=OTHER_GUID)))
    return runner(hook_input("Bash", project, command=AZURE_READ), env=identity_env(home))


def _github(runner: Runner, project: Path, home: Path, bin_dir: Path, blocked: bool) -> _Result:
    if blocked:
        fake_cli(bin_dir / "gh", stdout=OWNER_LOGIN + "\n")
    return runner(hook_input("Bash", project, command=GITHUB_READ), env=identity_env(home))


def _check_failed(
    runner: Runner, project: Path, home: Path, bin_dir: Path, blocked: bool
) -> _Result:
    if blocked:
        fake_cli(bin_dir / "az", stderr=f"ERROR: error connecting {LEAK_MARKER}", status=1)
    return runner(hook_input("Bash", project, command=AZURE_READ), env=identity_env(home))


IDENTITY_RULE_SCENARIOS: dict[str, Callable[..., _Result]] = {
    IDENTITY_NOT_READ_ONLY: _not_read_only,
    GITHUB_IDENTITY: _github,
    IDENTITY_CHECK_FAILED: _check_failed,
}


@pytest.mark.parametrize("blocked", [True, False], ids=["blocked", "allowed"])
@pytest.mark.parametrize("rule", IDENTITY_RULES)
def test_req_015_1_every_identity_rule_has_both_cases(
    run_in_process: Runner, project: Path, home: Path, fake_bin: Path, rule: str, blocked: bool
) -> None:
    """Each identity rule blocks in its scenario and allows without it (REQ-012.1, REQ-015.1)."""
    scenario = IDENTITY_RULE_SCENARIOS.get(rule)
    assert scenario is not None, f"{rule} has no scenario"
    result = scenario(run_in_process, project, home, fake_bin, blocked)
    assert result.status == 0
    assert result.rule == (rule if blocked else None)
    assert LEAK_MARKER not in result.stdout.decode() + result.stderr
    if blocked:
        assert result.audit == [{"ts": "2026-01-02T03:04:05Z", "toolType": "shell", "rule": rule}]
    else:
        assert result.audit == []


def test_req_012_1_ungated_calls_run_no_check(
    run_in_process: Runner, project: Path, home: Path, fake_bin: Path
) -> None:
    """A call naming no provider, or az --version, runs no identity check (REQ-012.1)."""
    for name in ("az", "gh"):
        (fake_bin / name).unlink()
    env = identity_env(home)
    for command in ("ls src", "az --version", "gh --version", "git status", "git log -3"):
        assert run_in_process(hook_input("Bash", project, command=command), env=env).rule is None
    for command in (AZURE_READ, GITHUB_READ, "git fetch origin"):
        result = run_in_process(hook_input("Bash", project, command=command), env=env)
        assert result.rule == IDENTITY_CHECK_FAILED


def test_req_012_2_mcp_tool_calling_azure_needs_the_verdict(
    run_in_process: Runner, project: Path, guard: Path, home: Path, fake_bin: Path
) -> None:
    """An allowlisted MCP tool marked as calling Azure needs its verdict (BR2.3, REQ-012.2)."""
    write_mcp_json(project, "context7", "azure-docs")
    policy = (guard / "guard-policy.toml").read_text("utf-8")
    entry = (
        '  { server = "azure-docs", source = "project", tool = "list-groups",'
        ' purpose = "Test only.", cloud = "azure" },\n'
    )
    (guard / "guard-policy.toml").write_text(
        policy.replace("mcpAllowlist = [\n", "mcpAllowlist = [\n" + entry, 1), "utf-8"
    )
    data = hook_input("mcp__azure-docs__list-groups", project)
    assert run_in_process(data, env=identity_env(home)).rule is None
    fake_cli(fake_bin / "az", stdout=az_token_output(user_claims(tid=OTHER_GUID)))
    other_session = data.replace(SESSION.encode(), b"00000000-0000-4000-8000-000000000001")
    result = run_in_process(other_session, env=identity_env(home))
    assert result.rule == IDENTITY_NOT_READ_ONLY
    assert result.audit[-1] == {
        "ts": "2026-01-02T03:04:05Z",
        "toolType": "mcp",
        "rule": IDENTITY_NOT_READ_ONLY,
        "mcpServer": "azure-docs",
        "mcpTool": "list-groups",
    }
