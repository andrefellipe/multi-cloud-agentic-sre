"""A lint of .github/workflows/guardrail-gate.yml, the privileged gate (plan Step 33).

The workflow runs on ``pull_request_target``: it holds a token while it handles a pull
request whose content is untrusted (REQ-008.1, BR6.1). The lint is a list of what its
jobs may do, not of what they may not, so anything new in the file fails here until
it is added on purpose:

- a job checks out ``main`` and nothing else, and leaves no token in git;
- it runs one of ``main``'s Python scripts, with no expression in the command;
- a value from the event reaches a script only through the step's ``env``;
- it holds the permissions listed for it, and the workflow itself holds none.

The lint runs on the real workflow, which must pass, and on fixtures. Each fixture is
the real workflow with one edit that breaks one rule.
"""

import os
import re
import subprocess
import sys
from collections.abc import Iterator
from typing import Any

import pytest
import yaml

from tests.u2.gate_fakes import INJECTION
from tests.u2.support import REPO_ROOT

WORKFLOW = REPO_ROOT / ".github" / "workflows" / "guardrail-gate.yml"
TEXT = WORKFLOW.read_text(encoding="utf-8")

Yaml = dict[Any, Any]

READ_PULL_REQUEST = {"contents": "read", "pull-requests": "read"}
PERMISSIONS = {
    "pr-evidence": READ_PULL_REQUEST,
    "guardrail-paths": READ_PULL_REQUEST,
    "settings-wiring": READ_PULL_REQUEST,
}
"""What each job may hold. A job that is not here may not be in the workflow."""

STEP_ENV = {
    "PR_BODY": "${{ github.event.pull_request.body }}",
    "PR_NUMBER": "${{ github.event.pull_request.number }}",
    "PR_HEAD_SHA": "${{ github.event.pull_request.head.sha }}",
    "GITHUB_TOKEN": "${{ github.token }}",
}
"""The only variables a step may set, and their only values."""

CONCURRENCY_GROUP = "guardrail-gate-${{ github.event.pull_request.number }}"
CHECKOUT = re.compile(r"actions/checkout@[0-9a-f]{40}")
CHECKOUT_INPUTS = {"ref": "main", "persist-credentials": False}
SCRIPT = re.compile(r"python3 (tools/ci/[a-z_]+\.py)")
WORKFLOW_KEYS = {"name", True, "permissions", "concurrency", "jobs"}  # YAML reads `on` as true
JOB_KEYS = {"name", "runs-on", "timeout-minutes", "permissions", "defaults", "steps"}
STEP_KEYS = {"name", "uses", "with", "env", "run"}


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


def step_findings(step: Yaml) -> Iterator[str]:
    """Yield what breaks a rule in one step."""
    if set(step) - STEP_KEYS:
        yield "step: a key that is not allowed"
    if "uses" in step:
        if CHECKOUT.fullmatch(step["uses"]) is None:
            yield "action: not actions/checkout at a commit"
        if step.get("with") != CHECKOUT_INPUTS:
            yield "checkout: not main alone, with no token kept"
    if "run" in step and SCRIPT.fullmatch(step["run"]) is None:
        yield "run: not one of main's scripts alone"
    for name, value in step.get("env", {}).items():
        if STEP_ENV.get(name) != value:
            yield "env: a variable or value that is not allowed"


def findings(text: str) -> set[str]:
    """Return the rules that the workflow in ``text`` breaks."""
    workflow: Yaml = yaml.safe_load(text)
    found = set()
    if set(workflow) != WORKFLOW_KEYS:
        found.add("workflow: a key that is not allowed, or one missing")
    if set(workflow[True]) != {"pull_request_target"}:
        found.add("trigger: not pull_request_target alone")
    if workflow.get("permissions") != {}:
        found.add("permissions: the workflow's own are not empty")
    for path, value in strings(workflow):
        in_step_env = len(path) == 6 and path[0] == "jobs" and path[4] == "env"
        in_group = path == ("concurrency", "group") and value == CONCURRENCY_GROUP
        if "${{" in value and not in_step_env and not in_group:
            found.add("expression: outside a step's env")
    for name, job in workflow["jobs"].items():
        if set(job) != JOB_KEYS or job["runs-on"] != "ubuntu-24.04":
            found.add("job: a key or a runner that is not allowed, or one missing")
        if name not in PERMISSIONS or job.get("permissions") != PERMISSIONS[name]:
            found.add("permissions: not exactly what the job needs")
        for step in job["steps"]:
            found.update(step_findings(step))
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
    assert workflow["concurrency"] == {"group": CONCURRENCY_GROUP, "cancel-in-progress": True}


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

CHECKOUT_RULE = "checkout: not main alone, with no token kept"
EXPRESSION_RULE = "expression: outside a step's env"
RUN_RULE = "run: not one of main's scripts alone"
JOB_PERMISSIONS_RULE = "permissions: not exactly what the job needs"
JOB_RULE = "job: a key or a runner that is not allowed, or one missing"
STEP_RULE = "step: a key that is not allowed"
ENV_RULE = "env: a variable or value that is not allowed"
ACTION_RULE = "action: not actions/checkout at a commit"
WORKFLOW_RULE = "workflow: a key that is not allowed, or one missing"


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
        (
            "permissions: {}\n",
            "permissions: read-all\n",
            {"permissions: the workflow's own are not empty"},
        ),
        ("  pr-evidence:\n    name", "  another-job:\n    name", {JOB_PERMISSIONS_RULE}),
        # Nothing else that would run other code, or let a job pass without its check.
        (PIN[0], "actions/checkout@v5", {ACTION_RULE}),
        (PIN[0], "example/setup@" + "a" * 40, {ACTION_RULE}),
        (JOB, JOB + "    container: example/image\n", {JOB_RULE}),
        (JOB, JOB + "    if: false\n", {JOB_RULE}),
        (JOB, JOB + "    continue-on-error: true\n", {JOB_RULE}),
        ("ubuntu-24.04", "self-hosted", {JOB_RULE}),
        (RUN, RUN + "        continue-on-error: true\n", {STEP_RULE}),
        (RUN, RUN + "        if: false\n", {STEP_RULE}),
        ("permissions: {}\n", "permissions: {}\nenv:\n  PYTHONPATH: x\n", {WORKFLOW_RULE}),
        ("on:\n", "on:\n  pull_request:\n", {"trigger: not pull_request_target alone"}),
    ],
)
def test_a_fixture_that_breaks_one_rule_is_found(old: str, new: str, broken: set[str]) -> None:
    """REQ-008.1: each edit is caught by the rule it breaks, and by no unrelated one.

    Event text outside a step's env breaks that rule and the rule of the field it is in.
    """
    assert old in TEXT
    assert findings(TEXT.replace(old, new, 1)) == broken
