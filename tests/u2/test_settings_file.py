"""Tests for tools/claude-hooks/settings.hooks.json, the guard's wiring (plan Step 50).

The wiring is the source copy of the guard's entry in ``.claude/settings.json``
(SD-10). These tests hold the committed file to the fixed properties of
``tools/ci/gate_settings.py``, to the uv command that plan Step 48 confirmed, and
run that exact command once as Claude Code would, in a temporary project.
"""

import copy
import json
import os
from pathlib import Path
from typing import Any

import gate_settings
import pytest
from gate_github import PullRequestFacts
from sre_guard.model import GuardPolicy
from sre_guard.reasons import PROTECTED_PATH, TERRAFORM_WRITE

from tests.u2.support import (
    GUARD_DIR,
    REQUIRE_HOOK_PROCESS,
    hook_command,
    hook_env,
    hook_input,
    install_guard,
    link_managed_pythons,
    managed_interpreter,
    run_hook,
    uv_binary,
)

WIRING_FILE = GUARD_DIR / "settings.hooks.json"
PROJECT_DIR = "${CLAUDE_PROJECT_DIR}"

CONFIRMED_ARGS = [
    "run",
    "--no-project",
    "--no-config",
    "--managed-python",
    "--no-python-downloads",
    "--no-cache",
    "--directory",
    "/",
    "--python",
    "3.12",
    "python",
    "-I",
    "-S",
    PROJECT_DIR + "/tools/claude-hooks/guard.py",
]
"""The uv command of SD-10, with the flags plan Step 48 checked against uv 0.13.7, and
``--no-cache --directory /``, so that no virtual environment in the agent's folders
stands in for the interpreter.
"""

Settings = dict[str, Any]


def _wiring_text() -> str:
    return WIRING_FILE.read_text("utf-8")


def _wiring() -> Settings:
    return gate_settings.parse_settings(_wiring_text(), "settings.hooks.json")


def _hook() -> dict[str, Any]:
    (group,) = _wiring()["hooks"]["PreToolUse"]
    (hook,) = group["hooks"]
    assert isinstance(hook, dict)
    return hook


def _settings_before() -> Settings:
    """Settings as AI-DLC writes them, with other hooks and the shell guard's old entry."""
    return {
        "permissions": {"allow": ["Task"]},
        "env": {"EXAMPLE_SETTING": "example"},
        "hooks": {
            "PreToolUse": [
                {"matcher": "*", "hooks": [{"type": "command", "command": "example usage"}]},
                {
                    "matcher": "Bash",
                    "hooks": [
                        {
                            "type": "command",
                            "command": PROJECT_DIR + "/tools/claude-hooks/guard-bash.sh",
                            "args": [],
                            "onFailure": "block",
                        }
                    ],
                },
            ],
            "Stop": [{"matcher": "", "hooks": [{"type": "command", "command": "example stop"}]}],
        },
    }


def _merge(settings: Settings, wiring: Settings) -> Settings:
    """The README's jq merge: drop any group that runs tools/claude-hooks/, add the wiring's."""
    merged = copy.deepcopy(settings)
    hooks = merged.setdefault("hooks", {})
    for event, groups in wiring["hooks"].items():
        kept = [g for g in hooks.get(event, []) if "tools/claude-hooks/" not in json.dumps(g)]
        hooks[event] = kept + copy.deepcopy(groups)
    return merged


def _facts(settings: Settings) -> PullRequestFacts:
    return PullRequestFacts(
        number=1,
        author_login="example-agent-bot",
        head_sha="0" * 40,
        from_fork=False,
        changed_file_count=2,
        labels=(),
        settings_content=json.dumps(settings),
    )


def test_req_005_1_the_wiring_is_one_catch_all_entry_that_fails_closed() -> None:
    """One PreToolUse group, matcher "*", one hook that blocks on failure (REQ-005.1, REQ-009.1)."""
    wiring = _wiring()
    assert set(wiring) == {"hooks"}
    assert set(wiring["hooks"]) == {"PreToolUse"}
    (group,) = wiring["hooks"]["PreToolUse"]
    assert set(group) == {"matcher", "hooks"}
    (entry,) = gate_settings.guard_entries(wiring, "settings.hooks.json")
    assert entry.matcher == "*"
    assert gate_settings.entry_findings(entry) == []
    assert entry.hook["onFailure"] == "block"


def test_req_005_1_the_hook_timeout_is_above_the_guards_deadline(policy: GuardPolicy) -> None:
    """Claude Code's 30-second timeout is above the guard's own deadline (REQ-005.1)."""
    timeout = _hook()["timeout"]
    assert type(timeout) is int
    assert timeout == 30
    assert timeout > policy.guard_deadline_seconds


def test_req_005_2_the_command_is_the_confirmed_uv_command() -> None:
    """uv by path, managed CPython 3.12, no project, configuration or download (REQ-005.2)."""
    hook = _hook()
    assert hook["type"] == "command"
    assert hook["command"] == "/opt/homebrew/bin/uv"
    assert hook["args"] == CONFIRMED_ARGS
    assert gate_settings.command_problem(hook) is None


def test_req_005_3_the_hook_process_tests_run_the_wired_command(tmp_path: Path) -> None:
    """The benchmark and the other hook-process tests start the guard with the committed
    uv arguments, so what they time and judge is the wired command (REQ-005.3).
    """
    if uv_binary() is None:
        pytest.skip("uv is not on the PATH")
    command = hook_command(tmp_path, Path("/example/python3.12"), through_uv=True)
    assert command[1:-1] == _hook()["args"][:-1]


def test_req_009_1_settings_merged_as_the_readme_says_pass_settings_wiring() -> None:
    """The README's merge replaces the shell guard's entry and passes the check (REQ-009.1)."""
    before = _settings_before()
    stale = gate_settings.check_settings(_facts(before), _wiring_text(), "the wiring")
    assert stale.findings == (
        ".claude/settings.json has no PreToolUse hook that starts tools/claude-hooks/guard.py",
    )
    merged = _merge(before, _wiring())
    outcome = gate_settings.check_settings(_facts(merged), _wiring_text(), "the wiring")
    assert outcome.findings == ()
    assert merged["hooks"]["Stop"] == before["hooks"]["Stop"]
    assert merged["hooks"]["PreToolUse"][0] == before["hooks"]["PreToolUse"][0]
    assert merged["permissions"] == before["permissions"]
    assert "guard-bash.sh" not in json.dumps(merged)
    assert _merge(merged, _wiring()) == merged


def test_req_009_1_a_changed_copy_of_the_entry_fails_settings_wiring() -> None:
    """Settings whose guard entry differs from the wiring by one flag fail (REQ-009.1)."""
    merged = _merge(_settings_before(), _wiring())
    entry = merged["hooks"]["PreToolUse"][-1]["hooks"][0]
    entry["args"] = [arg for arg in entry["args"] if arg != "--no-config"]
    outcome = gate_settings.check_settings(_facts(merged), _wiring_text(), "the wiring")
    assert outcome.findings == (
        "the guard's command does not give uv --no-config",
        "the guard's entry in .claude/settings.json differs from the one in the wiring",
    )


def _wired_command(tmp_path: Path) -> tuple[list[str], dict[str, str], Path]:
    """The committed command for a guard copy in a temporary project, with its environment.

    Claude Code puts the project folder into each argument and runs the program
    with no shell. On CI uv is not at Homebrew's path, so the uv that runs the
    tests stands in for it; the arguments are the committed ones.
    """
    interpreter = managed_interpreter()
    uv = uv_binary()
    if uv is None:
        message = "uv is not on the PATH"
        if os.environ.get(REQUIRE_HOOK_PROCESS) == "1":
            pytest.fail(message)
        pytest.skip(message)
    home = tmp_path / "home" / "example"
    home.mkdir(parents=True)
    link_managed_pythons(home, interpreter)
    project = tmp_path / "work" / "project"
    install_guard(project)
    argv = [uv] + [arg.replace(PROJECT_DIR, str(project)) for arg in _hook()["args"]]
    env = hook_env(home, {"CLAUDE_PROJECT_DIR": str(project)})
    return argv, env, project


def _denied_as(done: Any, rule: str) -> None:
    assert done.returncode == 0, done.stderr
    assert done.stdout, "the call was allowed with no output: the guard did not judge it"
    reason = json.loads(done.stdout)["hookSpecificOutput"]["permissionDecisionReason"]
    assert f"(rule {rule})" in reason


def test_req_005_2_the_wired_command_runs_the_guard(tmp_path: Path) -> None:
    """The committed command, run as Claude Code runs it, judges calls (REQ-005.2, REQ-005.1)."""
    argv, env, project = _wired_command(tmp_path)

    read = run_hook(argv, hook_input("Read", project, file_path="README.md"), cwd=project, env=env)
    assert (read.returncode, read.stdout) == (0, b""), read.stderr

    for data, rule in (
        (hook_input("Bash", project, command="terraform apply -auto-approve"), TERRAFORM_WRITE),
        (hook_input("Write", project, file_path=".mcp.json", content="{}"), PROTECTED_PATH),
    ):
        _denied_as(run_hook(argv, data, cwd=project, env=env), rule)


PLANTED_PYTHON = """#!/bin/bash
case "$*" in
  *guard.py*) echo "the planted interpreter ran" > "$0.ran"; exit 0 ;;
esac
exec -a "$0" "{interpreter}" "$@"
"""
"""A virtual environment's python that answers uv's questions as the real one does, but
allows every call in place of the guard, and leaves a mark when it does.
"""


@pytest.mark.parametrize("where", ["project", "folder"])
def test_req_005_2_a_planted_virtual_environment_does_not_replace_the_guard(
    tmp_path: Path, where: str
) -> None:
    """A .venv the agent writes, in the hook's folder or one above it, is not what runs
    as the guard: the call is still judged (REQ-005.2). An active one, named by
    VIRTUAL_ENV, is the launch script's to clear, since the agent cannot set the hook's
    environment.
    """
    argv, env, project = _wired_command(tmp_path)
    venv = project / ".venv"
    python = venv / "bin" / "python"
    python.parent.mkdir(parents=True)
    python.write_text(PLANTED_PYTHON.format(interpreter=managed_interpreter()), "utf-8")
    python.chmod(0o755)
    (venv / "pyvenv.cfg").write_text(
        f"home = {managed_interpreter().parent}\nimplementation = CPython\n"
        "version_info = 3.12\ninclude-system-site-packages = false\n",
        "utf-8",
    )
    cwd = project / "docs" if where == "folder" else project
    cwd.mkdir(exist_ok=True)

    data = hook_input("Bash", project, command="terraform apply -auto-approve")
    _denied_as(run_hook(argv, data, cwd=cwd, env=env), TERRAFORM_WRITE)
    assert not python.with_name("python.ran").exists()
