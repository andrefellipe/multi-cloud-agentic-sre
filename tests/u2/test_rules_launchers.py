"""Tests for the command rules read through a Python project's launchers (REQ-010.1,
REQ-011.1, REQ-014.1).

What ``uv run``, ``uv tool run``, ``uvx`` and ``python -m uv`` start is a segment of its own,
nested in the launcher's, so every command rule judges it as it judges the program the
shell runs. Each verb family's writes are blocked through each launcher form with the rule
that blocks the direct form, and its reads stay allowed with the identity checks the direct
form needs. The nested Claude Code rule, the credential rule, the persistence rule and the
live-checkout rule read through the launchers too, the last in the folder ``--directory``
moves to. The persistence rule reads Python's options as CPython 3.12 does, so
``python3 -x -m pip`` and ``python3 -Bm pip`` are pip. A word the guard cannot know where it
decides what a launcher runs is unparsed.

A command that runs no launcher keeps its verdict: the rest of u2's suite is unchanged.

The commands are test data: nothing runs them.
"""

from pathlib import Path

import pytest
from sre_guard import launchers
from sre_guard.commands import UnreadableError, command_of
from sre_guard.launchers import (
    Launch,
    LaunchKind,
    final_launches,
    launch_words,
    python_launch,
    started,
)
from sre_guard.model import CommandSegment, ExpandedWord, GuardPolicy, Outcome, Provider
from sre_guard.reasons import (
    AWS_NOT_IN_SCOPE,
    CLOUD_CLI_NOT_READ,
    CREDENTIAL_STORE,
    CREDENTIAL_SWITCH,
    GIT_REMOTE_WRITE,
    GITHUB_WRITE,
    HELM_WRITE,
    INFRA_TOOL_WRITE,
    KUBECTL_WRITE,
    LIVE_CHECKOUT,
    NESTED_AGENT,
    PERSISTENCE,
    TERRAFORM_WRITE,
    UNPARSED_COMMAND,
)
from sre_guard.rules_persistence import PersistenceRules
from sre_guard.shell import analyse, walk
from sre_guard.tools import Judge

from tests.u2.support import UNKNOWN_WORD, add_worktree, bash, judge_for, segment, word

LAUNCHERS = {
    "uv run": "uv run {command}",
    "uv run --frozen": "uv run --frozen {command}",
    "uv run --directory": "uv run --directory x {command}",
    "uvx": "uvx {command}",
    "uv tool run": "uv tool run {command}",
    "python3 -m uv run": "python3 -m uv run {command}",
    "env X=1 uv run": "env X=1 uv run {command}",
    "bash -c uv run": "bash -c 'uv run {command}'",
}
"""The launcher forms each case runs through; the case's command takes ``{command}``."""

VERB_WRITES = [
    (TERRAFORM_WRITE, "terraform apply"),
    (TERRAFORM_WRITE, "terraform destroy -auto-approve"),
    (TERRAFORM_WRITE, "tofu apply"),
    (KUBECTL_WRITE, "kubectl delete pod example"),
    (KUBECTL_WRITE, "kubectl --context lab apply -f app.yaml"),
    (HELM_WRITE, "helm install example ./chart"),
    (HELM_WRITE, "helm uninstall example"),
    (GIT_REMOTE_WRITE, "git push origin main"),
    (GIT_REMOTE_WRITE, "git push origin HEAD:main"),
    (GITHUB_WRITE, "gh pr merge 1"),
    (GITHUB_WRITE, "gh release delete v1"),
    (INFRA_TOOL_WRITE, "pulumi up"),
    (INFRA_TOOL_WRITE, "cdk deploy"),
    (CLOUD_CLI_NOT_READ, "az group delete -n example"),
    (AWS_NOT_IN_SCOPE, "aws s3 ls"),
]
"""A write of each verb family, the Azure read model and the AWS switch (REQ-010.1,
REQ-011.1), with the rule that blocks it when the shell runs it."""

READS = [
    ("terraform plan", ()),
    ("kubectl get pods -A", ()),
    ("helm template example ./chart", ()),
    ("git status", ()),
    ("pulumi preview", ()),
    ("az group list", (Provider.AZURE,)),
    ("gh pr list", (Provider.GITHUB,)),
    ("git fetch origin", (Provider.GITHUB,)),
    ("git push origin feat/REQ-011-example", (Provider.GITHUB,)),
]
"""Reads that stay allowed, with the identity checks the direct form needs (BR4.1, BR4.5)."""

OTHER_RULES = [
    (NESTED_AGENT, "claude"),
    (NESTED_AGENT, "claude -p hello"),
    (PERSISTENCE, "npm install -g example-lib"),
    (PERSISTENCE, "pip install --user example-lib"),
    (PERSISTENCE, "crontab notes.txt"),
]
"""The nested Claude Code rule and the persistence rule (REQ-014.1)."""

CREDENTIALS = [
    (CREDENTIAL_SWITCH, "az login"),
    (CREDENTIAL_SWITCH, "ssh example.invalid"),
    (CREDENTIAL_SWITCH, "git -c credential.helper=store fetch"),
    (CREDENTIAL_STORE, "cat ~/.aws/credentials"),
]
"""The credential rule and a credential store (REQ-012.2)."""


def _cases(cases: list[tuple[str, str]]) -> list[tuple[str, str, str]]:
    return [(rule, command, form) for rule, command in cases for form in LAUNCHERS]


def _launched(form: str, command: str) -> str:
    return LAUNCHERS[form].format(command=command)


def _check_like_the_direct_form(
    judge: Judge, project: Path, rule: str, command: str, form: str
) -> None:
    direct = judge.judge(bash(command, project))
    assert (direct.outcome, direct.rule) == (Outcome.BLOCK, rule), command
    launched = _launched(form, command)
    decision = judge.judge(bash(launched, project))
    assert (decision.outcome, decision.rule) == (Outcome.BLOCK, rule), launched


@pytest.mark.parametrize(("rule", "command", "form"), _cases(VERB_WRITES), ids=repr)
def test_req_010_1_req_011_1_launched_writes_are_blocked_like_the_direct_form(
    judge: Judge, project: Path, rule: str, command: str, form: str
) -> None:
    """A write a launcher starts is blocked by the rule that blocks it from the shell
    (REQ-010.1, REQ-011.1)."""
    _check_like_the_direct_form(judge, project, rule, command, form)


@pytest.mark.parametrize(
    ("command", "providers", "form"),
    [(command, providers, form) for command, providers in READS for form in LAUNCHERS],
    ids=repr,
)
def test_req_010_1_req_011_1_launched_reads_stay_allowed(
    judge: Judge, project: Path, command: str, providers: tuple[Provider, ...], form: str
) -> None:
    """A read a launcher starts stays allowed, and needs the identity checks the direct
    form needs: ``uv run git push`` meets the GitHub check (REQ-010.1, REQ-011.1)."""
    direct = judge.assess(bash(command, project))
    assert (direct.decision.outcome, direct.providers) == (Outcome.ALLOW, providers)
    launched = _launched(form, command)
    assessment = judge.assess(bash(launched, project))
    assert assessment.decision.outcome is Outcome.ALLOW, (assessment.decision.rule, launched)
    assert assessment.providers == providers


@pytest.mark.parametrize(("rule", "command", "form"), _cases(OTHER_RULES), ids=repr)
def test_req_014_1_launched_agents_and_installs_are_blocked(
    judge: Judge, project: Path, rule: str, command: str, form: str
) -> None:
    """``uv run claude`` is a nested Claude Code, and a launcher's install a persistent
    one (REQ-014.1)."""
    _check_like_the_direct_form(judge, project, rule, command, form)


@pytest.mark.parametrize(("rule", "command", "form"), _cases(CREDENTIALS), ids=repr)
def test_req_012_2_launched_credential_switches_are_blocked(
    judge: Judge, project: Path, rule: str, command: str, form: str
) -> None:
    """A launcher's ``az login``, ``ssh`` or credential helper is a credential switch
    (REQ-012.2)."""
    _check_like_the_direct_form(judge, project, rule, command, form)


@pytest.mark.parametrize("form", list(LAUNCHERS), ids=repr)
def test_req_002_1_a_launched_checkout_of_the_live_checkout_is_blocked(
    judge: Judge, project: Path, form: str
) -> None:
    """``uv run git checkout main`` rewrites the live checkout as ``git checkout main``
    does (REQ-002.1)."""
    _check_like_the_direct_form(judge, project, LIVE_CHECKOUT, "git checkout main", form)


@pytest.mark.parametrize(
    ("rule", "command"),
    [
        (TERRAFORM_WRITE, "uv run bash -c 'terraform apply'"),
        (TERRAFORM_WRITE, "uv run env TF_LOG=debug terraform apply"),
        (TERRAFORM_WRITE, "uv run eval terraform apply"),
        (TERRAFORM_WRITE, "uv run bash <<< 'terraform apply'"),
        (TERRAFORM_WRITE, "uv run sh <<'EOF'\nterraform apply\nEOF"),
        (KUBECTL_WRITE, "uv run timeout 5 kubectl delete pod example"),
        (KUBECTL_WRITE, "uv run --with pyyaml -- kubectl delete pod example"),
        (KUBECTL_WRITE, "uv -q run --no-sync kubectl delete pod example"),
        (KUBECTL_WRITE, "uv run uv run kubectl delete pod example"),
        (KUBECTL_WRITE, "uv run python3 -m uv run kubectl delete pod example"),
        (KUBECTL_WRITE, "uv tool uvx kubectl delete pod example"),
        (KUBECTL_WRITE, "uvx kubectl@1.31 delete pod example"),
        (KUBECTL_WRITE, "/usr/local/bin/uv run kubectl delete pod example"),
        (HELM_WRITE, "cd build && uv run helm upgrade example ./chart"),
        (GITHUB_WRITE, "uv run gh pr merge 1 && git status"),
        (GITHUB_WRITE, "git status; uvx gh pr merge 1"),
    ],
    ids=repr,
)
def test_req_010_1_req_011_1_a_launcher_s_shells_and_wrappers_are_unwrapped(
    judge: Judge, project: Path, rule: str, command: str
) -> None:
    """A shell, a wrapper or another launcher that a launcher starts is read through as the
    shell's own are (REQ-010.1, REQ-011.1)."""
    decision = judge.judge(bash(command, project))
    assert (decision.outcome, decision.rule) == (Outcome.BLOCK, rule)


# Python's options and pip through a launcher (REQ-014.1) -------------------------------

PIP_BLOCKED = [
    # Python's options as CPython 3.12 reads them: case-sensitive, clustered
    "python3 -x -m pip install --user example-lib",
    "python3 -Bm pip install --user example-lib",
    "python3 -Im pip install --user example-lib",
    "python3 -B -E -s -m pip install --user example-lib",
    "python3 -W ignore -m pip install --user example-lib",
    "python3 -Wignore -m pip install --user example-lib",
    "python3 -X dev -m pip install --user example-lib",
    "python3 -Xdev -mpip install --user example-lib",
    "python3 --check-hash-based-pycs always -m pip install --user example-lib",
    "python3 -m pip.__main__ install --user example-lib",
    "pypy3 -m pip install --user example-lib",
    # pip that a launcher starts
    "uv run -m pip install --user example-lib",
    "uv run --module pip install --user example-lib",
    "uv run -qm pip install --user example-lib",
    "uv run python -m pip install --user example-lib",
    "uv run python3 -x -m pip install --user example-lib",
    "uv run pip install --user example-lib",
    "uvx pip install --user example-lib",
    "python3 -m uv run -m pip install --user example-lib",
    "uv run uv pip install --system example-lib",
    # uv picks the Python, so it is not a virtual environment's by its path
    "uv run -m pip install example-lib",
    "uv run python -m pip install example-lib",
    "uv run pip install example-lib",
]

PIP_ALLOWED = [
    "python3 -X -m pip install --user example-lib",
    "python3 -W -m pip install --user example-lib",
    "python3 -c pass -m pip install --user example-lib",
    "python3 -B -m pip list",
    "python3 -m pip --version",
    "python3 -m pytest -q",
    "python3 -m pip_example install --user example-lib",
    "uv run -m pip list",
    "uv run -m pytest -q",
    "uv run python -m pip --version",
    "uv run pytest tests -q",
    "uv pip install example-lib",
    "uv sync",
]


@pytest.mark.parametrize("command", PIP_BLOCKED, ids=repr)
def test_req_014_1_pip_is_read_through_python_s_options_and_launchers(
    judge: Judge, project: Path, command: str
) -> None:
    """``python3 -x -m pip``, ``python3 -Bm pip`` and ``uv run -m pip`` install as
    ``python -m pip`` does (REQ-014.1)."""
    decision = judge.judge(bash(command, project))
    assert (decision.outcome, decision.rule) == (Outcome.BLOCK, PERSISTENCE)


@pytest.mark.parametrize("command", PIP_ALLOWED, ids=repr)
def test_req_014_1_python_s_other_runs_and_pip_s_reads_pass(
    judge: Judge, project: Path, command: str
) -> None:
    """A Python that runs no pip, and pip's reads, pass: ``-X`` and ``-W`` take the next
    word, and ``-c`` ends the options (REQ-014.1)."""
    decision = judge.judge(bash(command, project))
    assert decision.outcome is Outcome.ALLOW, decision.rule


def test_req_014_1_an_unknown_python_module_is_unreadable(home: Path) -> None:
    """The persistence rule cannot tell pip from a module it cannot know (BR5.2,
    REQ-014.1)."""
    rules = PersistenceRules(str(home))
    for args in (
        (word("-m", "-m"), UNKNOWN_WORD, word("install", "install")),
        (word("-B", "-B"), UNKNOWN_WORD),
    ):
        with pytest.raises(UnreadableError):
            rules.check(command_of(segment("python3", *args)))
    more = CommandSegment(
        executable="python3",
        args=(word("-m", "-m"),),
        own_args=(word("-m", "-m"),),
        args_from_input=True,
    )
    with pytest.raises(UnreadableError):
        rules.check(command_of(more))


# Python modules that are programs -------------------------------------------------------


@pytest.mark.parametrize(
    ("rule", "command"),
    [
        (CLOUD_CLI_NOT_READ, "python3 -m azure.cli group delete -n example"),
        (CREDENTIAL_SWITCH, "python3 -m azure.cli login"),
        (CREDENTIAL_SWITCH, "python3 -m azure.cli.__main__ login"),
        (CLOUD_CLI_NOT_READ, "uv run -m azure.cli group delete -n example"),
        (AWS_NOT_IN_SCOPE, "python3 -m awscli s3 ls"),
        (INFRA_TOOL_WRITE, "python3 -m samcli deploy"),
        (PERSISTENCE, "python3 -m pipx install example-lib"),
    ],
    ids=repr,
)
def test_req_011_1_a_python_module_that_is_a_program_is_judged_as_it(
    judge: Judge, project: Path, rule: str, command: str
) -> None:
    """``python -m azure.cli`` is ``az``, ``-m awscli`` is ``aws``, ``-m samcli`` is ``sam``
    and ``-m pipx`` is ``pipx`` (REQ-011.1)."""
    decision = judge.judge(bash(command, project))
    assert (decision.outcome, decision.rule) == (Outcome.BLOCK, rule)


def test_req_011_1_a_python_module_s_reads_pass(judge: Judge, project: Path) -> None:
    """``python -m azure.cli group list`` is an Azure read (BR4.1, REQ-011.1)."""
    assessment = judge.assess(bash("python3 -m azure.cli group list", project))
    assert assessment.decision.outcome is Outcome.ALLOW
    assert assessment.providers == (Provider.AZURE,)
    assert judge.judge(bash("python3 -m samcli validate", project)).outcome is Outcome.ALLOW


# Words the guard cannot know ------------------------------------------------------------


@pytest.mark.parametrize(
    "command",
    [
        "uv run $TOOL apply",
        'uvx "$TOOL" apply',
        "uv tool run $TOOL apply",
        "uv $COMMAND terraform apply",
        "uv run -m $MODULE install example-lib",
        "python3 -m $MODULE install example-lib",
        "python3 -m uv $COMMAND terraform apply",
        "echo terraform | xargs uv run",
        "find . -name x -exec uv run {} \\;",
        "uv run uv run uv run uv run uv run uv run terraform plan",
        "python3 -m uv run -m uv run -m uv run -m uv run -m uv run -m uv run terraform plan",
    ],
    ids=repr,
)
def test_req_011_1_a_launcher_s_unknown_word_is_unparsed(
    judge: Judge, project: Path, command: str
) -> None:
    """A word the guard cannot know where it decides what a launcher runs, the words xargs
    adds, and launchers past the nesting limit are unparsed (BR5.2, REQ-011.1)."""
    decision = judge.judge(bash(command, project))
    assert (decision.outcome, decision.rule) == (Outcome.BLOCK, UNPARSED_COMMAND)


# The folder a launched program runs in (REQ-002.1) ----------------------------------------


@pytest.mark.parametrize(
    ("command", "where"),
    [
        ("uv run --directory ../.. git checkout main", "wt"),
        ("uv run --directory=../.. git switch example", "wt"),
        ("uvx --directory ../.. git switch example", "wt"),
        ("python3 -m uv run --directory ../.. git switch example", "wt"),
        ("uv --directory ../.. run git switch example", "wt"),
        ("uv --directory build/wt run --directory . git switch example", "project"),
        (
            "python3 -m uv --directory build run -m uv run --directory .. git switch example",
            "project",
        ),
        ("unset UV_WORKING_DIR; uv run git switch example", "project"),
    ],
    ids=repr,
)
def test_req_002_1_uv_directory_moves_the_launched_program(
    judge: Judge, project: Path, command: str, where: str
) -> None:
    """uv's ``--directory`` moves the program it starts, the last one from where uv started:
    from a worktree into the live checkout is blocked (REQ-002.1)."""
    worktree = add_worktree(project, "wt")
    decision = judge.judge(bash(command, worktree if where == "wt" else project))
    assert (decision.outcome, decision.rule) == (Outcome.BLOCK, LIVE_CHECKOUT)


@pytest.mark.parametrize(
    "command",
    [
        "uv run --directory build/wt git switch example",
        "uv --directory build/wt run git switch example",
        "uv run --directory build/wt python -m uv run git switch example",
        "python3 -m uv --directory build run -m uv run --directory wt git switch example",
        'uv run --directory "$X" git status',
    ],
    ids=repr,
)
def test_req_002_1_uv_directory_into_a_worktree_is_allowed(
    judge: Judge, project: Path, command: str
) -> None:
    """Branch work that ``--directory`` moves into a worktree is allowed (REQ-002.1)."""
    add_worktree(project, "wt")
    decision = judge.judge(bash(command, project))
    assert decision.outcome is Outcome.ALLOW, decision.rule


@pytest.mark.parametrize(
    "command",
    [
        'uv run --directory "$X" git checkout main',
        "UV_WORKING_DIR=build uv run git checkout main",
        "export UV_WORKING_DIR=build; uv run git checkout main",
        "env UV_WORKING_DIR=build uv run git checkout main",
    ],
    ids=repr,
)
def test_req_002_1_an_unknown_launched_folder_is_judged_as_an_unknown_cd(
    judge: Judge, project: Path, command: str
) -> None:
    """Where ``--directory`` or ``UV_WORKING_DIR`` is not known, the launched program's
    folder is not either, as after ``cd "$X"`` (REQ-002.1)."""
    direct = judge.judge(bash('cd "$X" && git checkout main', project))
    assert direct.outcome is Outcome.BLOCK
    decision = judge.judge(bash(command, project))
    assert (decision.outcome, decision.rule) == (Outcome.BLOCK, direct.rule)


def test_req_002_1_uv_working_dir_in_the_environment_moves_the_launched_program(
    policy: GuardPolicy, project: Path, home: Path
) -> None:
    """With ``UV_WORKING_DIR`` set where Claude Code runs, a launched program's folder is
    unknown (REQ-002.1)."""
    env = {"HOME": str(home), "PATH": "/usr/bin:/bin", "UV_WORKING_DIR": "build"}
    judge = Judge(policy, project_root=str(project), home=str(home), env=env)
    direct = judge.judge(bash('cd "$X" && git checkout main', project))
    decision = judge.judge(bash("uv run git checkout main", project))
    assert (decision.outcome, decision.rule) == (Outcome.BLOCK, direct.rule)
    assert judge.judge(bash("git checkout main", project)).rule == LIVE_CHECKOUT
    plain = judge_for(policy, project, home)
    assert plain.judge(bash("uv run git checkout main", project)).rule == LIVE_CHECKOUT


def test_req_011_1_a_launched_program_is_a_nested_segment(
    policy: GuardPolicy, project: Path, home: Path
) -> None:
    """The analyser keeps the launcher's own segment and nests what it starts, in the
    folder uv moves to (REQ-011.1)."""
    (top,) = analyse(
        "uv run --directory build/wt git status",
        cwd=str(project),
        home=str(home),
        env={},
        limits=policy.limits,
    )
    assert top.executable == "uv"
    assert [each.raw for each in top.args] == ["run", "--directory", "build/wt", "git", "status"]
    (inner,) = top.nested
    assert (inner.executable, inner.cwds) == ("git", (str(project / "build" / "wt"),))
    (plain,) = analyse("git status", cwd=str(project), home=str(home), env={}, limits=policy.limits)
    assert plain.nested == ()
    segments = analyse(
        "UV_WORKING_DIR=x uv run python -m pytest",
        cwd=str(project),
        home=str(home),
        env={},
        limits=policy.limits,
    )
    assert [(s.executable, s.cwd_unknown) for s in walk(segments)] == [
        ("uv", False),
        ("python", True),
    ]


# The launchers' own pieces --------------------------------------------------------------


def _words(*texts: str) -> tuple[ExpandedWord, ...]:
    return tuple(word(text, text) for text in texts)


def _start(*texts: str) -> Launch:
    return Launch(LaunchKind.PROGRAM, word(texts[0], texts[0]), _words(*texts[1:]))


def _shown(launch: Launch) -> tuple[str, ...]:
    return tuple(each.values[0] for each in launch_words(launch))


@pytest.mark.parametrize(
    ("words", "expected"),
    [
        (("uv", "run", "terraform", "apply"), {(("terraform", "apply"), ())}),
        (("uvx", "kubectl@1.31", "get"), {(("kubectl", "get"), ())}),
        (("uv", "run", "-m", "pip", "list"), {(("python", "-m", "pip", "list"), ())}),
        (("uv", "run", "--script", "x.py"), {(("python", "--", "x.py"), ())}),
        (("uv", "run", "-"), {(("python", "-"), ())}),
        (("uv", "run", "--directory", "a", "x"), {(("x",), ("a",))}),
        (("uv", "--directory", "a", "run", "--directory=b", "x"), {(("x",), ("b",))}),
        (("uv", "--directory", "a", "run", "x"), {(("x",), ("a",))}),
        (("uv", "run", "--directory"), set()),
        (
            ("uv", "run", "--directory", "a", "-m", "uv", "run", "--directory", "b", "x"),
            {(("x",), ("a", "b"))},
        ),
        (("python3", "-m", "uv", "run", "x"), {(("x",), ())}),
        (("python3", "-m", "azure.cli", "login"), {(("az", "login"), ())}),
        (("python3", "-m", "awscli.__main__", "s3"), {(("aws", "s3"), ())}),
        (("python3", "-m", "pytest", "-q"), set()),
        (("python3", "x.py"), set()),
        (("python3", "-c", "pass"), set()),
        (("ruff", "check"), set()),
        (("uv", "sync"), set()),
        (("uv", "pip", "install", "x"), set()),
    ],
    ids=repr,
)
def test_req_011_1_started_reads_what_a_launcher_starts(
    words: tuple[str, ...], expected: set[tuple[tuple[str, ...], tuple[str | None, ...]]]
) -> None:
    """``started`` gives what uv starts, one launcher deep, the modules a Python runs that
    are programs, and the folders ``--directory`` gives (REQ-011.1)."""
    found = started(_start(*words), more=False, max_depth=5)
    assert {(_shown(each), each.directories) for each in found} == expected


def test_req_011_1_started_raises_where_it_cannot_know() -> None:
    """An unknown module could be uv, and too many ``-m uv`` or readings are unreadable
    (BR5.2, REQ-011.1)."""
    unknown = Launch(
        LaunchKind.PROGRAM, word("python3", "python3"), (word("-m", "-m"), UNKNOWN_WORD)
    )
    with pytest.raises(UnreadableError):
        started(unknown, more=False, max_depth=5)
    deep = _start("python3", "-m", "uv", "run", "-m", "uv", "run", "-m", "uv", "run", "x")
    assert len(started(deep, more=False, max_depth=5)) == 1
    with pytest.raises(UnreadableError):
        started(deep, more=False, max_depth=2)
    with pytest.raises(UnreadableError):
        started(_start("uv", "run"), more=True, max_depth=5)


def test_req_011_1_started_raises_past_its_readings(monkeypatch: pytest.MonkeyPatch) -> None:
    """Past the most readings the guard follows, a launcher is unreadable, whether one
    launcher's options or what the launchers start together pass it (BR5.2, REQ-011.1)."""
    monkeypatch.setattr(launchers, "MAX_READINGS", 0)
    with pytest.raises(UnreadableError):
        started(_start("uv", "run", "x"), more=False, max_depth=5)
    monkeypatch.setattr(launchers, "MAX_READINGS", 2)
    many = [Launch(LaunchKind.PROGRAM, word(name, name), ()) for name in ("a", "b", "c")]
    monkeypatch.setattr(launchers, "_inner", lambda launch, more, stdin: many)
    with pytest.raises(UnreadableError):
        started(_start("uv", "run", "x"), more=False, max_depth=5)


def test_req_011_1_launch_words_name_python_for_what_it_runs() -> None:
    """A module, a script, code and standard input are run by a bare ``python`` (REQ-011.1)."""
    target = word("t", "t")
    args = _words("a")
    assert _shown(Launch(LaunchKind.PROGRAM, target, args)) == ("t", "a")
    assert _shown(Launch(LaunchKind.MODULE, target, args)) == ("python", "-m", "t", "a")
    assert _shown(Launch(LaunchKind.SCRIPT, target, args)) == ("python", "--", "t", "a")
    assert _shown(Launch(LaunchKind.CODE, target, args)) == ("python", "-c", "t", "a")
    assert _shown(Launch(LaunchKind.CODE, None, args)) == ("python", "-", "a")


@pytest.mark.parametrize(
    ("words", "expected"),
    [
        (("-x", "-m", "pip", "install"), (LaunchKind.MODULE, "pip", ("install",))),
        (("-Bm", "pip"), (LaunchKind.MODULE, "pip", ())),
        (("-X", "-m", "pip"), (LaunchKind.SCRIPT, "pip", ())),
        (("-W", "ignore", "-mpip"), (LaunchKind.MODULE, "pip", ())),
        (("-c", "pass", "-m", "pip"), (LaunchKind.CODE, "pass", ("-m", "pip"))),
        (("--check-hash-based-pycs", "never", "-m", "pip"), (LaunchKind.MODULE, "pip", ())),
        (("-B",), (LaunchKind.CODE, None, ())),
        (("-m",), None),
    ],
    ids=repr,
)
def test_req_014_1_python_launch_reads_cpython_s_options(
    words: tuple[str, ...], expected: tuple[LaunchKind, str | None, tuple[str, ...]] | None
) -> None:
    """Python's options are read as CPython 3.12 reads them, case-sensitively and in
    clusters (REQ-014.1)."""
    launch = python_launch(_words(*words), more=False)
    if expected is None:
        assert launch is None
        return
    assert launch is not None
    target = None if launch.target is None else launch.target.raw
    assert (launch.kind, target, tuple(each.raw for each in launch.args)) == expected


def test_req_011_4_final_launches_keep_the_folders_and_the_depth() -> None:
    """The allow-list rules' reading keeps ``--directory`` and its nesting limit
    (REQ-011.4)."""
    (found,) = final_launches(
        _start("uv", "run", "--directory", "a", "python", "-m", "uv", "run", "x"),
        more=False,
        stdin=(),
        max_depth=5,
    )
    assert (_shown(found), found.directories) == (("x",), ("a",))
    with pytest.raises(UnreadableError):
        final_launches(_start("uv", "run", "uv", "run", "x"), more=False, stdin=(), max_depth=1)
