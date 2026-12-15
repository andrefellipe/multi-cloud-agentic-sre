"""Tests for tools/ci/gate_settings.py, the settings-wiring check (plan Step 31).

Each case starts from one valid wiring and changes one thing. The six fixtures
REQ-009.1 names come first: matcher missing, matcher narrowed, ``onFailure``
missing, timeout missing, guard command changed, and ``disableAllHooks`` set.
The wiring here is the shape SD-10 describes; the real one comes with the wiring
PR, which checks it against the same rules.
"""

import copy
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import gate_settings
import pytest
from gate_github import CheckStatus, GateError, PullRequestFacts

from tests.u2.gate_fakes import (
    AGENT,
    HEAD,
    INJECTION,
    LABEL,
    NUMBER,
    OWNER,
    FakeGitHub,
    environ,
    label_event,
)

GUARD_ARG = "${CLAUDE_PROJECT_DIR}/tools/claude-hooks/guard.py"
COMMAND = "/opt/homebrew/bin/uv"
ARGS = [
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
    GUARD_ARG,
]

Settings = dict[str, Any]


def wiring() -> Settings:
    """A wiring file that holds the guard's entry alone, as settings.hooks.json does."""
    hook = {
        "type": "command",
        "command": COMMAND,
        "args": list(ARGS),
        "onFailure": "block",
        "timeout": 30,
    }
    return {"hooks": {"PreToolUse": [{"matcher": "*", "hooks": [hook]}]}}


def committed() -> Settings:
    """A settings file with the guard's entry among other settings and other hooks."""
    settings = wiring()
    other = {"type": "command", "command": "aidlc", "args": ["hook", "audit"]}
    settings["hooks"]["PreToolUse"].append({"matcher": "Task|Agent", "hooks": [other]})
    settings["hooks"]["PostToolUse"] = [{"hooks": [other]}]
    settings["permissions"] = {"allow": ["WebSearch"]}
    return settings


def guard_group(settings: Settings) -> Settings:
    group: Settings = settings["hooks"]["PreToolUse"][0]
    return group


def guard_hook(settings: Settings) -> Settings:
    hook: Settings = guard_group(settings)["hooks"][0]
    return hook


@pytest.fixture
def base(tmp_path: Path) -> Path:
    """``main``'s checkout, with the wiring in its settings.hooks.json."""
    path = tmp_path / "checkout" / gate_settings.WIRING
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(wiring()), encoding="utf-8")
    return tmp_path / "checkout"


def pull(settings: Settings | str, own_wiring: Settings | str | None = None) -> FakeGitHub:
    """A pull request whose head commit holds ``settings``, and its own wiring if given."""
    contents = {gate_settings.SETTINGS: settings}
    if own_wiring is not None:
        contents[gate_settings.WIRING] = own_wiring
    texts = {
        name: value if isinstance(value, str) else json.dumps(value)
        for name, value in contents.items()
    }
    return FakeGitHub(contents=texts)


def judge(fake: FakeGitHub, root: Path) -> tuple[CheckStatus, str]:
    """Run the check against the fake, and return its status and its printed lines."""
    outcome = gate_settings.judge(environ(), fake, root)
    return outcome.status, "\n".join(outcome.lines())


def changed_settings(change: Callable[[Settings], object]) -> Settings:
    settings = committed()
    change(settings)
    return settings


def with_args(*args: str) -> Callable[[Settings], object]:
    return lambda settings: guard_hook(settings).update(args=list(args))


def test_the_committed_wiring_passes(base: Path) -> None:
    """REQ-009.1: settings that start the guard as main's wiring does pass, whatever else is in."""
    status, text = judge(pull(committed()), base)
    assert status is CheckStatus.PASS
    assert "the guard is wired as in main's tools/claude-hooks/settings.hooks.json" in text


@pytest.mark.parametrize(
    ("change", "says"),
    [
        (lambda s: guard_group(s).pop("matcher"), "not the catch-all"),
        (lambda s: guard_group(s).update(matcher="Bash"), "not the catch-all"),
        (lambda s: guard_hook(s).pop("onFailure"), "onFailure"),
        (lambda s: guard_hook(s).pop("timeout"), "timeout of 30"),
        (lambda s: guard_hook(s).update(command="/usr/local/bin/uv"), "differs from"),
        (lambda s: s.update(disableAllHooks=True), "sets disableAllHooks"),
    ],
    ids=[
        "matcher missing",
        "matcher narrowed",
        "onFailure missing",
        "timeout missing",
        "guard command changed",
        "disableAllHooks set",
    ],
)
def test_the_six_ways_to_unwire_the_guard_fail(
    change: Callable[[Settings], object], says: str, base: Path
) -> None:
    """REQ-009.1: one fixture for each way the requirement names."""
    status, text = judge(pull(changed_settings(change)), base)
    assert status is CheckStatus.FAIL
    assert says in text


@pytest.mark.parametrize(
    ("change", "says"),
    [
        (lambda s: s["hooks"]["PreToolUse"].pop(0), "no PreToolUse hook"),
        (lambda s: s.pop("hooks"), "no PreToolUse hook"),
        (
            lambda s: s["hooks"]["PreToolUse"].append(copy.deepcopy(guard_group(s))),
            "more than one PreToolUse hook",
        ),
        (lambda s: s["hooks"].update(PostToolUse=s["hooks"].pop("PreToolUse")), "no PreToolUse"),
        (lambda s: guard_group(s).update(matcher=""), "not the catch-all"),
        (lambda s: guard_group(s).update(matcher="Bash|Edit|Write|mcp__.*"), "not the catch-all"),
        (lambda s: guard_hook(s).update(onFailure="allow"), "onFailure"),
        (lambda s: guard_hook(s).update(timeout=5), "timeout of 30"),
        (lambda s: guard_hook(s).update(timeout="30"), "timeout of 30"),
        (lambda s: guard_hook(s).update({"async": True}), "a setting other than"),
        (lambda s: guard_hook(s).update({"if": "Bash(git *)"}), "a setting other than"),
        (lambda s: guard_hook(s).update(type="prompt"), "not a command hook"),
        (lambda s: s.update(disableAllHooks=False), "sets disableAllHooks"),
        (lambda s: s.update(allowManagedHooksOnly=True), "sets allowManagedHooksOnly"),
    ],
)
def test_other_ways_to_weaken_the_entry_fail(
    change: Callable[[Settings], object], says: str, base: Path
) -> None:
    """REQ-009.1: the entry keeps its place, its reach and its failure mode."""
    status, text = judge(pull(changed_settings(change)), base)
    assert status is CheckStatus.FAIL
    assert says in text


RUN = ["run", "--python", "3.12"]
CALL = ["python", "-I", "-S", GUARD_ARG]


@pytest.mark.parametrize(
    ("change", "says"),
    [
        (
            lambda s: guard_hook(s).update(command=" ".join([COMMAND, *ARGS]), args=None),
            "not a program with a list of arguments",
        ),
        (
            lambda s: guard_hook(s).update(command=" ".join([COMMAND, *ARGS]), args=[]),
            "does not start uv",
        ),
        (lambda s: guard_hook(s).update(command="uv"), "does not start uv"),
        (lambda s: guard_hook(s).update(command="/opt/example/not-uv"), "does not start uv"),
        (lambda s: guard_hook(s).update(command="/opt/../tmp/uv"), "does not start uv"),
        (
            lambda s: guard_hook(s).update(command="/${CLAUDE_PROJECT_DIR}/bin/uv"),
            "does not start uv",
        ),
        (lambda s: guard_hook(s).update(args=[*ARGS[:-1], 1, GUARD_ARG]), "not text"),
        (with_args("run", *CALL), "does not name CPython 3.12"),
        (with_args("run", "--python", "3.13", *CALL), "does not name CPython 3.12"),
        (with_args("run", "--python", "pypy3.12", *CALL), "does not name CPython 3.12"),
        (with_args("run", "--python", "/opt/x/python3.12", *CALL), "does not name CPython 3.12"),
        (with_args(*RUN, "--python", "3.12", *CALL), "does not name CPython 3.12"),
        (with_args("run", "--python", *CALL), "does not name CPython 3.12"),
        (with_args(*RUN, "--with", "example", *CALL), "other than a plain flag"),
        (with_args(*RUN, "--env-file=.env", *CALL), "other than a plain flag"),
        (with_args(*RUN, "bin/wrapper", *CALL), "other than a plain flag"),
        (with_args(*RUN, "python", "-S", GUARD_ARG), "with python -I -S"),
        (with_args(*RUN, "python", "-I", GUARD_ARG), "with python -I -S"),
        (with_args(*RUN, *CALL, "--extra"), "with python -I -S"),
        (with_args(*RUN, *CALL[:-1], "bin/wrapper.py", GUARD_ARG), "with python -I -S"),
        (with_args(*RUN, *CALL[:-1], "tools/claude-hooks/guard.py"), "with python -I -S"),
        (with_args("tool", *RUN, *CALL), "with python -I -S"),
        (with_args(*CALL), "with python -I -S"),
    ],
)
def test_a_command_that_starts_the_guard_another_way_fails(
    change: Callable[[Settings], object], says: str, base: Path
) -> None:
    """REQ-009.1: uv by its absolute path, CPython 3.12, and guard.py in isolated mode.

    The finding is the rule's own, and the wiring on main differs as well, so a change
    that slips past the rule still fails until the owner labels it.
    """
    status, text = judge(pull(changed_settings(change)), base)
    assert status is CheckStatus.FAIL
    assert says in text
    assert "differs from the one in main's" in text


HARDENED = [
    "--no-project",
    "--no-config",
    "--managed-python",
    "--no-python-downloads",
    "--no-cache",
]
"""The flags every accepted command gives uv, besides --directory / and --python."""


@pytest.mark.parametrize(
    "interpreter", ["3.12", "3.12.11", "cpython3.12", "cpython-3.12", "cpython@3.12"]
)
@pytest.mark.parametrize("joined", [True, False])
def test_the_spellings_uv_has_for_cpython_312(interpreter: str, joined: bool) -> None:
    """REQ-009.1: each way to write the interpreter, in one argument or two."""
    flags = [f"--python={interpreter}"] if joined else ["-p", interpreter]
    hook = {"command": COMMAND, "args": ["run", *HARDENED, "--directory", "/", *flags, *CALL]}
    assert gate_settings.command_problem(hook) is None


@pytest.mark.parametrize("directory", [["--directory", "/"], ["--directory=/"]])
def test_the_hardened_flags_pass_in_any_order(directory: list[str]) -> None:
    """REQ-005.2: --directory / in either spelling, with the flags in another order."""
    flags = [*reversed(HARDENED), "-p", "3.12", *directory, "--quiet"]
    hook = {"command": COMMAND, "args": ["run", *flags, *CALL]}
    assert gate_settings.command_problem(hook) is None


DIRECTORY = ["--directory", "/"]


@pytest.mark.parametrize(
    ("args", "says"),
    [
        *[
            (
                ["run", *[f for f in HARDENED if f != gone], *DIRECTORY, *RUN[1:], *CALL],
                f"does not give uv {gone}",
            )
            for gone in HARDENED
        ],
        (["run", *HARDENED, *RUN[1:], *CALL], "does not run uv from / with --directory"),
        (
            ["run", *HARDENED, "--directory", "/opt/example", *RUN[1:], *CALL],
            "does not run uv from / with --directory",
        ),
        (
            ["run", *HARDENED, "--directory=.", *RUN[1:], *CALL],
            "does not run uv from / with --directory",
        ),
        (
            ["run", *HARDENED, *DIRECTORY, "--directory", "/opt/example", *RUN[1:], *CALL],
            "does not run uv from / with --directory",
        ),
        (["run", *HARDENED, *RUN[1:], "--directory", *CALL], "does not run uv from /"),
        (["run", *RUN[1:], *CALL], "does not run uv from / with --directory"),
        (
            ["run", *DIRECTORY, *RUN[1:], *CALL],
            "does not give uv --no-project, --no-config, --managed-python, "
            "--no-python-downloads, --no-cache",
        ),
    ],
)
def test_req_005_2_a_command_without_the_hardened_flags_fails(args: list[str], says: str) -> None:
    """REQ-005.2: uv runs from / with no cache, project, configuration or download, so a
    virtual environment in the agent's folders never stands in for the interpreter.
    """
    problem = gate_settings.command_problem({"command": COMMAND, "args": args})
    assert problem is not None
    assert says in problem


@pytest.mark.parametrize("gone", [*HARDENED, "--directory"])
def test_req_005_2_settings_without_a_hardened_flag_fail_the_check(gone: str, base: Path) -> None:
    """REQ-005.2, REQ-009.1: settings that drop one hardened flag fail settings-wiring."""

    def drop(settings: Settings) -> None:
        args = guard_hook(settings)["args"]
        at = args.index(gone)
        del args[at : at + (2 if gone == "--directory" else 1)]

    status, text = judge(pull(changed_settings(drop)), base)
    assert status is CheckStatus.FAIL
    assert "does not give uv" in text or "does not run uv from /" in text
    assert "differs from the one in main's" in text


# The owner's label ---------------------------------------------------------------


def moved_uv() -> tuple[Settings, Settings]:
    """Settings and wiring that both start uv from another folder."""
    settings, own = committed(), wiring()
    for each in (settings, own):
        guard_hook(each)["command"] = "/usr/local/bin/uv"
    return settings, own


def test_a_labelled_wiring_change_passes_against_its_own_copy(base: Path) -> None:
    """REQ-009.1: with the owner's label, both files change in one pull request (BR6.3)."""
    fake = pull(*moved_uv())
    fake.labels, fake.timeline = [LABEL], [label_event(OWNER)]
    status, text = judge(fake, base)
    assert status is CheckStatus.PASS
    assert "the pull request's tools/claude-hooks/settings.hooks.json" in text


@pytest.mark.parametrize("events", [[], [label_event(AGENT)]], ids=["no label", "agent's label"])
def test_the_same_change_without_the_owners_label_fails(
    events: list[dict[str, Any]], base: Path
) -> None:
    """REQ-009.1: otherwise the settings must equal main's wiring."""
    fake = pull(*moved_uv())
    fake.labels, fake.timeline = [LABEL] if events else [], events
    status, text = judge(fake, base)
    assert status is CheckStatus.FAIL
    assert "differs from the one in main's" in text


def test_a_labelled_change_to_one_file_only_fails(base: Path) -> None:
    """REQ-009.1: the label does not let the settings and their source copy part."""
    fake = pull(moved_uv()[0], wiring())
    fake.labels, fake.timeline = [LABEL], [label_event(OWNER)]
    assert judge(fake, base)[0] is CheckStatus.FAIL


def test_the_label_does_not_excuse_the_fixed_rules(base: Path) -> None:
    """REQ-009.1: the rules in the gate's own code hold with the owner's label too."""
    settings, own = committed(), wiring()
    for each in (settings, own):
        guard_group(each)["matcher"] = "Bash"
    fake = pull(settings, own)
    fake.labels, fake.timeline = [LABEL], [label_event(OWNER)]
    status, text = judge(fake, base)
    assert status is CheckStatus.FAIL
    assert "not the catch-all" in text


# Failing closed ------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "{",
        "",
        "[]",
        "null",
        '{"hooks": []}',
        '{"hooks": {"PreToolUse": {}}}',
        '{"hooks": {"PreToolUse": ["x"]}}',
        '{"hooks": {"PreToolUse": [{"matcher": "*"}]}}',
        '{"hooks": {"PreToolUse": [{"hooks": ["x"]}]}}',
        "[" * 200_000,
        "// a comment\n{}",
        json.dumps(committed())[:-1] + ', "disableAllHooks": true, "disableAllHooks": true}',
    ],
)
def test_settings_that_cannot_be_parsed_stop_the_check(text: str, base: Path) -> None:
    """REQ-009.1: settings in another shape, or with a key given twice, are not judged."""
    with pytest.raises(GateError, match=r"\.claude/settings\.json"):
        gate_settings.judge(environ(), pull(text), base)


def test_a_missing_file_stops_the_check(base: Path) -> None:
    """REQ-009.1: no settings at the head commit, or no wiring to compare with, is no pass."""
    with pytest.raises(GateError, match="status 404"):
        gate_settings.judge(environ(), FakeGitHub(), base)
    labelled = pull(committed())
    labelled.labels, labelled.timeline = [LABEL], [label_event(OWNER)]
    with pytest.raises(GateError, match="status 404"):
        gate_settings.judge(environ(), labelled, base)
    (base / gate_settings.WIRING).unlink()
    with pytest.raises(GateError, match=r"main's .* cannot be read"):
        gate_settings.judge(environ(), pull(committed()), base)


def test_a_wiring_that_does_not_start_the_guard_is_nothing_to_compare_with(base: Path) -> None:
    """REQ-009.1: while main's copy still wires another guard, no settings file passes."""
    (base / gate_settings.WIRING).write_text('{"hooks": {"PreToolUse": []}}', encoding="utf-8")
    status, text = judge(pull(committed()), base)
    assert status is CheckStatus.FAIL
    assert "main's tools/claude-hooks/settings.hooks.json does not hold one PreToolUse" in text


def test_label_events_that_cannot_be_read_stop_the_check(base: Path) -> None:
    """REQ-009.1: without the events the gate cannot tell which wiring to compare with."""
    fake = pull(committed())
    fake.faults[f"issues/{NUMBER}/timeline"] = 503
    with pytest.raises(GateError, match="status 503"):
        gate_settings.judge(environ(), fake, base)


def test_settings_that_were_not_read_are_not_judged() -> None:
    """REQ-009.1: a file that was not read is not an empty file."""
    facts = PullRequestFacts(NUMBER, AGENT, HEAD, False, 0, ())
    with pytest.raises(GateError, match="was not read"):
        gate_settings.check_settings(facts, json.dumps(wiring()), "main's wiring")


# The script ----------------------------------------------------------------------


def test_the_shell_guards_wiring_does_not_pass(base: Path) -> None:
    """REQ-009.1: settings that still start Phase 0's shell guard are refused, as on main today."""
    shell_guard = {
        "type": "command",
        "command": "${CLAUDE_PROJECT_DIR}/tools/claude-hooks/guard-bash.sh",
        "args": [],
        "onFailure": "block",
    }
    old = {"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [shell_guard]}]}}
    (base / gate_settings.WIRING).write_text(json.dumps(old), encoding="utf-8")
    status, text = judge(pull(old), base)
    assert status is CheckStatus.FAIL
    assert "no PreToolUse hook that starts tools/claude-hooks/guard.py" in text


@pytest.mark.parametrize(
    ("settings", "status"),
    [
        (committed(), 0),
        ({"hooks": {"PreToolUse": []}, INJECTION: INJECTION}, 1),
        (changed_settings(lambda s: guard_hook(s).update(command=INJECTION, matcher=INJECTION)), 1),
        (INJECTION, 2),
    ],
    ids=["pass", "finding", "hostile command", "not JSON"],
)
def test_main_reports_without_any_text_of_the_pull_request(
    settings: Settings | str,
    status: int,
    base: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """REQ-008.1, REQ-009.1: the exit status decides the job, and no workflow command gets out."""
    for name, value in environ().items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(gate_settings, "default_opener", lambda: pull(settings))
    monkeypatch.setattr(gate_settings, "ROOT", base)
    assert gate_settings.main() == status
    captured = capsys.readouterr()
    assert captured.err == ""
    assert "::" not in captured.out
    assert "##[" not in captured.out
    assert all(line.startswith("settings-wiring: ") for line in captured.out.splitlines())
