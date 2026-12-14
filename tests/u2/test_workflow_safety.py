"""A lint of .github/workflows/guardrail-gate.yml, the privileged gate (plan Steps 33, 37).

The workflow runs on ``pull_request_target``: it holds a token while it handles a pull
request whose content is untrusted (REQ-008.1, BR6.1). The lint is a list of what its
jobs may do, not of what they may not, so anything new in the file fails here until
it is added on purpose:

- a job checks out ``main`` and nothing else, and leaves no token in git;
- it runs one of ``main``'s Python scripts, with no expression in the command;
- a value from the event reaches a script only through the step's ``env``;
- it holds the permissions listed for it, and the workflow itself holds none;
- only ``read-only-role`` uses an environment, asks for an OIDC token and signs in to
  Azure, and only ``report-drift`` writes issues, with no checkout and no pull request.

The lint runs on the real workflow, which must pass, and on fixtures. Each fixture is
the real workflow with one edit that breaks one rule.
"""

import os
import re
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml

from tests.u2.gate_fakes import INJECTION
from tests.u2.support import REPO_ROOT

WORKFLOW = REPO_ROOT / ".github" / "workflows" / "guardrail-gate.yml"
TEXT = WORKFLOW.read_text(encoding="utf-8")

Yaml = dict[Any, Any]

ROLE_CHECK = "read-only-role"
REPORT = "report-drift"

READ_PULL_REQUEST = {"contents": "read", "pull-requests": "read"}
PERMISSIONS = {
    "pr-evidence": READ_PULL_REQUEST,
    "guardrail-paths": READ_PULL_REQUEST,
    "settings-wiring": READ_PULL_REQUEST,
    ROLE_CHECK: {**READ_PULL_REQUEST, "id-token": "write"},
    REPORT: {"issues": "write"},
}
"""What each job may hold. A job that is not here may not be in the workflow."""

FOR_PULL_REQUESTS = {"if": "${{ github.event_name == 'pull_request_target' }}"}
JOB_PARTS: dict[str, Yaml] = {
    "pr-evidence": FOR_PULL_REQUESTS,
    "guardrail-paths": FOR_PULL_REQUESTS,
    "settings-wiring": FOR_PULL_REQUESTS,
    ROLE_CHECK: {
        "environment": "guardrail-checks",
        "outputs": {"findings": "${{ steps.check.outputs.findings }}"},
    },
    REPORT: {
        "if": "${{ always() && github.event_name != 'pull_request_target' }}",
        "needs": ROLE_CHECK,
    },
}
"""What each job has besides JOB_KEYS, and its only values."""

PULL_REQUEST_ENV = {
    "PR_NUMBER": "${{ github.event.pull_request.number }}",
    "PR_HEAD_SHA": "${{ github.event.pull_request.head.sha }}",
    "GITHUB_TOKEN": "${{ github.token }}",
}
STEP_ENV = {
    "pr-evidence": {"PR_BODY": "${{ github.event.pull_request.body }}"},
    "guardrail-paths": PULL_REQUEST_ENV,
    "settings-wiring": PULL_REQUEST_ENV,
    ROLE_CHECK: {
        **PULL_REQUEST_ENV,
        "AZURE_LOGIN": "${{ steps.login.outcome }}",
        "AZURE_SUBSCRIPTION_ID": "${{ secrets.AZURE_SUBSCRIPTION_ID }}",
    },
    REPORT: {
        "GITHUB_TOKEN": "${{ github.token }}",
        "ROLE_CHECK_RESULT": "${{ needs.read-only-role.result }}",
        "ROLE_CHECK_FINDINGS": "${{ needs.read-only-role.outputs.findings }}",
    },
}
"""The only variables a step of each job may set, and their only values."""

SIGN_IN = re.compile(r"azure/login@[0-9a-f]{40}")
SIGN_IN_INPUTS = {
    "client-id": "${{ secrets.AZURE_CLIENT_ID }}",
    "tenant-id": "${{ secrets.AZURE_TENANT_ID }}",
    "subscription-id": "${{ secrets.AZURE_SUBSCRIPTION_ID }}",
}
AFTER_A_FAILED_SIGN_IN = "${{ !cancelled() }}"
"""The one condition a step may have, in the role check alone: it can only run more."""

CONCURRENCY = {
    "group": "guardrail-gate-${{ github.event.pull_request.number || 'main' }}",
    "cancel-in-progress": "${{ github.event_name == 'pull_request_target' }}",
}
TRIGGERS = {"pull_request_target", "schedule", "workflow_dispatch"}
"""The events that the runbook's Actions policy allows for this file (step 26)."""
DAILY = re.compile(r"[0-9]{1,2} [0-9]{1,2} \* \* \*")

CHECKOUT = re.compile(r"actions/checkout@[0-9a-f]{40}")
CHECKOUT_INPUTS = {"ref": "main", "persist-credentials": False}
SCRIPT = re.compile(r"python3 (tools/ci/[a-z_]+\.py)")
REPORT_SCRIPT = """\
mkdir "$RUNNER_TEMP/gate"
for file in gate_github.py report_drift.py; do
  gh api --method GET --header "Accept: application/vnd.github.raw+json" \\
    "repos/$GITHUB_REPOSITORY/contents/tools/ci/$file?ref=main" > "$RUNNER_TEMP/gate/$file"
done
python3 "$RUNNER_TEMP/gate/report_drift.py"
"""
"""The one script that is longer: it fetches main's two files in place of a checkout."""
WORKFLOW_KEYS = {"name", True, "permissions", "concurrency", "jobs"}  # YAML reads `on` as true
JOB_KEYS = {"name", "runs-on", "timeout-minutes", "permissions", "defaults", "steps"}
STEP_KEYS = {"name", "id", "uses", "with", "env", "run"}

CHECKOUT_RULE = "checkout: not main alone, with no token kept"
EXPRESSION_RULE = "expression: outside a step's env"
RUN_RULE = "run: not one of main's scripts alone"
PERMISSIONS_RULE = "permissions: the workflow's own are not empty"
JOB_PERMISSIONS_RULE = "permissions: not exactly what the job needs"
JOB_RULE = "job: a key or a runner that is not allowed, or one missing"
JOB_PARTS_RULE = "job: not its own condition, environment, needs and outputs"
UNKNOWN_JOB_RULE = "job: not on the list"
STEP_RULE = "step: a key that is not allowed"
ENV_RULE = "env: a variable or value that is not allowed"
ACTION_RULE = "action: not one the job may use, at a commit"
SIGN_IN_RULE = "sign-in: not with the environment's three secrets alone"
TRIGGER_RULE = "trigger: not the three events alone"
WORKFLOW_RULE = "workflow: a key that is not allowed, or one missing"


def strings(
    value: object, path: tuple[object, ...] = ()
) -> Iterator[tuple[tuple[object, ...], str]]:
    """Yield every string in a parsed workflow with the keys that lead to it."""
    if isinstance(value, dict):
        for key, each in value.items():
            yield from strings(each, (*path, key))
    elif isinstance(value, list):
        for index, each in enumerate(value):
            yield from strings(each, (*path, index))
    elif isinstance(value, str):
        yield path, value


def expression_allowed(path: tuple[object, ...], value: str) -> bool:
    """Say whether an expression may stand at ``path``. A step's env has a rule of its own."""
    if path[0] == "concurrency":
        return CONCURRENCY.get(str(path[-1])) == value
    if path[0] != "jobs" or len(path) < 3:
        return False
    job = str(path[1])
    if path[2] != "steps":
        return value in [each for _, each in strings(JOB_PARTS.get(job, {}))]
    if path[4] == "env":
        return True
    in_role_check = {("with", name): each for name, each in SIGN_IN_INPUTS.items()}
    in_role_check[("if",)] = AFTER_A_FAILED_SIGN_IN
    return job == ROLE_CHECK and in_role_check.get(tuple(map(str, path[4:]))) == value


def step_findings(job: str, step: Yaml) -> Iterator[str]:
    """Yield what breaks a rule in one step of ``job``."""
    condition = {"if"} if job == ROLE_CHECK and step.get("if") == AFTER_A_FAILED_SIGN_IN else set()
    if set(step) - STEP_KEYS - condition:
        yield STEP_RULE
    if "uses" in step:
        if job == ROLE_CHECK and SIGN_IN.fullmatch(step["uses"]):
            if step.get("with") != SIGN_IN_INPUTS:
                yield SIGN_IN_RULE
        elif job == REPORT or CHECKOUT.fullmatch(step["uses"]) is None:
            yield ACTION_RULE
        elif step.get("with") != CHECKOUT_INPUTS:
            yield CHECKOUT_RULE
    if "run" in step:
        own_script = step["run"] == REPORT_SCRIPT and job == REPORT
        mains_script = SCRIPT.fullmatch(step["run"]) is not None and job != REPORT
        if not own_script and not mains_script:
            yield RUN_RULE
    for name, value in step.get("env", {}).items():
        if STEP_ENV[job].get(name) != value:
            yield ENV_RULE


def trigger_allowed(triggers: Yaml) -> bool:
    """Say whether the file runs on its three events alone, with no input and once a day."""
    if set(triggers) != TRIGGERS or triggers["workflow_dispatch"] is not None:
        return False
    schedule = triggers["schedule"]
    return len(schedule) == 1 and DAILY.fullmatch(schedule[0]["cron"]) is not None


def findings(text: str) -> set[str]:
    """Return the rules that the workflow in ``text`` breaks."""
    workflow: Yaml = yaml.safe_load(text)
    found = set()
    if set(workflow) != WORKFLOW_KEYS:
        found.add(WORKFLOW_RULE)
    if not trigger_allowed(workflow[True]):
        found.add(TRIGGER_RULE)
    if workflow.get("permissions") != {}:
        found.add(PERMISSIONS_RULE)
    for path, value in strings(workflow):
        if "${{" in value and not expression_allowed(path, value):
            found.add(EXPRESSION_RULE)
    for name, job in workflow["jobs"].items():
        if name not in PERMISSIONS:
            found.add(UNKNOWN_JOB_RULE)
            continue
        parts = {key: value for key, value in job.items() if key not in JOB_KEYS}
        if set(job) != JOB_KEYS | set(JOB_PARTS[name]) or job["runs-on"] != "ubuntu-24.04":
            found.add(JOB_RULE)
        elif parts != JOB_PARTS[name]:
            found.add(JOB_PARTS_RULE)
        if job.get("permissions") != PERMISSIONS[name]:
            found.add(JOB_PERMISSIONS_RULE)
        for step in job["steps"]:
            found.update(step_findings(name, step))
    return found


# The real workflow ---------------------------------------------------------------


def test_the_gate_workflow_breaks_no_rule() -> None:
    """REQ-008.1: main's copy judges the pull request, with read permissions and no PR code."""
    assert findings(TEXT) == set()


def test_the_gate_runs_on_every_change_that_matters() -> None:
    """REQ-007.1: a push, a label change or an edited description runs the gate again."""
    workflow = yaml.safe_load(TEXT)
    trigger = workflow[True]["pull_request_target"]
    assert trigger["branches"] == ["main"]
    assert set(trigger["types"]) == {
        "opened",
        "reopened",
        "edited",
        "synchronize",
        "labeled",
        "unlabeled",
        "ready_for_review",
    }
    assert workflow["concurrency"] == CONCURRENCY


@pytest.mark.parametrize(
    ("job", "script", "variables"),
    [
        ("pr-evidence", "tools/ci/check_pr_body.py", {"PR_BODY"}),
        (
            "guardrail-paths",
            "tools/ci/gate_paths.py",
            {"GITHUB_TOKEN", "PR_NUMBER", "PR_HEAD_SHA"},
        ),
        (
            "settings-wiring",
            "tools/ci/gate_settings.py",
            {"GITHUB_TOKEN", "PR_NUMBER", "PR_HEAD_SHA"},
        ),
    ],
)
def test_each_job_reports_under_its_own_name(job: str, script: str, variables: set[str]) -> None:
    """REQ-007.1, REQ-009.1: the ruleset requires checks by these names, so none may change."""
    jobs = yaml.safe_load(TEXT)["jobs"]
    assert set(jobs) == set(PERMISSIONS)
    assert jobs[job]["name"] == job
    checkout, check = jobs[job]["steps"]
    assert "uses" in checkout
    assert check["run"] == f"python3 {script}"
    assert set(check["env"]) == variables


def test_the_role_check_signs_in_and_runs_whatever_the_sign_in_gave() -> None:
    """REQ-013.1, REQ-152.1: it is the one job that signs in, and a failure is still checked."""
    job = yaml.safe_load(TEXT)["jobs"][ROLE_CHECK]
    assert job["name"] == ROLE_CHECK
    checkout, login, check = job["steps"]
    assert CHECKOUT.fullmatch(checkout["uses"])
    assert (login["id"], login["with"]) == ("login", SIGN_IN_INPUTS)
    assert set(login) == {"name", "id", "uses", "with"}  # no condition: a failure fails the job
    assert (check["id"], check["if"]) == ("check", AFTER_A_FAILED_SIGN_IN)
    assert check["run"] == "python3 tools/ci/check_read_only_role.py"
    assert check["env"] == STEP_ENV[ROLE_CHECK]


def test_only_one_job_writes_and_it_sees_no_pull_request() -> None:
    """REQ-013.1, REQ-008.1: report-drift holds its one permission, off pull requests only."""
    jobs = yaml.safe_load(TEXT)["jobs"]
    writers = {
        (name, scope)
        for name, job in jobs.items()
        for scope, level in job["permissions"].items()
        if level != "read"
    }
    assert writers == {(ROLE_CHECK, "id-token"), (REPORT, "issues")}
    (step,) = jobs[REPORT]["steps"]
    assert "uses" not in step
    assert step["env"] == STEP_ENV[REPORT]
    assert "pull_request." not in str(jobs[REPORT])


@pytest.mark.parametrize("command", re.findall(r"run: (python3 \S+)", TEXT))
def test_each_script_fails_closed_on_the_standard_library_alone(command: str) -> None:
    """REQ-008.1: with no packages and no variables, a script starts, fails and says why."""
    script = REPO_ROOT / command.removeprefix("python3 ")
    done = subprocess.run(  # noqa: S603 - the repository's own script, named by its workflow
        [sys.executable, "-S", "-E", str(script)],
        capture_output=True,
        text=True,
        env={"PATH": os.defpath},
        timeout=30,
        check=False,
    )
    assert done.returncode in (1, 2)
    assert "FAIL" in done.stdout or "failed" in done.stdout
    assert done.stderr == ""


@pytest.mark.parametrize("answers", [True, False])
def test_the_report_runs_from_mains_two_files_alone(answers: bool, tmp_path: Path) -> None:
    """REQ-013.1: the job's own script fetches what it needs, and stops when it cannot.

    A fake ``gh`` answers with this checkout's files. The report then starts with no
    variable set, so it fails on the first one before it reaches a network.
    """
    tools = {
        "gh": f'file="${{6##*/}}"\ncat "{REPO_ROOT}/tools/ci/${{file%%\\?*}}"\n',
        "python3": f'exec "{sys.executable}" -S -E "$@"\n',
    }
    if not answers:
        tools["gh"] = "exit 1\n"
    (tmp_path / "bin").mkdir()
    for name, body in tools.items():
        tool = tmp_path / "bin" / name
        tool.write_text(f"#!/bin/sh\n{body}", encoding="utf-8")
        tool.chmod(0o755)
    (step,) = yaml.safe_load(TEXT)["jobs"][REPORT]["steps"]
    done = subprocess.run(  # noqa: S603 - the workflow's own script, as the runner starts it
        ["/bin/bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", step["run"]],
        capture_output=True,
        text=True,
        env={
            "PATH": f"{tmp_path / 'bin'}:{os.defpath}",
            "RUNNER_TEMP": str(tmp_path),
            "GITHUB_REPOSITORY": "example-owner/example-repo",
        },
        timeout=30,
        check=False,
    )
    assert done.stderr == ""
    if answers:
        assert done.returncode == 2
        assert done.stdout.startswith("report-drift: FAIL: ")
        assert "ROLE_CHECK_RESULT" in done.stdout
    else:
        assert done.returncode == 1
        assert done.stdout == ""


def test_the_body_check_prints_nothing_of_the_body() -> None:
    """REQ-008.1: the description reaches a privileged job, and never its output."""
    body = f"## AI involvement\n{INJECTION}\nRequirements: {INJECTION}\n- AI wrote: {INJECTION}"
    done = subprocess.run(  # noqa: S603 - the repository's own script
        [sys.executable, str(REPO_ROOT / "tools" / "ci" / "check_pr_body.py")],
        capture_output=True,
        text=True,
        env={"PR_BODY": body},
        timeout=30,
        check=False,
    )
    assert done.returncode == 1
    assert "::" not in done.stdout + done.stderr
    assert "##[" not in done.stdout + done.stderr


# Fixtures that each break one rule -----------------------------------------------

REF = "          ref: main\n"
KEEP = "          persist-credentials: false\n"
RUN = "        run: python3 tools/ci/check_pr_body.py\n"
BODY = "          PR_BODY: ${{ github.event.pull_request.body }}\n"
JOB_READS = "      contents: read\n      pull-requests: read\n"
JOB = "    timeout-minutes: 5\n"
STEP = "      - name: Check out main\n"
PIN = re.search(r"actions/checkout@\S+", TEXT)
assert PIN is not None

IF_PULL_REQUEST = "    if: ${{ github.event_name == 'pull_request_target' }}\n"
ENVIRONMENT = "    environment: guardrail-checks\n"
OIDC = "      id-token: write\n"
LOGIN_PIN = re.search(r"azure/login@\S+", TEXT)
assert LOGIN_PIN is not None
LOGIN_ID = "          client-id: ${{ secrets.AZURE_CLIENT_ID }}\n"
LOGIN_STEP = "        id: login\n"
CHECK_IF = "        if: ${{ !cancelled() }}\n"
CHECK_RUN = "        run: python3 tools/ci/check_read_only_role.py\n"
REPORT_IF = "    if: ${{ always() && github.event_name != 'pull_request_target' }}\n"
REPORT_WRITES = "      issues: write\n"
REPORT_RESULT = "          ROLE_CHECK_RESULT: ${{ needs.read-only-role.result }}\n"
REPORT_RUN = '          python3 "$RUNNER_TEMP/gate/report_drift.py"\n'
REPORT_STEP = "      - name: Open, update or close the drift issue\n"
CRON = '    - cron: "23 5 * * *"\n'


@pytest.mark.parametrize(
    ("old", "new", "broken"),
    [
        # No checkout of a pull request's ref, however it is written.
        (REF, "          ref: refs/pull/7/merge\n", {CHECKOUT_RULE}),
        (
            REF,
            "          ref: ${{ github.event.pull_request.head.sha }}\n",
            {CHECKOUT_RULE, EXPRESSION_RULE},
        ),
        (REF, "          ref: ${{ github.head_ref }}\n", {CHECKOUT_RULE, EXPRESSION_RULE}),
        (REF, REF + "          repository: example-fork/example-repo\n", {CHECKOUT_RULE}),
        (REF, REF + "          allow-unsafe-pr-checkout: true\n", {CHECKOUT_RULE}),
        (KEEP, "          persist-credentials: true\n", {CHECKOUT_RULE}),
        (KEEP, "", {CHECKOUT_RULE}),
        (RUN, "        run: gh pr checkout 7\n", {RUN_RULE}),
        (RUN, "        run: git fetch origin refs/pull/7/head\n", {RUN_RULE}),
        # No event text in a script, or anywhere else but a step's env.
        (
            RUN,
            "        run: echo '${{ github.event.pull_request.title }}'\n",
            {RUN_RULE, EXPRESSION_RULE},
        ),
        (RUN, "        run: pip install x && python3 tools/ci/check_pr_body.py\n", {RUN_RULE}),
        (
            STEP,
            "      - name: ${{ github.event.pull_request.title }}\n",
            {EXPRESSION_RULE},
        ),
        (JOB, JOB + "    env:\n      X: ${{ github.head_ref }}\n", {JOB_RULE, EXPRESSION_RULE}),
        (BODY, "          PR_BODY: ${{ github.event.pull_request.title }}\n", {ENV_RULE}),
        (BODY, BODY + "          KEY: ${{ secrets.EXAMPLE }}\n", {ENV_RULE}),
        (BODY, BODY + "          BASH_ENV: tools/ci/x.sh\n", {ENV_RULE}),
        # No permission beyond what each job needs.
        (JOB_READS, JOB_READS + "      issues: write\n", {JOB_PERMISSIONS_RULE}),
        (JOB_READS, "      contents: write\n      pull-requests: read\n", {JOB_PERMISSIONS_RULE}),
        (JOB_READS, JOB_READS + "      id-token: write\n", {JOB_PERMISSIONS_RULE}),
        ("    permissions:\n" + JOB_READS, "    permissions: write-all\n", {JOB_PERMISSIONS_RULE}),
        ("permissions: {}\n", "permissions: read-all\n", {PERMISSIONS_RULE}),
        (
            "  pr-evidence:\n    name",
            "  another-job:\n    name",
            {UNKNOWN_JOB_RULE, EXPRESSION_RULE},
        ),
        # Nothing else that would run other code, or let a job pass without its check.
        (PIN[0], "actions/checkout@v5", {ACTION_RULE}),
        (PIN[0], "example/setup@" + "a" * 40, {ACTION_RULE}),
        (JOB, JOB + "    container: example/image\n", {JOB_RULE}),
        (IF_PULL_REQUEST, "    if: false\n", {JOB_PARTS_RULE}),
        (IF_PULL_REQUEST, "", {JOB_RULE}),
        (
            IF_PULL_REQUEST,
            "    if: ${{ github.event.pull_request.title != 'x' }}\n",
            {JOB_PARTS_RULE, EXPRESSION_RULE},
        ),
        (JOB, JOB + "    continue-on-error: true\n", {JOB_RULE}),
        ("ubuntu-24.04", "self-hosted", {JOB_RULE}),
        (RUN, RUN + "        continue-on-error: true\n", {STEP_RULE}),
        (RUN, RUN + "        if: false\n", {STEP_RULE}),
        (RUN, RUN + CHECK_IF, {STEP_RULE, EXPRESSION_RULE}),
        ("permissions: {}\n", "permissions: {}\nenv:\n  PYTHONPATH: x\n", {WORKFLOW_RULE}),
        # No other event, no input to a manual run, and no check that stops being daily.
        ("on:\n", "on:\n  pull_request:\n", {TRIGGER_RULE}),
        ("on:\n", "on:\n  push:\n", {TRIGGER_RULE}),
        (
            "  workflow_dispatch:\n",
            "  workflow_dispatch:\n    inputs:\n      ref:\n        type: string\n",
            {TRIGGER_RULE},
        ),
        (CRON, '    - cron: "23 5 1 * *"\n', {TRIGGER_RULE}),
        ("  schedule:\n", "  workflow_call:\n", {TRIGGER_RULE}),
        # One job signs in to Azure, in its environment, with its three secrets.
        (JOB, JOB + ENVIRONMENT, {JOB_RULE}),
        (ENVIRONMENT, "", {JOB_RULE}),
        (ENVIRONMENT, "    environment: terraform-plan\n", {JOB_PARTS_RULE}),
        (OIDC, "", {JOB_PERMISSIONS_RULE}),
        (OIDC, OIDC + REPORT_WRITES, {JOB_PERMISSIONS_RULE}),
        (PIN[0], LOGIN_PIN[0], {ACTION_RULE}),
        (LOGIN_PIN[0], "azure/login@v3", {ACTION_RULE}),
        (LOGIN_ID, "          creds: ${{ secrets.AZURE }}\n", {SIGN_IN_RULE, EXPRESSION_RULE}),
        (LOGIN_ID, LOGIN_ID + "          allow-no-subscriptions: true\n", {SIGN_IN_RULE}),
        (LOGIN_STEP, LOGIN_STEP + "        continue-on-error: true\n", {STEP_RULE}),
        (CHECK_IF, "        if: ${{ success() }}\n", {STEP_RULE, EXPRESSION_RULE}),
        (CHECK_RUN, "        run: az account show\n", {RUN_RULE}),
        # One job writes issues, with no checkout, no OIDC token and no pull request.
        (REPORT_IF, "    if: ${{ always() }}\n", {JOB_PARTS_RULE, EXPRESSION_RULE}),
        (REPORT_WRITES, REPORT_WRITES + "      contents: read\n", {JOB_PERMISSIONS_RULE}),
        (REPORT_WRITES, REPORT_WRITES + OIDC, {JOB_PERMISSIONS_RULE}),
        (REPORT_STEP, f"      - uses: {PIN[0]}\n{REPORT_STEP}", {ACTION_RULE}),
        (REPORT_STEP, f"      - uses: {LOGIN_PIN[0]}\n{REPORT_STEP}", {ACTION_RULE}),
        (REPORT_RESULT, REPORT_RESULT + BODY, {ENV_RULE}),
        (REPORT_RUN, REPORT_RUN + "          gh issue list\n", {RUN_RULE}),
        ("$file?ref=main", "$file?ref=other", {RUN_RULE}),
    ],
)
def test_a_fixture_that_breaks_one_rule_is_found(old: str, new: str, broken: set[str]) -> None:
    """REQ-008.1, REQ-152.1: each edit is caught by the rule it breaks, and by no unrelated one.

    Event text outside a step's env breaks that rule and the rule of the field it is in.
    """
    assert old in TEXT
    assert findings(TEXT.replace(old, new, 1)) == broken
