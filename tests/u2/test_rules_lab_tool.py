"""Tests for the lab tool's allow-list rule, lab-tool-write (u3's LSD-5, BR8.2, REQ-011.4).

The guard lets the coding agent run u3's lab tool, ``tools/lab/labctl.py`` and its package
``sre_lab``, with ``status`` or its help first, and with nothing else. Each writing command
(``rebuild`` and its resume mode, ``start``, ``keep``, ``teardown`` and ``full-teardown``) has a
blocked case in every form the tool can be run in, wrappers and ``uv run`` with its own flags
among them; an unknown command, a flag before the command and no command are blocked;
``status`` and the help pass in every form; and a path another program only reads passes
(REQ-015.1). The cases live here, beside the guard's other rule cases, so that the
``guard-tests`` job runs them and the rule-coverage meta-test counts the rule.

The commands are test data: nothing runs them. The tool itself comes with a later pull
request, so each test project gets empty files where it will be.
"""

import copy
import dataclasses
import io
import json
import tomllib
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from sre_guard import launchers
from sre_guard.commands import UnreadableError, command_of
from sre_guard.launchers import Launch, LaunchKind, final_launches
from sre_guard.main import run
from sre_guard.model import CommandAllowList, CommandSegment, ExpandedWord, GuardPolicy, Outcome
from sre_guard.policy import PolicyError, parse_policy
from sre_guard.reasons import LAB_TOOL_WRITE, UNPARSED_COMMAND, reason
from sre_guard.rules_allowlists import AllowListRules, AllowListTool
from sre_guard.tools import Judge

from tests.u2.support import POLICY_FILE, bash, hook_input, judge_for, make_tree, word

LAB_FILES = (
    "tools/lab/labctl.py",
    "tools/lab/sre_lab/__init__.py",
    "tools/lab/sre_lab/__main__.py",
    "tools/lab/configure_rancher_azure.py",
    "tools/lab/replay_dead_letters.py",
    "tests/u3/test_labctl.py",
)
"""Where the tool and its neighbours are, so the analyser can follow a cd into them."""

WRITING_COMMANDS = ["rebuild", "rebuild --resume", "start", "keep", "teardown", "full-teardown"]
"""The lab tool's writing commands (BR8.2, BR8.6, REQ-011.4)."""

OPEN_COMMANDS = ["status", "-h", "--help", "status --help"]
"""What the coding agent may run: status and the help; only the first word decides."""

FORMS = {
    "script": "tools/lab/labctl.py {words}",
    "script ./": "./tools/lab/labctl.py {words}",
    "script in its folder": "cd tools/lab && ./labctl.py {words}",
    "script absolute": "{project}/tools/lab/labctl.py {words}",
    "script in another case": "Tools/Lab/LabCtl.PY {words}",
    "python": "python tools/lab/labctl.py {words}",
    "python3": "python3 tools/lab/labctl.py {words}",
    "python3.12": "python3.12 tools/lab/labctl.py {words}",
    "python3 -u -B": "python3 -u -B tools/lab/labctl.py {words}",
    "python3 -uB -W": "python3 -uB -W ignore tools/lab/labctl.py {words}",
    "python3 by path -X --": "/usr/bin/python3 -X dev -- tools/lab/labctl.py {words}",
    "python3 the package's folder": "python3 tools/lab/sre_lab {words}",
    "python3 a file in the package's folder": "cd tools/lab/sre_lab && python3 __main__.py {words}",
    "python3 -m": "python3 -m sre_lab {words}",
    "python -m": "python -m sre_lab {words}",
    "python3.12 -B -m": "python3.12 -B -m sre_lab {words}",
    "python3 -m stuck on": "python3 -msre_lab {words}",
    "python3 -m dotted": "python3 -m tools.lab.labctl {words}",
    "bare name": "labctl {words}",
    "bash runs the script": "bash tools/lab/labctl.py {words}",
    "env": "env LAB_EXAMPLE=1 tools/lab/labctl.py {words}",
    "timeout": "timeout 600 python3 tools/lab/labctl.py {words}",
    "nice": "nice -n 5 labctl {words}",
    "bash -c": "bash -c 'tools/lab/labctl.py {words}'",
    "sh -c with cd": "sh -c 'cd tools/lab && python3 labctl.py {words}'",
    "uv run": "uv run tools/lab/labctl.py {words}",
    "uv run python3": "uv run python3 tools/lab/labctl.py {words}",
    "uv run --directory": "uv run --directory tools/lab labctl.py {words}",
    "uv run --project --with --frozen --no-sync": (
        "uv run --project . --with pyyaml --frozen --no-sync tools/lab/labctl.py {words}"
    ),
    "uv run -q --locked --": "uv run -q --locked -- python -u tools/lab/labctl.py {words}",
    "uv run -m": "uv run -m sre_lab {words}",
    "uv run --module": "uv run --module sre_lab {words}",
    "uv run --script": "uv run --script tools/lab/labctl.py {words}",
    "uv with a global flag": "uv --directory . run labctl {words}",
    "uv run --with-editable --extra": "uv run --with-editable . --extra dev labctl {words}",
    "uv by path -p": "/opt/homebrew/bin/uv run -p 3.12 tools/lab/labctl.py {words}",
    "env then uv run": "env LAB_EXAMPLE=1 uv run --frozen tools/lab/labctl.py {words}",
    "bash -c then uv run": "bash -c 'uv run --no-sync python3 -m sre_lab {words}'",
    "uvx --from": "uvx --from tools/lab labctl {words}",
    "uv tool run @version": "uv tool run labctl@0.1 {words}",
    "python3 -m uv run": "python3 -m uv run labctl {words}",
}
"""Every form the tool can be run in: by its script at any path, directly or through a
Python, by its module, by its bare name, through the analyser's wrappers, and through
``uv run`` and ``uvx`` with their own flags (LSD-5)."""

OTHER_BLOCKED = [
    # A command not on the list, compared exactly.
    "tools/lab/labctl.py destroy",
    "tools/lab/labctl.py Status",
    "tools/lab/labctl.py statuses",
    "python3 -m sre_lab plan",
    "uv run labctl stop",
    "labctl help",
    "labctl --help=status",
    "labctl ''",
    "labctl {start,keep}",
    # No command.
    "tools/lab/labctl.py",
    "python3 -m sre_lab",
    "uv run --frozen labctl",
    "bash -c labctl",
    "labctl > build/out.txt",
    # A flag before the command.
    "tools/lab/labctl.py --verbose status",
    "python3 -m sre_lab -v status",
    "labctl -- status",
    "uv run tools/lab/labctl.py --settings build/x.json status",
    "labctl --settings=$LAB_SETTINGS status",
    # Every reading of a flag uv does not list: here it takes the next word as its value.
    "uv run --example-flag x labctl teardown",
    "uv run -Z x labctl teardown",
    "uv run --with=$LAB_PACKAGE labctl teardown",
    "uv run -wpyyaml -qm sre_lab teardown",
    "uv tool run -c build/constraints.txt labctl teardown",
    "uv tool uvx labctl teardown",
    "uv run --python=3.12 python3 --check-hash-based-pycs always tools/lab/labctl.py keep",
    "python3 -E -s -I --version tools/lab/labctl.py start",
    "uv run uv run uv run uv run uv run labctl teardown",
]
"""Commands the list does not hold: blocked by lab-tool-write."""

SEARCHED_BLOCKED = [
    "python3 -c \"import subprocess; subprocess.run(['tools/lab/labctl.py', 'teardown'])\"",
    "python3 -c 'import sys, subprocess; subprocess.run(sys.argv[1:])' labctl keep",
    "python3 -Bc 'import sre_lab.cli'",
    "python3 - <<'EOF'\nimport subprocess\nsubprocess.run(['labctl', 'keep'])\nEOF",
    "python3 <<< 'import os; os.system(\"labctl start\")'",
    "uv run python - <<'EOF'\nfrom sre_lab import cli\nEOF",
    "uv run - <<'EOF'\nimport sre_lab\nEOF",
    "python3 -m pdb tools/lab/labctl.py teardown",
    "python3 -m cProfile -m sre_lab rebuild",
    "python3 -m trace --count tools/lab/labctl.py start",
    "uv run coverage run tools/lab/labctl.py keep",
    "coverage run -m sre_lab full-teardown",
    "uv run bash -c 'tools/lab/labctl.py teardown'",
    "uv run env LAB_EXAMPLE=1 labctl teardown",
    "uv run timeout 60 python3 -m sre_lab start",
    # The search reads words, not what they mean: a mention counts, and status too.
    "python3 -c \"print('labctl')\"",
    "uv run python -m pdb -m sre_lab status",
]
"""Programs that run Python named in their words, searched for the tool's names: the
stricter reading of LSD-5. Each is blocked by lab-tool-write."""

NOT_RUN = [
    "cat tools/lab/labctl.py",
    "grep -n teardown tools/lab/labctl.py",
    "git diff -- tools/lab/labctl.py",
    "git log --oneline -- tools/lab/labctl.py tools/lab/sre_lab",
    "ls tools/lab",
    "ls -la tools/lab/sre_lab",
    "sed -n 1,40p tools/lab/sre_lab/__main__.py",
    "wc -l tools/lab/labctl.py tools/lab/sre_lab/__init__.py",
    "/usr/bin/wc -l tools/lab/labctl.py",
    "echo labctl teardown",
    "uv run pytest tests/u3 -k labctl -q",
    "uv run pytest tests/u3/test_labctl.py -q",
    "uv run python -m pytest tests/u3 -k 'labctl and teardown' -q",
    "uv run ruff check tools/lab",
    "uv run ruff format --check tools/lab/labctl.py",
    "uv run mypy tools/lab",
    "bash -c 'uv run pytest tests/u3 -k labctl -q'",
    "env LAB_EXAMPLE=1 uv run pytest tests/u3 -k labctl",
    "python3 -m py_compile tools/lab/labctl.py",
    "uvx ruff check tools/lab",
    "find tools/lab -name '*.py' -exec wc -l {} +",
    "echo tools/lab/labctl.py | xargs wc -l",
    "cd tools/lab/sre_lab && ls && ruff check .",
    "cd tools/lab/sre_lab && python3 -m pytest ../../../tests/u3 -q",
    # The folder's other scripts are not the tool.
    "python3 tools/lab/configure_rancher_azure.py --help",
    "uv run python tools/lab/replay_dead_letters.py --help",
    "uv run python -m tools.lab.rancher_host --help",
    # Python and launchers that do not run the tool.
    "python3 -c 'print(1 + 1)'",
    "uv run python - <<'EOF'\nprint('lab')\nEOF",
    "python3",
    "python3 -c",
    "python3 {project}",
    "uv run bash -c 'pytest -q tests/u3'",
    "uv run --with labctl-docs python -c 'import json'",
    "uv run --with $LAB_PACKAGE pytest -q",
    "uv run uv run uv run uv run labctl status",
    "uv sync --frozen",
    "uv pip list",
    "uv tool list",
    "uv run",
    "uv --version",
]
"""Commands that name the tool without running it, or run Python that is not the tool."""

UNREADABLE = [
    "tools/lab/labctl.py $LAB_COMMAND",
    'python3 -m sre_lab "$(cat build/next-command)"',
    "uv run $LAB_TOOL status",
    "uv run $LAB_FLAG labctl status",
    'python3 "$PYTHONFLAGS" tools/lab/labctl.py status',
    "uv $UV_COMMAND tools/lab/labctl.py teardown",
    "uv tool $UV_COMMAND labctl status",
    "echo teardown | xargs tools/lab/labctl.py",
    "echo tools/lab/labctl.py | xargs python3",
    "echo sre_lab | xargs python3 -m",
    "echo x | xargs uv run",
    "echo x | xargs uv run --",
    "echo x | xargs uv run --directory",
    "find tools/lab -name labctl.py -exec python3 {} teardown ';'",
    "find tools/lab -name labctl.py -exec {} status ';'",
    "find tools/lab -name '*.py' -exec python3 -c 'print(1)' {} ';'",
    'uv run python -c "$LAB_CODE"',
    'uv run bash -c "$LAB_LINE"',
    'cd "$LAB_DIR" && python3 __main__.py status',
    "uv run " + " ".join(f"--example-{index}" for index in range(70)) + " labctl status",
    "uv run uv run uv run uv run uv run uv run labctl status",
]
"""Commands whose tool, first word or code the guard cannot know before they run."""

FIXED_TIME = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)


@pytest.fixture
def lab(project: Path) -> Path:
    """The temporary project, with empty files where the lab tool and its neighbours go."""
    return make_tree(project, LAB_FILES)


def _command(template: str, project: Path, words: str = "") -> str:
    return template.replace("{words}", words).replace("{project}", str(project))


def _id(case: tuple[str, str]) -> str:
    return " | ".join(case).replace("\n", "\\n")


@pytest.mark.parametrize(
    "case", [(form, words) for form in FORMS for words in WRITING_COMMANDS], ids=_id
)
def test_req_011_4_each_writing_command_is_blocked_in_every_form(
    judge: Judge, lab: Path, case: tuple[str, str]
) -> None:
    """One blocked case per writing command and per form (LSD-5, REQ-011.4, REQ-015.1)."""
    form, words = case
    command = _command(FORMS[form], lab, words)
    decision = judge.judge(bash(command, lab))
    assert decision.outcome is Outcome.BLOCK, command
    assert decision.rule == LAB_TOOL_WRITE, command


@pytest.mark.parametrize(
    "case", [(form, words) for form in FORMS for words in OPEN_COMMANDS], ids=_id
)
def test_req_011_4_status_and_help_pass_in_every_form(
    judge: Judge, lab: Path, case: tuple[str, str]
) -> None:
    """status, -h and --help stay open to the agent in every form (BR8.2, REQ-011.4)."""
    form, words = case
    command = _command(FORMS[form], lab, words)
    decision = judge.judge(bash(command, lab))
    assert decision.outcome is Outcome.ALLOW, (command, decision.rule)


@pytest.mark.parametrize("command", OTHER_BLOCKED + SEARCHED_BLOCKED, ids=repr)
def test_req_011_4_anything_but_the_list_is_blocked(judge: Judge, lab: Path, command: str) -> None:
    """An unknown command, a flag first or no command is blocked, a later command
    included, and so is the tool named in Python that a program runs (LSD-5, REQ-011.4)."""
    decision = judge.judge(bash(_command(command, lab), lab))
    assert decision.outcome is Outcome.BLOCK, command
    assert decision.rule == LAB_TOOL_WRITE, command


@pytest.mark.parametrize("command", NOT_RUN, ids=repr)
def test_req_011_4_a_path_another_program_reads_passes(
    judge: Judge, lab: Path, command: str
) -> None:
    """The rule fires only when the tool is what runs, not when its path is another
    program's argument (LSD-5, REQ-011.4)."""
    decision = judge.judge(bash(_command(command, lab), lab))
    assert decision.outcome is Outcome.ALLOW, (command, decision.rule)


@pytest.mark.parametrize("command", UNREADABLE, ids=repr)
def test_req_011_4_a_word_the_guard_cannot_know_is_unparsed(
    judge: Judge, lab: Path, command: str
) -> None:
    """A tool, first word or code known only at run time blocks as unparsed-command (BR5.2,
    REQ-011.4)."""
    decision = judge.judge(bash(_command(command, lab), lab))
    assert decision.outcome is Outcome.BLOCK, command
    assert decision.rule == UNPARSED_COMMAND, command


def test_req_011_4_the_reason_says_only_status_is_open(judge: Judge, lab: Path) -> None:
    """The reason names the rule, says that only status and the help are open to the agent,
    and repeats nothing of the command (BR5.4, REQ-011.4)."""
    decision = judge.judge(bash("python3 tools/lab/labctl.py full-teardown --yes", lab))
    assert decision.rule == LAB_TOOL_WRITE
    assert decision.reason == reason(LAB_TOOL_WRITE)
    text = decision.reason
    assert text.startswith("Blocked by the coding agent's guard (rule lab-tool-write). ")
    assert "Only the lab tool's status and its help are open to the coding agent." in text
    assert "ask the human to run the command from their own terminal" in text
    for part in ("full-teardown", "--yes", "labctl", "tools/lab", "python3"):
        assert part not in text


def test_req_011_4_req_006_1_a_block_is_audited_without_the_command(lab: Path, home: Path) -> None:
    """The hook denies the call and appends one audit line with the rule and no command
    words (REQ-006.1, REQ-011.4)."""
    folder = lab / "tools" / "claude-hooks"
    (folder / "guard-policy.toml").write_text(POLICY_FILE.read_text("utf-8"), "utf-8")
    stdout = io.BytesIO()
    data = hook_input("Bash", lab, command="python3 tools/lab/labctl.py teardown")
    status = run(
        guard_dir=folder,
        stdin=io.BytesIO(data),
        stdout=stdout,
        stderr=io.StringIO(),
        home=str(home),
        env={"HOME": str(home), "PATH": "/usr/bin:/bin"},
        check_runtime=list,
        now=lambda: FIXED_TIME,
    )
    assert status == 0
    output = json.loads(stdout.getvalue())["hookSpecificOutput"]
    assert output["permissionDecision"] == "deny"
    assert output["permissionDecisionReason"] == reason(LAB_TOOL_WRITE)
    log = (lab / "docs" / "evidence" / "hook-audit.jsonl").read_text("utf-8")
    lines = [json.loads(line) for line in log.splitlines() if line.startswith("{")]
    assert lines == [{"ts": "2026-01-02T03:04:05Z", "toolType": "shell", "rule": LAB_TOOL_WRITE}]
    assert "teardown" not in log
    assert "labctl" not in log


def test_req_011_4_without_an_allow_list_the_tool_is_not_judged(
    policy: GuardPolicy, lab: Path, home: Path
) -> None:
    """The rule is the policy's: with no allow-list, nothing is judged (REQ-011.4)."""
    judge = judge_for(dataclasses.replace(policy, command_allow_lists=()), lab, home)
    assert judge.judge(bash("tools/lab/labctl.py teardown", lab)).outcome is Outcome.ALLOW


# The policy ---------------------------------------------------------------------


def test_req_011_4_repository_policy_holds_the_lab_tool_rule(policy: GuardPolicy) -> None:
    """The policy names the tool three ways and opens status and the help (LSD-5,
    REQ-011.4)."""
    assert policy.command_allow_lists == (
        CommandAllowList(
            rule=LAB_TOOL_WRITE,
            allowed_first_words=("status", "-h", "--help"),
            scripts=("labctl.py",),
            modules=("sre_lab",),
            programs=("labctl",),
        ),
    )


@pytest.fixture
def policy_data(policy_text: str) -> dict[str, Any]:
    return tomllib.loads(policy_text)


def _put(data: dict[str, Any], value: object, *path: str | int) -> None:
    target: Any = data
    for step in path[:-1]:
        target = target[step]
    target[path[-1]] = value


INVALID_ALLOW_LISTS: list[tuple[str, tuple[str | int, ...], object]] = [
    ("unknown key", ("commandAllowLists", 0, "blockedWords"), ["teardown"]),
    ("wrong type", ("commandAllowLists",), {"rule": LAB_TOOL_WRITE}),
    ("wrong type", ("commandAllowLists", 0), "labctl"),
    ("wrong type", ("commandAllowLists", 0, "scripts"), "labctl.py"),
    ("wrong type", ("commandAllowLists", 0, "allowedFirstWords"), ["status", 1]),
    ("wrong value", ("commandAllowLists", 0, "rule"), "Lab Tool"),
    ("wrong value", ("commandAllowLists", 0, "rule"), "terraform-write"),
    ("wrong value", ("commandAllowLists", 0, "allowedFirstWords"), []),
    ("wrong value", ("commandAllowLists", 0, "allowedFirstWords"), ["status all"]),
    ("wrong value", ("commandAllowLists", 0, "allowedFirstWords"), ["---help"]),
    ("wrong value", ("commandAllowLists", 0, "scripts"), ["tools/lab/labctl.py"]),
    ("wrong value", ("commandAllowLists", 0, "modules"), ["sre-lab"]),
    ("wrong value", ("commandAllowLists", 0, "modules"), ["sre_lab.cli"]),
    ("wrong value", ("commandAllowLists", 0, "programs"), [""]),
]


@pytest.mark.parametrize(("kind", "path", "value"), INVALID_ALLOW_LISTS)
def test_req_011_4_an_invalid_allow_list_is_refused(
    policy_data: dict[str, Any], kind: str, path: tuple[str | int, ...], value: object
) -> None:
    """An allow-list out of shape is refused, so the guard blocks every call (REQ-004.1,
    REQ-011.4)."""
    changed = copy.deepcopy(policy_data)
    _put(changed, value, *path)
    with pytest.raises(PolicyError):
        parse_policy(changed)
    assert kind


@pytest.mark.parametrize(
    "path",
    [
        ("commandAllowLists",),
        ("commandAllowLists", 0, "rule"),
        ("commandAllowLists", 0, "allowedFirstWords"),
    ],
)
def test_req_011_4_a_missing_allow_list_key_is_refused(
    policy_data: dict[str, Any], path: tuple[str | int, ...]
) -> None:
    """The section and its rule and first words are required (REQ-005.1, REQ-011.4)."""
    changed = copy.deepcopy(policy_data)
    target: Any = changed
    for step in path[:-1]:
        target = target[step]
    del target[path[-1]]
    with pytest.raises(PolicyError, match="missing"):
        parse_policy(changed)


def test_req_011_4_an_allow_list_names_a_tool_once(policy_data: dict[str, Any]) -> None:
    """An allow-list names at least one tool, and two allow-lists share neither a rule
    nor a tool's name (REQ-011.4)."""
    entry = policy_data["commandAllowLists"][0]
    nameless = copy.deepcopy(policy_data)
    nameless["commandAllowLists"] = [{"rule": "example-tool", "allowedFirstWords": ["status"]}]
    with pytest.raises(PolicyError, match="names a tool"):
        parse_policy(nameless)
    same_rule = copy.deepcopy(policy_data)
    same_rule["commandAllowLists"].append(
        {**entry, "scripts": ["other.py"], "modules": [], "programs": []}
    )
    with pytest.raises(PolicyError, match="own rule"):
        parse_policy(same_rule)
    same_name = copy.deepcopy(policy_data)
    same_name["commandAllowLists"].append(
        {**entry, "rule": "example-tool", "modules": [], "programs": ["LABCTL"], "scripts": []}
    )
    with pytest.raises(PolicyError, match="one allow-list"):
        parse_policy(same_name)
    folded = copy.deepcopy(policy_data)
    folded["commandAllowLists"] = [
        {"rule": "example-tool", "allowedFirstWords": ["status"], "scripts": ["Lab-Ctl.py"]},
        {"rule": "other-tool", "allowedFirstWords": ["status"], "programs": ["lab_ctl"]},
    ]
    with pytest.raises(PolicyError, match="one allow-list"):
        parse_policy(folded)
    empty = copy.deepcopy(policy_data)
    empty["commandAllowLists"] = []
    assert parse_policy(empty).command_allow_lists == ()


# The launchers -------------------------------------------------------------------


def _words(*texts: str) -> tuple[ExpandedWord, ...]:
    return tuple(word(text, text) for text in texts)


def _read(*texts: str, more: bool = False, stdin: tuple[str, ...] = ()) -> set[tuple[Any, ...]]:
    """Return the final launches of the words, as (kind, target, args, stdin) tuples."""
    start = Launch(LaunchKind.PROGRAM, word(texts[0], texts[0]), _words(*texts[1:]))
    found = final_launches(start, more=more, stdin=stdin, max_depth=5)
    return {
        (
            launch.kind,
            None if launch.target is None else launch.target.values,
            tuple(each.raw for each in launch.args),
            launch.stdin,
        )
        for launch in found
    }


PROGRAM, SCRIPT, MODULE, CODE = (
    LaunchKind.PROGRAM,
    LaunchKind.SCRIPT,
    LaunchKind.MODULE,
    LaunchKind.CODE,
)


@pytest.mark.parametrize(
    ("words", "expected"),
    [
        (("python3", "x.py", "a"), {(SCRIPT, ("x.py",), ("a",), ())}),
        (("python3", "-Bc", "code", "a"), {(CODE, ("code",), ("a",), ())}),
        (("python3", "-cprint(1)"), {(CODE, ("print(1)",), (), ())}),
        (("python3", "-Wignore", "-m", "x", "a"), {(MODULE, ("x",), ("a",), ())}),
        (("python3", "-X", "dev", "-msre_lab"), {(MODULE, ("sre_lab",), (), ())}),
        (("python3", "--check-hash-based-pycs", "always", "x.py"), {(SCRIPT, ("x.py",), (), ())}),
        (("python3", "--", "-"), {(CODE, None, (), ("data",))}),
        (("python3", "-", "a"), {(CODE, None, ("a",), ("data",))}),
        (("python3", "-u"), {(CODE, None, (), ("data",))}),
        (("python3", "-c"), set()),
        (("uv", "run", "-", "a"), {(CODE, None, ("a",), ("data",))}),
        (("uv", "run", "-qm", "mod"), {(MODULE, ("mod",), (), ())}),
        (("uv", "run", "-s", "x.py"), {(SCRIPT, ("x.py",), (), ())}),
        (("uv", "run", "--gui-script", "x.py"), {(SCRIPT, ("x.py",), (), ())}),
        (("uv", "run", "-wpyyaml", "x"), {(PROGRAM, ("x",), (), ())}),
        (("uv", "run", "-w", "pyyaml", "x"), {(PROGRAM, ("x",), (), ())}),
        (
            ("uv", "run", "--example", "x", "y"),
            {(PROGRAM, ("x",), ("y",), ()), (PROGRAM, ("y",), (), ())},
        ),
        (("uv", "run", "-Z", "x", "y"), {(PROGRAM, ("x",), ("y",), ()), (PROGRAM, ("y",), (), ())}),
        (("uv", "-q", "run", "--", "x"), {(PROGRAM, ("x",), (), ())}),
        (("uv", "run", "--"), set()),
        (("uv", "tool", "run", "-c", "c.txt", "x@1.0", "a"), {(PROGRAM, ("x",), ("a",), ())}),
        (("uv", "tool", "uvx", "-m", "x"), {(PROGRAM, ("x",), (), ())}),
        (("uvx", "--from", "tools/lab", "x"), {(PROGRAM, ("x",), (), ())}),
        (("uv", "tool", "list"), set()),
        (("uv", "pip", "install", "x"), set()),
        (("uv", "sync"), set()),
        (("python3", "-m", "uv", "run", "x"), {(PROGRAM, ("x",), (), ())}),
        (("ruff", "check", "."), {(PROGRAM, ("ruff",), ("check", "."), ())}),
    ],
    ids=repr,
)
def test_req_011_4_launchers_are_read_through(
    words: tuple[str, ...], expected: set[tuple[Any, ...]]
) -> None:
    """uv run, uvx and a Python are read to what they finally run, with every reading
    of a flag uv does not list (LSD-5, REQ-011.4)."""
    assert _read(*words, stdin=("data",)) == expected


def test_req_011_4_launchers_raise_when_input_adds_the_words() -> None:
    """With words from xargs or find, a launcher's end of words cannot be known (REQ-011.4)."""
    for words in (("python3",), ("python3", "-m"), ("uv", "run"), ("uv", "run", "--")):
        with pytest.raises(UnreadableError):
            _read(*words, more=True)


def test_req_011_4_launchers_raise_past_their_readings(monkeypatch: pytest.MonkeyPatch) -> None:
    """Past the most readings the guard follows, the command is unreadable (BR5.2,
    REQ-011.4)."""
    monkeypatch.setattr(launchers, "MAX_READINGS", 0)
    with pytest.raises(UnreadableError):
        _read("ruff", "check")


@pytest.mark.parametrize(
    "words",
    [("python3", "-B"), ("uv",), ("uv", "--"), ("uv", "tool", "--")],
    ids=repr,
)
def test_req_011_4_launchers_raise_on_an_unknown_word(words: tuple[str, ...]) -> None:
    """A Python option or uv's command known only at run time is unreadable, even where
    no other rule has read it first (BR5.2, REQ-011.4)."""
    unknown = word('"$X"', "\x00", unresolved=True)
    start = Launch(LaunchKind.PROGRAM, word(words[0], words[0]), (*_words(*words[1:]), unknown))
    with pytest.raises(UnreadableError):
        final_launches(start, more=False, stdin=(), max_depth=5)


def test_req_011_4_an_unknown_program_is_its_own_launch() -> None:
    """A launcher's program the guard cannot know is left for the rule to judge (REQ-011.4)."""
    unknown = word("$X", "\x00", unresolved=True)
    start = Launch(LaunchKind.PROGRAM, unknown, _words("status"))
    assert final_launches(start, more=False, stdin=(), max_depth=5) == [start]
    code = Launch(LaunchKind.CODE, None, ())
    assert final_launches(code, more=False, stdin=(), max_depth=5) == [code]


# The rule's own pieces -----------------------------------------------------------


def _tool(policy: GuardPolicy) -> AllowListTool:
    return AllowListTool.of(policy.command_allow_lists[0])


@pytest.mark.parametrize(
    ("path", "names"),
    [
        ("labctl.py", True),
        ("tools/lab/LABCTL.py", True),
        ("labctl", True),
        ("tools/lab/sre_lab", True),
        ("tools/lab/sre-lab/__main__.py", True),
        ("sre_lab.py", True),
        ("tests/u3/test_labctl.py", False),
        ("tools/lab/replay_dead_letters.py", False),
        ("", False),
        ("/", False),
        ("./..", False),
    ],
)
def test_req_011_4_tool_paths(policy: GuardPolicy, path: str, names: bool) -> None:
    """A path names the tool by its last part, or by the package's folder on it (REQ-011.4)."""
    assert _tool(policy).names_path(path) is names


@pytest.mark.parametrize(
    ("module", "names"),
    [
        ("sre_lab", True),
        ("sre_lab.cli", True),
        ("tools.lab.labctl", True),
        ("SRE_LAB", True),
        ("pytest", False),
        ("tools.lab.rancher_host", False),
    ],
)
def test_req_011_4_tool_modules(policy: GuardPolicy, module: str, names: bool) -> None:
    """A module names the tool when one of its dotted parts does (REQ-011.4)."""
    assert _tool(policy).names_module(module) is names


def _segment(executable: str, *args: ExpandedWord, cwds: tuple[str, ...] = ()) -> CommandSegment:
    return CommandSegment(executable=executable, args=args, own_args=args, cwds=cwds)


def test_req_011_4_rule_pieces_on_hand_built_segments(policy: GuardPolicy, lab: Path) -> None:
    """Values the analyser can hand the rule, built by hand: several values, none, and
    no known folder (REQ-011.4)."""
    rules = AllowListRules(policy, str(lab))
    cwd = (str(lab),)
    several = word("{status,-h}", "status", "-h")
    assert rules.check(command_of(_segment("labctl", several, cwds=cwd))) is None
    partly = word("status$X", "status", "\x00", unresolved=True)
    with pytest.raises(UnreadableError):
        rules.check(command_of(_segment("labctl", partly, cwds=cwd)))
    modules = word("{pytest,ruff}", "pytest", "ruff")
    assert rules.check(command_of(_segment("python3", *_words("-m"), modules, cwds=cwd))) is None
    empty = ExpandedWord("", ())
    with pytest.raises(UnreadableError):
        rules.check(command_of(_segment("python3", *_words("-m"), empty, cwds=cwd)))
    with pytest.raises(UnreadableError):
        rules.check(command_of(_segment("python3", *_words("x.py"))))
    hidden = ExpandedWord("${X:-labctl}", ("\x00",), unresolved=True, texts=("labctl",))
    code = command_of(_segment("python3", *_words("-c"), hidden, cwds=cwd))
    assert rules.check(code) == LAB_TOOL_WRITE
    partial = command_of(_segment("\x00/labctl.py", *_words("keep"), cwds=cwd))
    assert rules.check(partial) == LAB_TOOL_WRITE
