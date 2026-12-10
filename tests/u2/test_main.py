"""Tests for the guard's sequence (SD-2, BR5.1, REQ-005.1, REQ-005.2, REQ-006.1).

The first half drives :func:`sre_guard.main.run` in-process, so each step and
each failure is measured. The second half runs the hook process for real: a
copy of ``guard.py``, the package and a policy in a temporary project, started
under uv-managed CPython 3.12 with ``-I -S`` and a temporary home.
"""

import io
import json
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
    GUARD_DEADLINE,
    GUARD_FAILURE,
    GUARD_INPUT,
    GUARD_POLICY,
    GUARD_RULES,
    GUARD_RUNTIME,
    MCP_NOT_ALLOWLISTED,
    PROTECTED_PATH,
    PROTECTED_PATH_SHELL,
    UNKNOWN_TOOL,
    UNPARSED_COMMAND,
)
from sre_guard.tools import Judge

from tests.u2.support import (
    GUARD_DIR,
    POLICY_FILE,
    hook_command,
    hook_env,
    hook_input,
    install_guard,
    link_managed_pythons,
    managed_interpreter,
    run_hook,
    uv_binary,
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

    monkeypatch.setattr(Judge, "judge", explode)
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
        monkeypatch.setattr(Judge, "judge", lambda self, call: 1 / 0)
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
