"""Tests of u2's two CI identities in ``infra/azure/bootstrap.sh`` (u2 plan Step 26; SD-17).

Each test runs the real script with fake ``az``, ``gh`` and ``sleep`` first on
``PATH`` (``tests/u2/bootstrap_fakes.py``). The fakes record every call and
answer from a state file under ``tmp_path``, so no test reaches Azure, Entra or
GitHub. The six prompts of the script's step 3 are answered with Enter: the
fake App Configuration store already holds each value.

On macOS the script runs under the system's bash 3.2, as it does for you.
"""

import copy
import json
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from tests.u2 import bootstrap_fakes as fakes
from tests.u2.support import REPO_ROOT

SCRIPT = REPO_ROOT / "infra" / "azure" / "bootstrap.sh"
FAKES = REPO_ROOT / "tests" / "u2" / "bootstrap_fakes.py"
PERMANENT = REPO_ROOT / "infra" / "azure" / "permanent"
RUNBOOK = "docs/runbooks/u2-coding-agent-guardrails.md"

REVIEW_FOUNDRY_NAME = fakes.foundry_name(fakes.REVIEW_FOUNDRY_PREFIX)
REVIEW_FOUNDRY_ID = fakes.foundry_id(fakes.REVIEW_FOUNDRY_PREFIX)
SHARED_FOUNDRY_NAME = fakes.foundry_name(fakes.SHARED_FOUNDRY_PREFIX)
SHARED_FOUNDRY_ID = fakes.foundry_id(fakes.SHARED_FOUNDRY_PREFIX)

ROLE_CHECK = "sre-lab-ci-role-check"
REVIEW = "sre-lab-ci-claude-review"
ROLE_CHECK_ROLE = "sre-lab-ci-role-check-reader"
REVIEW_ROLE = "Cognitive Services User"
GUARDRAIL_CHECKS = "guardrail-checks"
CLAUDE_REVIEW = "claude-review"
GRAPH_PERMISSIONS = ("GroupMember.Read.All", "RoleManagement.Read.Directory")
ROLE_ACTIONS = [
    "Microsoft.Authorization/roleDefinitions/read",
    "Microsoft.Authorization/roleAssignments/read",
    "Microsoft.Resources/subscriptions/read",
]
GROUP_SCOPE = fakes.MANAGEMENT_GROUPS + fakes.MANAGEMENT_GROUP
ROOT_SCOPE = fakes.MANAGEMENT_GROUPS + fakes.TENANT_ID
REPO = f"repos/{fakes.REPOSITORY}"
ANSWERS = "\n" * 6
"""Enter at each of step 3's six prompts."""

# The words of an az call that changes something; any gh secret set does too.
WRITE_WORDS = frozenset(
    {"create", "update", "add", "admin-consent", "register", "set", "delete", "reset"}
)
# What would give an app or a service principal a secret or a certificate.
CREDENTIAL_WORDS = frozenset({"reset", "create-for-rbac"})
CREDENTIAL_FLAGS = frozenset(
    {
        "--password",
        "--create-cert",
        "--cert",
        "--keyvault",
        "--key-value",
        "--key-type",
        "--key-usage",
        "--years",
        "--end-date",
        "--append",
    }
)


@dataclass(frozen=True)
class Call:
    """One recorded call of a fake: the tool, its arguments, and what it read on stdin."""

    tool: str
    argv: tuple[str, ...]
    stdin: str | None

    @property
    def parsed(self) -> fakes.Parsed:
        return fakes.parse(self.argv)

    @property
    def words(self) -> tuple[str, ...]:
        return self.parsed.words

    def flag(self, name: str) -> str:
        return self.parsed.flag(name)

    @property
    def writes(self) -> bool:
        if self.tool == "gh":
            return self.words[:2] == ("secret", "set")
        return self.tool == "az" and bool(WRITE_WORDS & set(self.words))


@dataclass(frozen=True)
class Run:
    """One run of the script: its exit, its output, its calls, and the state after it."""

    result: subprocess.CompletedProcess[str]
    calls: list[Call]
    state: fakes.State

    @property
    def output(self) -> str:
        return self.result.stdout + self.result.stderr

    def position(self, tool: str, *words: str, **flags: str) -> int:
        """The index of the first call of ``tool`` with ``words`` and these flag values.

        A flag is named by its keyword: ``display_name`` stands for ``--display-name``.
        """
        for index, call in enumerate(self.calls):
            if (
                call.tool == tool
                and call.words[: len(words)] == words
                and all(call.flag(_flag(key)) == value for key, value in flags.items())
            ):
                return index
        raise AssertionError(f"no call: {tool} {' '.join(words)} {flags}")


def _flag(keyword: str) -> str:
    return "--" + keyword.replace("_", "-")


class Lab:
    """The fakes' state and executables for one test, under its ``tmp_path``."""

    def __init__(self, root: Path, jq: str) -> None:
        self.root = root
        self.bin = root / "bin"
        self.home = root / "home"
        self.state_file = root / "state.json"
        self.log = root / "calls.jsonl"
        self.jq = jq
        self.bin.mkdir()
        self.home.mkdir()
        for tool in ("az", "gh", "sleep"):
            wrapper = self.bin / tool
            wrapper.write_text(
                f"#!/bin/sh\nexec '{fakes_python()}' -I '{FAKES}' {tool} \"$@\"\n", "utf-8"
            )
            wrapper.chmod(0o755)
        self.state = fakes.default_state()

    def run(self) -> Run:
        """Run the script once against the current state, and keep the state it leaves."""
        self.state_file.write_text(json.dumps(self.state), "utf-8")
        self.log.write_text("", "utf-8")
        env = {
            "PATH": f"{self.bin}{os.pathsep}/usr/bin{os.pathsep}/bin",
            "HOME": str(self.home),
            "LANG": "C",
            "FAKE_STATE": str(self.state_file),
            "FAKE_LOG": str(self.log),
            "FAKE_JQ": self.jq,
        }
        result = subprocess.run(  # noqa: S603 - the repository's own script, with fakes on PATH
            [str(SCRIPT)],
            input=ANSWERS,
            capture_output=True,
            text=True,
            cwd=self.root,
            env=env,
            timeout=120,
            check=False,
        )
        self.state = json.loads(self.state_file.read_text("utf-8"))
        calls = [
            Call(entry["tool"], tuple(entry["argv"]), entry["stdin"])
            for entry in map(json.loads, self.log.read_text("utf-8").splitlines())
        ]
        return Run(result, calls, self.state)

    @property
    def github(self) -> dict[str, Any]:
        found: dict[str, Any] = self.state["github"]
        return found


def fakes_python() -> str:
    """The interpreter that runs the tests, which runs the fakes too."""
    return sys.executable


@pytest.fixture(scope="module")
def jq() -> str:
    found = shutil.which("jq")
    if found is None:
        pytest.skip("jq is not installed; the fake gh runs the script's --jq expressions with it")
    return found


@pytest.fixture
def lab(tmp_path: Path, jq: str) -> Lab:
    """A fresh lab: the environments are right, and neither CI identity exists yet."""
    return Lab(tmp_path, jq)


@pytest.fixture(scope="module")
def first_run(tmp_path_factory: pytest.TempPathFactory, jq: str) -> Run:
    """One first run on a fresh lab, shared by the tests that read it or start after it.

    A test that starts after it copies its state (``after``) and never changes it.
    """
    return Lab(tmp_path_factory.mktemp("first-run"), jq).run()


def after(lab: Lab, first_run: Run) -> Lab:
    """``lab`` as the shared first run left it."""
    lab.state = copy.deepcopy(first_run.state)
    return lab


def completed(run: Run) -> None:
    """Assert that the script ran to its end, waiting for nothing."""
    assert run.result.returncode == 0, run.output
    assert run.result.stdout.rstrip().endswith("bootstrap: complete"), run.output
    assert not [call for call in run.calls if call.tool == "sleep"]


def stopped(run: Run, *messages: str) -> None:
    """Assert that the script stopped, saying each of ``messages``, without waiting."""
    assert run.result.returncode == 1, run.output
    for message in messages:
        assert message in run.result.stderr, run.output
    assert "bootstrap: complete" not in run.result.stdout
    assert not [call for call in run.calls if call.tool == "sleep"]


def identity_writes(run: Run) -> list[tuple[str, str]]:
    """The writes of ``run`` that touch the two CI identities, secrets aside, in order."""
    names = {fakes.app_id(name): name for name in (ROLE_CHECK, REVIEW)}
    principals = {fakes.principal_id(name): name for name in (ROLE_CHECK, REVIEW)}
    found: list[tuple[str, str]] = []
    for call in run.calls:
        if call.tool != "az" or not call.writes:
            continue
        what = " ".join(call.words)
        if call.words == ("ad", "app", "create") and call.flag("--display-name") in names.values():
            found.append((what, call.flag("--display-name")))
        elif call.words[:2] == ("ad", "app") or call.words == ("ad", "sp", "create"):
            if call.flag("--id") in names:
                found.append((what, names[call.flag("--id")]))
        elif call.words[:2] == ("role", "definition"):
            definition = json.loads(call.flag("--role-definition"))
            if definition["Name"] == ROLE_CHECK_ROLE:
                found.append((what, ROLE_CHECK_ROLE))
        elif call.words[:2] == ("role", "assignment"):
            principal = call.flag("--assignee-object-id")
            if principal in principals:
                found.append((what, f"{principals[principal]} {call.flag('--role')}"))
    return found


def assignments(state: fakes.State, name: str, role: str) -> list[str]:
    """The scopes at which the identity ``name`` holds ``role``."""
    return [
        assignment["scope"]
        for assignment in state["role_assignments"]
        if assignment["principalId"] == fakes.principal_id(name) and assignment["role"] == role
    ]


FIRST_RUN_WRITES = [
    ("ad app create", ROLE_CHECK),
    ("ad sp create", ROLE_CHECK),
    ("ad app federated-credential create", ROLE_CHECK),
    ("role definition create", ROLE_CHECK_ROLE),
    ("role assignment create", f"{ROLE_CHECK} {ROLE_CHECK_ROLE}"),
    ("ad app permission add", ROLE_CHECK),
    ("ad app permission add", ROLE_CHECK),
    ("ad app permission admin-consent", ROLE_CHECK),
    ("ad app create", REVIEW),
    ("ad sp create", REVIEW),
    ("ad app federated-credential create", REVIEW),
    ("role assignment create", f"{REVIEW} {REVIEW_ROLE}"),
]


def test_first_run_creates_both_identities_after_the_checks(first_run: Run) -> None:
    """The checks come first, then each identity, its credential, its access and its secrets.

    REQ-152.1: each identity signs in only through one federated credential, for its
    own environment. REQ-013.3: the role-check identity reads role definitions and
    assignments at the management group above the subscription, and Graph's group
    memberships and directory roles. REQ-074.1: the review identity holds Cognitive
    Services User on the review's own Foundry resource, whose name its environment holds.
    """
    run = first_run
    completed(run)

    first_write = next(index for index, call in enumerate(run.calls) if call.writes)
    environments = f"{REPO}/environments"
    checks = [
        run.position("gh", "api", f"{environments}/terraform-plan"),
        run.position("gh", "api", f"{environments}/{GUARDRAIL_CHECKS}"),
        run.position("gh", "api", f"{environments}/{GUARDRAIL_CHECKS}/deployment-branch-policies"),
        run.position("gh", "api", f"{environments}/{CLAUDE_REVIEW}"),
        run.position("az", "rest", method="post"),
    ]
    assert checks == sorted(checks)
    assert checks[-1] < first_write
    assert run.position("az", "ad", "app", "create", display_name="sre-lab-ci-plan") < run.position(
        "az", "ad", "app", "create", display_name=ROLE_CHECK
    )
    assert identity_writes(run) == FIRST_RUN_WRITES
    last_role_check_write = run.position(
        "az", "ad", "app", "permission", "admin-consent", id=fakes.app_id(ROLE_CHECK)
    )
    role_check_secret = run.position("gh", "secret", "set", env=GUARDRAIL_CHECKS)
    review_app = run.position("az", "ad", "app", "create", display_name=REVIEW)
    review_role = run.position("az", "role", "assignment", "create", role=REVIEW_ROLE)
    review_secret = run.position("gh", "secret", "set", env=CLAUDE_REVIEW)
    assert last_role_check_write < role_check_secret < review_app < review_role < review_secret

    state = run.state
    for name, environment in ((ROLE_CHECK, GUARDRAIL_CHECKS), (REVIEW, CLAUDE_REVIEW)):
        credentials = state["apps"][name]["federated"]
        assert list(credentials) == [f"github-{environment}"]
        credential = credentials[f"github-{environment}"]
        assert credential["subject"] == f"repo:{fakes.REPOSITORY}:environment:{environment}"
        assert credential["issuer"] == "https://token.actions.githubusercontent.com"
        assert credential["audiences"] == ["api://AzureADTokenExchange"]
    role = state["role_definitions"][ROLE_CHECK_ROLE]
    assert sorted(role["actions"]) == sorted(ROLE_ACTIONS)
    assert role["notActions"] == role["dataActions"] == role["notDataActions"] == []
    assert role["assignableScopes"] == [GROUP_SCOPE]
    assert assignments(state, ROLE_CHECK, ROLE_CHECK_ROLE) == [GROUP_SCOPE]
    granted = state["service_principals"][fakes.app_id(ROLE_CHECK)]["granted"]
    assert sorted(granted) == sorted(fakes.graph_role_id(name) for name in GRAPH_PERMISSIONS)
    assert assignments(state, REVIEW, REVIEW_ROLE) == [REVIEW_FOUNDRY_ID]
    assert state["secrets"] == {
        GUARDRAIL_CHECKS: {
            "AZURE_CLIENT_ID": fakes.app_id(ROLE_CHECK),
            "AZURE_TENANT_ID": fakes.TENANT_ID,
            "AZURE_SUBSCRIPTION_ID": fakes.SUBSCRIPTION_ID,
        },
        CLAUDE_REVIEW: {
            "AZURE_CLIENT_ID": fakes.app_id(REVIEW),
            "AZURE_TENANT_ID": fakes.TENANT_ID,
            "AZURE_SUBSCRIPTION_ID": fakes.SUBSCRIPTION_ID,
            "ANTHROPIC_FOUNDRY_RESOURCE": REVIEW_FOUNDRY_NAME,
        },
    }


def test_rerun_creates_nothing_twice(lab: Lab, first_run: Run) -> None:
    """A second run finds both identities complete and changes none of them (REQ-152.1).

    The secrets are written again, with the same values, since a secret cannot be read
    back to compare. The fakes also fail on any create of something that exists.
    """
    completed(first_run)
    before = copy.deepcopy(after(lab, first_run).state)
    run = lab.run()
    completed(run)
    assert identity_writes(run) == []
    for key in ("apps", "service_principals", "role_definitions", "secrets"):
        assert run.state[key] == before[key], key
    assert assignments(run.state, ROLE_CHECK, ROLE_CHECK_ROLE) == [GROUP_SCOPE]
    assert assignments(run.state, REVIEW, REVIEW_ROLE) == [REVIEW_FOUNDRY_ID]


def _drop_credential(state: fakes.State) -> None:
    state["apps"][ROLE_CHECK]["federated"].clear()


def _move_subject(state: fakes.State) -> None:
    credential = state["apps"][REVIEW]["federated"][f"github-{CLAUDE_REVIEW}"]
    credential["subject"] = f"repo:{fakes.REPOSITORY}:ref:refs/heads/main"


def _widen_role(state: fakes.State) -> None:
    state["role_definitions"][ROLE_CHECK_ROLE]["actions"].append("Microsoft.Authorization/*")


def _drop_group_assignment(state: fakes.State) -> None:
    state["role_assignments"] = [
        item for item in state["role_assignments"] if item["role"] != ROLE_CHECK_ROLE
    ]


def _drop_grant(state: fakes.State) -> None:
    state["service_principals"][fakes.app_id(ROLE_CHECK)]["granted"].pop()


def _drop_request(state: fakes.State) -> None:
    state["apps"][ROLE_CHECK]["requested"].pop()
    state["service_principals"][fakes.app_id(ROLE_CHECK)]["granted"].pop()


def _drop_review_role(state: fakes.State) -> None:
    state["role_assignments"] = [
        item for item in state["role_assignments"] if item["role"] != REVIEW_ROLE
    ]


@pytest.mark.parametrize(
    ("damage", "repair"),
    [
        (_drop_credential, [("ad app federated-credential create", ROLE_CHECK)]),
        (_move_subject, [("ad app federated-credential update", REVIEW)]),
        (_widen_role, [("role definition update", ROLE_CHECK_ROLE)]),
        (_drop_group_assignment, [("role assignment create", f"{ROLE_CHECK} {ROLE_CHECK_ROLE}")]),
        (_drop_grant, [("ad app permission admin-consent", ROLE_CHECK)]),
        (
            _drop_request,
            [
                ("ad app permission add", ROLE_CHECK),
                ("ad app permission admin-consent", ROLE_CHECK),
            ],
        ),
        (_drop_review_role, [("role assignment create", f"{REVIEW} {REVIEW_ROLE}")]),
    ],
    ids=[
        "missing-credential",
        "credential-subject",
        "widened-role",
        "missing-group-assignment",
        "missing-graph-grant",
        "missing-graph-request",
        "missing-foundry-role",
    ],
)
def test_rerun_repairs_what_is_missing_and_changes_nothing_else(
    lab: Lab,
    first_run: Run,
    damage: Callable[[fakes.State], None],
    repair: list[tuple[str, str]],
) -> None:
    """A re-run makes exactly the one repair, and the identities end as a first run leaves them.

    REQ-013.3 (the role-check role, its assignment and its Graph permissions), REQ-074.1
    (the review identity's role) and REQ-152.1 (one federated credential, for its
    environment).
    """
    completed(first_run)
    whole = copy.deepcopy(after(lab, first_run).state)
    damage(lab.state)
    run = lab.run()
    completed(run)
    assert identity_writes(run) == repair
    for key in ("apps", "role_definitions", "secrets"):
        assert run.state[key] == whole[key], key
    granted = run.state["service_principals"][fakes.app_id(ROLE_CHECK)]["granted"]
    assert sorted(granted) == sorted(fakes.graph_role_id(name) for name in GRAPH_PERMISSIONS)
    assert assignments(run.state, ROLE_CHECK, ROLE_CHECK_ROLE) == [GROUP_SCOPE]
    assert assignments(run.state, REVIEW, REVIEW_ROLE) == [REVIEW_FOUNDRY_ID]


def _no_guardrail_checks(github: dict[str, Any]) -> None:
    del github[f"{REPO}/environments/{GUARDRAIL_CHECKS}"]
    del github[f"{REPO}/environments/{GUARDRAIL_CHECKS}/deployment-branch-policies"]


def _all_branches(github: dict[str, Any]) -> None:
    github[f"{REPO}/environments/{GUARDRAIL_CHECKS}"]["deployment_branch_policy"] = None


def _protected_branches(github: dict[str, Any]) -> None:
    github[f"{REPO}/environments/{GUARDRAIL_CHECKS}"]["deployment_branch_policy"] = {
        "protected_branches": True,
        "custom_branch_policies": False,
    }


def _policies(*policies: tuple[str, str]) -> Callable[[dict[str, Any]], None]:
    def change(github: dict[str, Any]) -> None:
        path = f"{REPO}/environments/{GUARDRAIL_CHECKS}/deployment-branch-policies"
        github[path] = fakes.branch_policies(*policies)

    return change


def _no_claude_review(github: dict[str, Any]) -> None:
    del github[f"{REPO}/environments/{CLAUDE_REVIEW}"]


@pytest.mark.parametrize(
    ("change", "environment", "problem"),
    [
        (_no_guardrail_checks, GUARDRAIL_CHECKS, "does not exist"),
        (_all_branches, GUARDRAIL_CHECKS, "does not limit its deployment branches to main"),
        (_protected_branches, GUARDRAIL_CHECKS, "does not limit its deployment branches to main"),
        (_policies(), GUARDRAIL_CHECKS, "must admit the branch main and nothing else"),
        (_policies(("branch", "release")), GUARDRAIL_CHECKS, "must admit the branch main"),
        (
            _policies(("branch", "main"), ("branch", "feature/*")),
            GUARDRAIL_CHECKS,
            "must admit the branch main and nothing else",
        ),
        (_policies(("tag", "main")), GUARDRAIL_CHECKS, "must admit the branch main"),
        (_no_claude_review, CLAUDE_REVIEW, "does not exist"),
    ],
    ids=[
        "no-guardrail-checks",
        "all-branches",
        "protected-branches",
        "no-branch-policy",
        "another-branch",
        "main-and-another",
        "a-tag-named-main",
        "no-claude-review",
    ],
)
def test_stops_on_a_wrong_environment_before_anything_is_created(
    lab: Lab, change: Callable[[dict[str, Any]], None], environment: str, problem: str
) -> None:
    """A missing or wrong environment stops the run before any change (REQ-013.3, REQ-152.1).

    guardrail-checks must admit the branch main and nothing else, so a PR's own branch
    can never get the role-check identity's token; claude-review must exist.
    """
    change(lab.github)
    run = lab.run()
    stopped(
        run,
        f"the GitHub environment {environment} {problem}",
        "Nothing was created",
        RUNBOOK,
    )
    assert [call for call in run.calls if call.writes] == []
    assert run.state["apps"] == {}
    assert run.state["secrets"] == {}


def test_the_plan_environment_is_still_checked_first(lab: Lab) -> None:
    """u1's check of terraform-plan still stops the run first, before u2's checks (REQ-152.1)."""
    lab.github[f"{REPO}/environments/terraform-plan"]["protection_rules"] = []
    run = lab.run()
    stopped(run, "the GitHub environment terraform-plan does not exist, or you")
    assert [call for call in run.calls if call.writes] == []
    paths = [call.words[1] for call in run.calls if call.tool == "gh" and call.words[0] == "api"]
    assert f"{REPO}/environments/{GUARDRAIL_CHECKS}" not in paths


def test_stops_when_the_management_group_cannot_be_read(lab: Lab) -> None:
    """With no management group above the subscription to read, nothing is created (REQ-013.3)."""
    lab.state["management_group"] = ""
    run = lab.run()
    stopped(run, "cannot read the management group above the subscription", "Nothing was created")
    assert [call for call in run.calls if call.writes] == []


def _role_exists_at_root(state: fakes.State) -> None:
    state["role_definitions"][ROLE_CHECK_ROLE] = {
        "actions": list(ROLE_ACTIONS),
        "notActions": [],
        "dataActions": [],
        "notDataActions": [],
        "assignableScopes": [ROOT_SCOPE],
    }


def _nothing(state: fakes.State) -> None:
    return None


@pytest.mark.parametrize(
    ("prepare", "refused"),
    [
        (_nothing, "create the role sre-lab-ci-role-check-reader"),
        (_role_exists_at_root, "assign the role sre-lab-ci-role-check-reader"),
    ],
    ids=["refused-role", "refused-assignment"],
)
def test_root_group_refusal_names_the_one_time_elevation(
    lab: Lab, prepare: Callable[[fakes.State], None], refused: str
) -> None:
    """At the tenant root group, a refusal stops the run and names the elevation (REQ-013.3).

    Azure's own error names your object ID, so it is not printed. Once you are elevated,
    a re-run completes and creates nothing twice.
    """
    lab.state["management_group"] = fakes.TENANT_ID
    lab.state["refuse_management_group_writes"] = True
    prepare(lab.state)
    run = lab.run()
    stopped(
        run,
        f"Azure refused to {refused} at the management group above the subscription",
        "which is the tenant root group",
        "/providers/Microsoft.Authorization/elevateAccess?api-version=2016-07-01",
        RUNBOOK,
    )
    assert "Owner or User Access Administrator" not in run.output
    assert fakes.OWNER_OBJECT_ID not in run.output
    assert fakes.TENANT_ID not in run.output
    assert GUARDRAIL_CHECKS not in run.state["secrets"]
    assert REVIEW not in run.state["apps"]

    lab.state["refuse_management_group_writes"] = False
    again = lab.run()
    completed(again)
    assert ("ad app create", ROLE_CHECK) not in identity_writes(again)
    assert again.state["role_definitions"][ROLE_CHECK_ROLE]["assignableScopes"] == [ROOT_SCOPE]
    assert assignments(again.state, ROLE_CHECK, ROLE_CHECK_ROLE) == [ROOT_SCOPE]


LEFT_OUT, LISTED = True, False
"""What Azure's list does with the new role on one lookup."""


def waits(run: Run) -> int:
    return len([call for call in run.calls if call.tool == "sleep"])


def test_waits_for_a_new_role_that_azure_lists_now_and_then(lab: Lab) -> None:
    """A first run completes although lookups of the new role miss it, even after one found it.

    REQ-013.3. This stopped the first real run: the role was found once, and the next
    command's own lookup of its name failed.
    """
    lab.state["may_wait"] = True
    # Two reads miss the role and one finds it; then the assignment misses it once.
    gaps = [LEFT_OUT, LEFT_OUT, LISTED, LEFT_OUT, LISTED]
    lab.state["role_list_gaps"] = {ROLE_CHECK_ROLE: gaps}
    run = lab.run()
    assert run.result.returncode == 0, run.output
    assert run.result.stdout.rstrip().endswith("bootstrap: complete"), run.output
    assert run.state["role_list_gaps"] == {ROLE_CHECK_ROLE: []}
    assert waits(run) == 3
    tried_twice = ("role assignment create", f"{ROLE_CHECK} {ROLE_CHECK_ROLE}")
    expected = list(FIRST_RUN_WRITES)
    expected.insert(expected.index(tried_twice), tried_twice)
    assert identity_writes(run) == expected
    assert assignments(run.state, ROLE_CHECK, ROLE_CHECK_ROLE) == [GROUP_SCOPE]
    assert "doesn't exist" not in run.output


@pytest.mark.parametrize("widened", [False, True])
def test_a_rerun_goes_on_when_azure_leaves_the_role_out(
    lab: Lab, first_run: Run, widened: bool
) -> None:
    """A re-run that misses the role does not stop at Azure's refusal of a second one.

    REQ-013.3. This stopped the second real run, which tried to create the role for ten
    minutes. The role that is there is still brought back to its definition.
    """
    completed(first_run)
    whole = copy.deepcopy(after(lab, first_run).state)
    _drop_group_assignment(lab.state)
    if widened:
        _widen_role(lab.state)
    lab.state["may_wait"] = True
    lab.state["role_list_gaps"] = {ROLE_CHECK_ROLE: [LEFT_OUT, LEFT_OUT, LISTED]}
    run = lab.run()
    assert run.result.returncode == 0, run.output
    assert waits(run) == 1
    assert identity_writes(run) == [
        ("role definition create", ROLE_CHECK_ROLE),
        *([("role definition update", ROLE_CHECK_ROLE)] if widened else []),
        ("role assignment create", f"{ROLE_CHECK} {ROLE_CHECK_ROLE}"),
    ]
    assert run.state["role_definitions"] == whole["role_definitions"]
    assert assignments(run.state, ROLE_CHECK, ROLE_CHECK_ROLE) == [GROUP_SCOPE]
    assert "SameNameExists" not in run.output


def test_refusal_below_the_root_asks_for_rights_on_the_group(lab: Lab) -> None:
    """Below the root group, a refusal names the rights you need there, not the elevation.

    REQ-013.3: the role is assigned at that group, never moved to the subscription instead.
    """
    lab.state["refuse_management_group_writes"] = True
    run = lab.run()
    stopped(
        run,
        "Azure refused to create the role sre-lab-ci-role-check-reader",
        "You need Owner or User Access Administrator on that group",
    )
    assert "elevateAccess" not in run.output
    assert fakes.OWNER_OBJECT_ID not in run.output
    assert run.state["role_definitions"].get(ROLE_CHECK_ROLE) is None
    assert GUARDRAIL_CHECKS not in run.state["secrets"]


def test_never_requests_a_secret_or_a_certificate(lab: Lab, first_run: Run) -> None:
    """No call gives either identity a secret or a certificate, on a first run or a re-run.

    REQ-152.1: the identities reach Azure only through GitHub OIDC. The values stored in
    GitHub reach gh on standard input, never as an argument.
    """
    runs = [first_run, after(lab, first_run).run()]
    for run in runs:
        completed(run)
        for call in run.calls:
            assert not CREDENTIAL_WORDS & set(call.words), call
            assert not CREDENTIAL_FLAGS & set(call.parsed.flags), call
            if call.words == ("ad", "app", "create"):
                assert set(call.parsed.flags) == {
                    "--display-name",
                    "--sign-in-audience",
                    "--query",
                    "--output",
                    "--only-show-errors",
                }
            if call.tool == "gh" and call.words[:2] == ("secret", "set"):
                assert call.stdin, call
                assert call.stdin not in call.argv
                assert "--body" not in call.parsed.flags
    for name in (ROLE_CHECK, REVIEW):
        assert runs[-1].state["apps"][name]["secrets"] == []
        assert runs[-1].state["service_principals"][fakes.app_id(name)]["secrets"] == []


@pytest.mark.parametrize("holder", ["app", "service-principal"])
def test_stops_when_an_identity_already_holds_a_secret(lab: Lab, holder: str) -> None:
    """An app or service principal found with a secret stops the run; nothing removes it.

    REQ-152.1: an identity that signs in through GitHub OIDC holds no secret.
    """
    client_id = fakes.app_id(ROLE_CHECK)
    lab.state["apps"][ROLE_CHECK] = {
        "appId": client_id,
        "secrets": ["made-up-key-id"] if holder == "app" else [],
        "federated": {},
        "requested": [],
    }
    lab.state["service_principals"][client_id] = {
        "id": fakes.principal_id(ROLE_CHECK),
        "secrets": ["made-up-key-id"] if holder == "service-principal" else [],
        "granted": [],
    }
    run = lab.run()
    stopped(run, "holds a secret or a certificate", "Remove it from your own terminal")
    assert identity_writes(run) == []
    assert run.state["secrets"] == {}
    assert not [call for call in run.calls if "delete" in call.words]


def test_stops_when_an_app_has_another_federated_credential(lab: Lab, first_run: Run) -> None:
    """A second federated credential, such as one for pull requests, stops the run (REQ-152.1)."""
    completed(first_run)
    after(lab, first_run).state["apps"][ROLE_CHECK]["federated"]["github-pull-requests"] = {
        "name": "github-pull-requests",
        "subject": f"repo:{fakes.REPOSITORY}:pull_request",
    }
    run = lab.run()
    stopped(run, "has a federated credential other than github-guardrail-checks")
    assert identity_writes(run) == []
    assert not [call for call in run.calls if call.tool == "gh" and call.writes]


def test_federated_credentials_use_the_subject_github_reports(lab: Lab) -> None:
    """With immutable subjects on, both credentials take GitHub's own prefix, as u1's does.

    REQ-152.1: each identity trusts its own environment's subject, exactly.
    """
    prefix = "repo:example-owner@1001/example-repo@2002"
    lab.github[f"{REPO}/actions/oidc/customization/sub"] = {"sub_claim_prefix": prefix}
    run = lab.run()
    completed(run)
    for name, environment in ((ROLE_CHECK, GUARDRAIL_CHECKS), (REVIEW, CLAUDE_REVIEW)):
        credential = run.state["apps"][name]["federated"][f"github-{environment}"]
        assert credential["subject"] == f"{prefix}:environment:{environment}"


def test_prints_no_id_of_the_new_identities(first_run: Run) -> None:
    """The output names no client, object, group or resource ID of u2's identities.

    REQ-013.3 and REQ-074.1: the IDs reach GitHub only as environment secrets, which
    GitHub masks in logs.
    """
    run = first_run
    completed(run)
    for value in (
        fakes.app_id(ROLE_CHECK),
        fakes.app_id(REVIEW),
        fakes.principal_id(ROLE_CHECK),
        fakes.principal_id(REVIEW),
        fakes.MANAGEMENT_GROUP,
        REVIEW_FOUNDRY_ID,
        REVIEW_FOUNDRY_NAME,
        SHARED_FOUNDRY_NAME,
        fakes.OWNER_OBJECT_ID,
    ):
        assert value not in run.output, value


def never_touches_the_shared_resource(run: Run) -> None:
    """Assert that ``run`` named the lab's shared Foundry resource nowhere and gave it no role."""
    for call in run.calls:
        assert not any(SHARED_FOUNDRY_NAME in arg for arg in call.argv), call
        if call.words[:2] == ("role", "assignment"):
            assert call.flag("--scope").lower() != SHARED_FOUNDRY_ID.lower(), call
    scopes = [item["scope"].lower() for item in run.state["role_assignments"]]
    assert SHARED_FOUNDRY_ID.lower() not in scopes
    secrets = run.state["secrets"].get(CLAUDE_REVIEW, {})
    assert SHARED_FOUNDRY_NAME not in secrets.values()


def test_never_names_the_shared_foundry_resource(first_run: Run) -> None:
    """The review identity's role sits on the review's own resource, never the lab's shared one.

    REQ-074.1 and SD-16 (ADR-0026): the shared resource holds the hosted agent's project,
    and Cognitive Services User would reach it. The fakes hold both resources, so a script
    that named the shared one would find it.
    """
    completed(first_run)
    never_touches_the_shared_resource(first_run)
    review_scopes = [
        call.flag("--scope")
        for call in first_run.calls
        if call.words[:2] == ("role", "assignment") and call.flag("--role") == REVIEW_ROLE
    ]
    assert review_scopes
    assert set(review_scopes) == {REVIEW_FOUNDRY_ID}
    lookups = [
        call.flag("--query")
        for call in first_run.calls
        if call.words == ("cognitiveservices", "account", "list")
    ]
    assert lookups == [f"[?name=='{REVIEW_FOUNDRY_NAME}'].id"]


def test_without_the_review_resource_it_sets_the_rest_and_says_so(lab: Lab) -> None:
    """Before the permanent layer holds the review's resource, the review identity has no role.

    REQ-074.1: it never falls back to the lab's shared resource, which exists. Once the
    review's resource exists, a re-run gives the review identity its role there and
    claude-review its ANTHROPIC_FOUNDRY_RESOURCE, and creates nothing twice.
    """
    lab.state["review_foundry"] = False
    run = lab.run()
    stopped(
        run,
        "the review's Foundry resource is not in rg-sre-lab yet",
        "Apply the permanent layer",
    )
    assert "7/7 Done." in run.result.stdout
    assert assignments(run.state, REVIEW, REVIEW_ROLE) == []
    assert sorted(run.state["secrets"][CLAUDE_REVIEW]) == [
        "AZURE_CLIENT_ID",
        "AZURE_SUBSCRIPTION_ID",
        "AZURE_TENANT_ID",
    ]
    never_touches_the_shared_resource(run)

    lab.state["review_foundry"] = True
    again = lab.run()
    completed(again)
    assert identity_writes(again) == [("role assignment create", f"{REVIEW} {REVIEW_ROLE}")]
    assert assignments(again.state, REVIEW, REVIEW_ROLE) == [REVIEW_FOUNDRY_ID]
    assert again.state["secrets"][CLAUDE_REVIEW]["ANTHROPIC_FOUNDRY_RESOURCE"] == (
        REVIEW_FOUNDRY_NAME
    )
    never_touches_the_shared_resource(again)


def _without_comments(text: str) -> str:
    return re.sub(r"(?m)^\s*#.*$", "", text)


def test_terraform_and_the_script_name_the_same_review_resource() -> None:
    """The script finds the resource foundry_review.tf makes, and that resource holds one model.

    REQ-074.1 and SD-16 (ADR-0026): the review's resource is aif-sre-review-<suffix>, the
    suffix being the first six hex digits of the subscription ID's SHA-256 in both
    places. It has key authentication off, no project (project management stays on, as on
    the resource where Claude was proven), one
    deployment (claude-sonnet-5-5), and no role assignment in Terraform: bootstrap.sh
    gives the review identity its role.
    """
    main = _without_comments((PERMANENT / "main.tf").read_text("utf-8"))
    review = _without_comments((PERMANENT / "foundry_review.tf").read_text("utf-8"))
    script = _without_comments(SCRIPT.read_text("utf-8"))

    assert re.search(
        r"name_suffix\s*=\s*substr\(sha256\(data\.azurerm_client_config\.current\.subscription_id\),"
        r"\s*0,\s*6\)",
        main,
    )
    assert re.search(r'foundry_review_name\s*=\s*"aif-sre-review-\$\{local\.name_suffix\}"', review)
    assert re.search(r"^readonly REVIEW_FOUNDRY_PREFIX=aif-sre-review-$", script, re.MULTILINE)
    assert 'readonly review_foundry_name="$REVIEW_FOUNDRY_PREFIX${suffix:0:6}"' in script
    assert re.search(r'suffix="\$\(printf .%s. "\$subscription_id" \| shasum -a 256 \|', script)
    assert fakes.REVIEW_FOUNDRY_PREFIX == "aif-sre-review-"

    accounts = re.findall(r'type\s*=\s*"Microsoft\.CognitiveServices/accounts@[^"]+"', review)
    deployments = re.findall(
        r'type\s*=\s*"Microsoft\.CognitiveServices/accounts/deployments@[^"]+"\s*'
        r'name\s*=\s*"([^"]+)"\s*parent_id\s*=\s*azapi_resource\.foundry_review\.id',
        review,
    )
    assert len(accounts) == 1
    assert deployments == ["claude-sonnet-5-5"]
    assert "accounts/projects" not in review
    assert "role_assignment" not in review
    assert "roleAssignments" not in review
    assert re.search(r"allowProjectManagement\s*=\s*true", review)
    assert re.search(r"disableLocalAuth\s*=\s*true", review)
    assert re.search(r"customSubDomainName\s*=\s*local\.foundry_review_name", review)
