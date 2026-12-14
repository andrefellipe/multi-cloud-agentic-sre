"""Tests for tools/ci/check_oidc_only.py, the ``oidc-only`` scan of the workflows (plan Step 40).

Each case starts from a small sound tree under ``tmp_path``: the three jobs that sign in to
Azure, each in its own file, and one job that does not. The review's job is written as
section 4 of u2's ``cicd-pipeline.md`` describes the one that PR 8 adds. A case makes one
edit, or adds one file. Every value is made up, and what looks like a credential is put
together from parts, so that no line here holds one.

The last tests read the repository's own workflows.
"""

import re
from pathlib import Path
from typing import Any

import check_oidc_only
import pytest
import yaml
from check_oidc_only import (
    CREDENTIAL_RULE,
    ENVIRONMENTS,
    LOCAL_ACTION_RULE,
    NAME_RULE,
    OTHER_ENVIRONMENT_RULE,
    OTHER_WORKFLOW_RULE,
    SECRET_RULE,
    SIGN_IN_RULE,
    UNKNOWN_ENVIRONMENT_RULE,
    judge,
    main,
)
from gate_github import GateError

from tests.u2.support import REPO_ROOT

PIN = "0123456789abcdef0123456789abcdef01234567"

SIGN_IN = f"""\
      - name: Sign in
        uses: azure/login@{PIN} # v3.1.0
        with:
          client-id: ${{{{ secrets.AZURE_CLIENT_ID }}}}
          tenant-id: ${{{{ secrets.AZURE_TENANT_ID }}}}
          subscription-id: ${{{{ secrets.AZURE_SUBSCRIPTION_ID }}}}
"""

PLAN = f"""\
# The plan identity signs in with no client secret.
name: terraform
on: pull_request
jobs:
  plan-azure:
    name: terraform-plan-azure
    runs-on: ubuntu-24.04
    environment: terraform-plan
    steps:
{SIGN_IN}\
      - name: Plan
        env:
          ARM_USE_OIDC: "true"
          ARM_CLIENT_ID: ${{{{ secrets.AZURE_CLIENT_ID }}}}
          TFSTATE_STORAGE_ACCOUNT: ${{{{ secrets.TFSTATE_STORAGE_ACCOUNT }}}}
        run: terraform plan
  plan:
    name: terraform-plan
    runs-on: ubuntu-24.04
    steps:
      - run: echo done
"""

GATE = f"""\
name: guardrail-gate
on: pull_request_target
jobs:
  read-only-role:
    runs-on: ubuntu-24.04
    environment: guardrail-checks
    steps:
{SIGN_IN}\
      - run: python3 tools/ci/check_read_only_role.py
"""

REVIEW = f"""\
name: claude-review
on:
  pull_request:
    types: [opened, ready_for_review, labeled]
permissions: {{}}
concurrency:
  group: claude-review-${{{{ github.event.pull_request.number }}}}
  cancel-in-progress: true
jobs:
  claude-review:
    if: >-
      github.event.pull_request.head.repo.full_name == github.repository
      && (github.event.action != 'labeled' || github.event.label.name == 'claude-review')
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    environment: claude-review
    permissions:
      contents: read
      pull-requests: write
      id-token: write
    steps:
      - uses: actions/checkout@{PIN} # v5.1.0
        with:
          ref: ${{{{ github.event.pull_request.base.sha }}}}
          persist-credentials: false
      - name: Write the diff
        env:
          GH_TOKEN: ${{{{ github.token }}}}
        run: gh pr diff "$PR_NUMBER" > "$RUNNER_TEMP/pr.diff"
{SIGN_IN}\
      - uses: anthropics/claude-code-action@{PIN}
        env:
          ANTHROPIC_FOUNDRY_RESOURCE: ${{{{ secrets.ANTHROPIC_FOUNDRY_RESOURCE }}}}
        with:
          use_foundry: "true"
          github_token: ${{{{ secrets.GITHUB_TOKEN }}}}
          allowed_bots: ""
          claude_args: --model claude-sonnet-5-5 --max-turns 10
      - if: ${{{{ !cancelled() }}}}
        run: python3 tools/ci/review_usage.py
"""

QUALITY = f"""\
name: quality
on: pull_request
env:
  MODE: check
jobs:
  quality:
    runs-on: ubuntu-24.04
    steps:
      - uses: actions/checkout@{PIN} # v5.1.0
      - name: Check
        if: github.event_name == 'pull_request'
        env:
          MODE: ${{{{ github.event_name }}}}
        run: make check
"""

TREE = {
    "terraform.yml": PLAN,
    "guardrail-gate.yml": GATE,
    "claude-review.yml": REVIEW,
    "quality.yaml": QUALITY,
}
CHECK_RUN = "        run: make check\n"
CHECK_ENV = "          MODE: ${{ github.event_name }}\n"

AWS_KEY_ID = "AKIA" + "EXAMPLE".ljust(16, "0")
STORAGE_KEY = "Example0" * 10 + "Exampl" + "=="
SAS = "sv=2026-01-01&" + "sig=" + "Example%2B" * 4
CLIENT_SECRET = "Ex~8" + "Q~" + "Example_" * 4
"""Made-up values with the shape of a credential."""


def write(root: Path, **changed: str) -> Path:
    """Write the sound tree under ``root``, with the files in ``changed`` in place of its own."""
    folder = root / ".github" / "workflows"
    folder.mkdir(parents=True, exist_ok=True)
    for name, text in {**TREE, **changed}.items():
        (folder / name).write_text(text, encoding="utf-8")
    return root


def edited(root: Path, file: str, old: str, new: str) -> Path:
    """Write the sound tree with the first ``old`` in ``file`` replaced by ``new``."""
    assert old in TREE[file]
    return write(root, **{file: TREE[file].replace(old, new, 1)})


def with_mode(root: Path, value: str) -> Path:
    """Write the sound tree with ``value`` as a variable of a step that needs no cloud."""
    return edited(root, "quality.yaml", CHECK_ENV, f"          MODE: {value}\n")


def broken(root: Path) -> set[tuple[str, str, str]]:
    """Return the file, the place and the rule of each finding in the tree under ``root``."""
    found = set()
    for finding in judge(root).findings:
        match = re.fullmatch(r"\.github/workflows/([^:]+):[0-9]+: ([^:]+): (.+)", finding)
        assert match is not None, finding
        found.add((match[1], match[2], match[3]))
    return found


# What passes ---------------------------------------------------------------------


def test_a_sound_tree_passes_with_the_three_jobs_that_sign_in(tmp_path: Path) -> None:
    """REQ-152.1, REQ-074.1: the plan, the role check and the review each sign in as themselves."""
    outcome = judge(write(tmp_path))
    assert outcome.lines() == [
        "oidc-only: pass: 4 workflows hold no secret cloud credential "
        "and keep to their environments"
    ]


@pytest.mark.parametrize(
    "env",
    [
        "${{ secrets.azure_client_id }}",
        "${{ Secrets . AZURE_TENANT_ID }}",
        "${{ secrets['AZURE_SUBSCRIPTION_ID'] }}",
        "${{ secrets.TFSTATE_STORAGE_ACCOUNT || 'none' }}",
        "${{ secrets.GITHUB_TOKEN }}",
        "${{ format('{0}', secrets.ANTHROPIC_FOUNDRY_RESOURCE) }}",
        "${{ github.actor }} reads no secrets.OTHER",  # text, outside the expression
        "${{ steps.secrets.outputs.found }}",  # a step's name, not the context
    ],
)
def test_an_identifier_is_not_a_secret_credential(env: str, tmp_path: Path) -> None:
    """REQ-152.1: the allowed names pass in every way that GitHub lets a workflow write them."""
    assert broken(with_mode(tmp_path, env)) == set()


def test_a_commented_out_line_is_not_read_for_names(tmp_path: Path) -> None:
    """REQ-152.1: GitHub does not read a comment, so a step in one breaks no rule."""
    comment = (
        "      # - uses: azure/login@v3\n"
        "      #   with:\n"
        "      #     creds: ${{ secrets.AZURE_CREDENTIALS }}\n"
    )
    assert broken(edited(tmp_path, "quality.yaml", CHECK_RUN, CHECK_RUN + comment)) == set()


# A secret cloud credential -------------------------------------------------------


@pytest.mark.parametrize(
    "value",
    [
        "${{ secrets.DEPLOY }}",
        "${{ secrets['DEPLOY'] }}",
        "${{ SECRETS.Deploy }}",
        "${{ secrets.AZURE_CLIENT_ID_2 }}",
        "${{ secrets.AZURE_CLIENT_ID || secrets.DEPLOY }}",
        "${{ github.actor }}-${{ secrets.DEPLOY }}",
        "${{ format('}}', secrets.DEPLOY) }}",
        "${{ toJSON(secrets) }}",
        "${{ toJSON(secrets.*) }}",
        "${{ secrets[github.event.inputs.name] }}",
        "${{ secrets[format('AZURE_{0}', 'CLIENT_ID')] }}",
    ],
)
def test_any_other_secret_is_refused(value: str, tmp_path: Path) -> None:
    """REQ-152.1: a secret may have any name, so only the listed identifiers pass."""
    found = broken(with_mode(tmp_path, f'"{value}"'))
    assert found == {("quality.yaml", "job quality", SECRET_RULE)}


@pytest.mark.parametrize(
    ("old", "new"),
    [
        (CHECK_RUN, "        run: echo ${{ secrets.DEPLOY }}\n"),
        (CHECK_RUN, "        run: |\n          true\n          echo ${{ secrets.DEPLOY }}\n"),
        ("        if: github.event_name ==", "        if: secrets.DEPLOY !="),
        ("    steps:\n", "    container:\n      image: ${{ secrets.DEPLOY }}\n    steps:\n"),
    ],
)
def test_a_secret_is_found_wherever_an_expression_may_stand(
    old: str, new: str, tmp_path: Path
) -> None:
    """REQ-152.1: in a script, in a job's own keys, and in an ``if`` with no ``${{ }}``."""
    expected = {("quality.yaml", "job quality", SECRET_RULE)}
    assert broken(edited(tmp_path, "quality.yaml", old, new)) == expected


@pytest.mark.parametrize(
    "name",
    [
        "AZURE_CREDENTIALS",
        "ARM_CLIENT_SECRET",
        "AZURE_CLIENT_SECRET",
        "TF_VAR_client_secret",
        "ARM_CLIENT_CERTIFICATE_PASSWORD",
        "ARM_ACCESS_KEY",
        "AZURE_STORAGE_KEY",
        "AZURE_STORAGE_CONNECTION_STRING",
        "AZURE_STORAGE_SAS_TOKEN",
        "ARM_SAS_TOKEN",
        "ANTHROPIC_FOUNDRY_API_KEY",
        "AWS_ACCESS_KEY_ID",
        "AWS_SECRET_ACCESS_KEY",
        "AWS_SESSION_TOKEN",
        "AWS_BEARER_TOKEN_BEDROCK",
    ],
)
def test_the_name_of_a_credential_is_refused(name: str, tmp_path: Path) -> None:
    """REQ-152.1: as a variable, in lower case, from ``vars``, and written by a script."""
    expected = {("quality.yaml", "job quality", NAME_RULE)}
    for old, new in (
        (CHECK_ENV, f"          {name}: made-up\n"),
        (CHECK_ENV, f"          {name.lower()}: made-up\n"),
        (CHECK_ENV, f"          MODE: ${{{{ vars.{name} }}}}\n"),
        (CHECK_RUN, f'        run: echo "{name}=$MODE" >> "$GITHUB_ENV"\n'),
    ):
        assert broken(edited(tmp_path, "quality.yaml", old, new)) == expected


@pytest.mark.parametrize("name", ["creds", "Creds", "client-secret", "aws-secret-access-key"])
def test_a_credential_given_to_an_action_is_refused(name: str, tmp_path: Path) -> None:
    """REQ-152.1: even in the job that may sign in, and whatever the secret is called."""
    line = "          client-id: ${{ secrets.AZURE_CLIENT_ID }}\n"
    plan = ("terraform.yml", "job plan-azure")
    root = edited(tmp_path, "terraform.yml", line, f"          {name}: made-up\n")
    assert broken(root) == {(*plan, NAME_RULE)}
    root = edited(tmp_path, "terraform.yml", line, f"          {name}: ${{{{ secrets.LOGIN }}}}\n")
    assert broken(root) == {(*plan, NAME_RULE), (*plan, SECRET_RULE)}


def test_the_workflows_own_level_is_read_too(tmp_path: Path) -> None:
    """REQ-152.1: a variable of the whole workflow reaches every job, and belongs to none."""
    root = edited(tmp_path, "quality.yaml", "  MODE: check\n", "  ARM_ACCESS_KEY: made-up\n")
    assert broken(root) == {("quality.yaml", "outside the jobs", NAME_RULE)}


@pytest.mark.parametrize(
    "value",
    [AWS_KEY_ID, STORAGE_KEY, SAS, CLIENT_SECRET],
    ids=["aws-key-id", "storage-key", "sas-token", "client-secret"],
)
@pytest.mark.parametrize(
    ("old", "new", "place"),
    [
        (CHECK_ENV, "          MODE: {}\n", "job quality"),
        (CHECK_RUN, "        run: |\n          tool --with '{}'\n", "job quality"),
        (CHECK_RUN, CHECK_RUN + "        # was {}\n", "job quality"),
        ("name: quality\n", "# {}\nname: quality\n", "outside the jobs"),
        ("  MODE: check\n", "  MODE: {}\n", "outside the jobs"),
    ],
    ids=["env", "script", "comment", "header", "workflow-env"],
)
def test_a_credential_in_the_file_is_found_and_never_printed(
    value: str,
    old: str,
    new: str,
    place: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """REQ-152.1: comments count here, and the public log must not repeat what it finds."""
    root = edited(tmp_path, "quality.yaml", old, new.format(value))
    assert broken(root) == {("quality.yaml", place, CREDENTIAL_RULE)}
    monkeypatch.setattr(check_oidc_only, "ROOT", root)
    assert main() == 1
    shown = capsys.readouterr()
    assert value not in shown.out + shown.err
    assert "Example" not in shown.out + shown.err


def test_a_pinned_hash_is_not_taken_for_a_credential(tmp_path: Path) -> None:
    """REQ-152.1: a commit, a SHA-256 and an npm integrity value are all allowed."""
    for value in (PIN, "0123456789abcdef" * 4, "sha512-" + STORAGE_KEY):
        assert broken(with_mode(tmp_path, value)) == set()


# The three environments ----------------------------------------------------------


@pytest.mark.parametrize(
    "step",
    [
        "uses: azure/login@v3",
        f"uses: azure/login@{PIN}",
        "uses: Azure/Login@v1.4.0",
        "Uses: azure/login@main",
        'uses: " AZURE/LOGIN@v3"',
        "run: az login --identity",
        "run: |\n          set -e\n          az  login --service-principal",
    ],
)
def test_a_sign_in_without_an_environment_is_refused(step: str, tmp_path: Path) -> None:
    """REQ-152.1: whatever the version, the letter case or the tool."""
    root = edited(tmp_path, "quality.yaml", CHECK_RUN, CHECK_RUN + f"      - {step}\n")
    assert broken(root) == {("quality.yaml", "job quality", SIGN_IN_RULE)}


def only(environment: str) -> str:
    file, job = ENVIRONMENTS[environment]
    return f"uses {environment}, which only {job} in {file} may use"


@pytest.mark.parametrize("environment", sorted(ENVIRONMENTS))
@pytest.mark.parametrize(
    "form",
    ["environment: {}", "environment: '{}'", "environment:\n      name: {}", "Environment: {}"],
)
def test_an_environment_is_refused_on_another_job(
    environment: str, form: str, tmp_path: Path
) -> None:
    """REQ-152.1: one identity is not used for another's purpose, however it is written."""
    for name in (environment, environment.title()):
        line = f"    {form.format(name)}\n    steps:\n"
        root = edited(tmp_path, "quality.yaml", "    steps:\n", line)
        assert broken(root) == {("quality.yaml", "job quality", only(environment))}


def test_a_job_is_known_by_its_file_and_key_not_its_display_name(tmp_path: Path) -> None:
    """REQ-152.1: a job that copies the role check's key, or its name, is still another job."""
    copy = "    name: read-only-role\n    environment: guardrail-checks\n"
    same_key = edited(tmp_path, "quality.yaml", "  quality:\n", f"  read-only-role:\n{copy}")
    rule = only("guardrail-checks")
    assert broken(same_key) == {("quality.yaml", "job read-only-role", rule)}
    same_file = write(tmp_path, **{"guardrail-gate.yml": f"{GATE}  other:\n{copy}    steps: []\n"})
    assert broken(same_file) == {("guardrail-gate.yml", "job other", rule)}


@pytest.mark.parametrize("environment", sorted(ENVIRONMENTS))
def test_each_of_the_three_jobs_must_use_its_environment(environment: str, tmp_path: Path) -> None:
    """REQ-152.1: without it, the job has lost the approval or the branch rule it needs."""
    file, job = ENVIRONMENTS[environment]
    missing = f"does not use its environment, {environment}"
    root = edited(tmp_path, file, f"    environment: {environment}\n", "")
    assert broken(root) == {(file, f"job {job}", missing), (file, f"job {job}", SIGN_IN_RULE)}


@pytest.mark.parametrize("environment", sorted(ENVIRONMENTS))
def test_each_of_the_three_jobs_refuses_the_others_environment(
    environment: str, tmp_path: Path
) -> None:
    """REQ-152.1: the plan, which runs a pull request's code, cannot become the role check."""
    file, job = ENVIRONMENTS[environment]
    for other in sorted(set(ENVIRONMENTS) - {environment}):
        root = edited(
            tmp_path, file, f"    environment: {environment}\n", f"    environment: {other}\n"
        )
        assert broken(root) == {(file, f"job {job}", only(other))}


@pytest.mark.parametrize("environment", sorted(ENVIRONMENTS))
def test_the_mapping_form_of_an_environment_is_read(environment: str, tmp_path: Path) -> None:
    """REQ-152.1: ``name:`` with a ``url:`` is the same environment, in any letter case."""
    file, _ = ENVIRONMENTS[environment]
    line = f"    environment: {environment}\n"
    mapping = f"    environment:\n      name: {environment.upper()}\n      url: https://x.invalid\n"
    assert broken(edited(tmp_path, file, line, mapping)) == set()


@pytest.mark.parametrize(
    ("environment", "rule"),
    [
        ("production", OTHER_ENVIRONMENT_RULE),
        ("terraform-plan-2", OTHER_ENVIRONMENT_RULE),
        ("{name: production}", OTHER_ENVIRONMENT_RULE),
        ("${{ inputs.environment }}", UNKNOWN_ENVIRONMENT_RULE),
        ("${{ 'terraform-plan' }}", UNKNOWN_ENVIRONMENT_RULE),
        ("{name: '${{ matrix.environment }}'}", UNKNOWN_ENVIRONMENT_RULE),
        ("{url: 'https://example.com'}", UNKNOWN_ENVIRONMENT_RULE),
        ("[terraform-plan]", UNKNOWN_ENVIRONMENT_RULE),
        ("", UNKNOWN_ENVIRONMENT_RULE),
    ],
)
def test_an_environment_off_the_list_is_refused(
    environment: str, rule: str, tmp_path: Path
) -> None:
    """REQ-152.1: a fourth environment, or one the scan cannot read, does not allow a sign-in."""
    line = f"    environment: {environment}\n"
    root = edited(tmp_path, "quality.yaml", "    steps:\n", f"{line}    steps:\n{SIGN_IN}")
    place = ("quality.yaml", "job quality")
    assert broken(root) == {(*place, rule), (*place, SIGN_IN_RULE)}


# What the scan cannot follow, or cannot read -------------------------------------


@pytest.mark.parametrize(
    "job",
    [
        "    uses: ./.github/workflows/quality.yaml\n",
        f"    uses: example/example/.github/workflows/deploy.yml@{PIN}\n    secrets: inherit\n",
        "    secrets: inherit\n    uses: ./.github/workflows/quality.yaml\n",
    ],
)
def test_a_call_to_another_workflow_is_refused(job: str, tmp_path: Path) -> None:
    """REQ-152.1: ``secrets: inherit`` hands on every secret, to a job that is not read here."""
    root = write(tmp_path, **{"call.yml": f"on: pull_request\njobs:\n  call:\n{job}"})
    assert broken(root) == {("call.yml", "job call", OTHER_WORKFLOW_RULE)}


@pytest.mark.parametrize(
    "action", ["./.github/actions/sign-in", "./", "${{ matrix.action }}", "[azure/login@v3]"]
)
def test_an_action_out_of_the_scans_sight_is_refused(action: str, tmp_path: Path) -> None:
    """REQ-152.1: a composite action of this repository could hold the sign-in itself."""
    step = f"      - uses: {action}\n"
    root = edited(tmp_path, "quality.yaml", CHECK_RUN, CHECK_RUN + step)
    assert broken(root) == {("quality.yaml", "job quality", LOCAL_ACTION_RULE)}


JOB = "jobs:\n  one:\n    steps:\n      - run: make check\n"


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        ("", "x.yml is empty"),
        ("# a comment\n", "x.yml is empty"),
        ("jobs: [\n", "x.yml:2 is not one YAML document"),
        ("jobs:\n\tone: Example\n", "x.yml:2 is not one YAML document"),
        (f"{JOB}---\n{JOB}", "x.yml:5 is not one YAML document"),
        ("Example\n", "x.yml has no jobs"),
        ("name: Example\n", "x.yml has no jobs"),
        ("jobs: {}\n", "x.yml has no jobs"),
        ("jobs:\n  one: Example\n", "x.yml:2 has a job with no list of steps"),
        ("jobs:\n  one:\n    steps: [Example]\n", "x.yml:2 has a job with no list of steps"),
        ("jobs:\n  'Example one': {steps: []}\n", "x.yml:2 has a job's key that is not a name"),
        (f"jobs:\n  {AWS_KEY_ID}: {{steps: []}}\n", "x.yml:2 has a job's key that is not a name"),
        (f"{JOB}{JOB}", "x.yml:5 has a key given twice"),
        (f"{JOB}    steps: []\n", "x.yml:5 has a key given twice"),
        (f"{JOB}    Steps: []\n", "x.yml:5 has a key given twice"),
        (f"{JOB}  two: &example\n    steps: []\n", "x.yml:5 has an anchor, an alias or a tag"),
        (f"{JOB}  two: *example\n", "x.yml:5 has an anchor, an alias or a tag"),
        (f"{JOB}  two: !!map {{steps: []}}\n", "x.yml:5 has an anchor, an alias or a tag"),
        (f"{JOB}    <<: {{environment: Example}}\n", "x.yml:5 has a merge key"),
        (f"{JOB}    ? [Example]\n    : 1\n", "x.yml:5 has a key that is not a name"),
    ],
)
def test_a_workflow_that_cannot_be_judged_fails(
    text: str,
    reason: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """REQ-152.1: what could hide a key fails the job, and no text of the file is printed."""
    monkeypatch.setattr(check_oidc_only, "ROOT", write(tmp_path, **{"x.yml": text}))
    assert main() == 2
    shown = capsys.readouterr()
    prefix = "oidc-only: FAIL: the check could not be made: .github/workflows/"
    assert shown.out == f"{prefix}{reason}\n"
    assert shown.err == ""


def test_a_folder_that_gives_no_workflow_does_not_pass(tmp_path: Path) -> None:
    """REQ-152.1: a scan that looked at nothing has not found that all is well."""
    with pytest.raises(GateError, match="cannot be read"):
        judge(tmp_path)
    folder = tmp_path / ".github" / "workflows"
    folder.mkdir(parents=True)
    with pytest.raises(GateError, match="holds no workflow"):
        judge(tmp_path)
    (folder / "notes.md").write_text("Example\n", encoding="utf-8")
    with pytest.raises(GateError, match="holds no workflow"):
        judge(tmp_path)


def test_a_file_that_cannot_be_read_fails(tmp_path: Path) -> None:
    """REQ-152.1: a folder, a broken link, other bytes or a strange name is never skipped."""
    folder = write(tmp_path) / ".github" / "workflows"
    (folder / "x.yml").mkdir()
    with pytest.raises(GateError, match=r"x\.yml cannot be read"):
        judge(tmp_path)
    (folder / "x.yml").rmdir()
    (folder / "x.yml").symlink_to(tmp_path / "absent")
    with pytest.raises(GateError, match=r"x\.yml cannot be read"):
        judge(tmp_path)
    (folder / "x.yml").unlink()
    (folder / "x.yml").write_bytes(b"name: \xff\n")
    with pytest.raises(GateError, match=r"x\.yml cannot be read"):
        judge(tmp_path)
    (folder / "x.yml").unlink()
    (folder / f"{AWS_KEY_ID}.yml").write_text(JOB, encoding="utf-8")
    with pytest.raises(GateError, match="a file whose name is not plain"):
        judge(tmp_path)


def test_a_finding_names_the_file_the_line_the_job_and_the_rule(tmp_path: Path) -> None:
    """REQ-152.1: each finding is one line, in the order of the files and their lines."""
    text = f"env:\n  ARM_ACCESS_KEY: made-up\n{JOB.replace('make check', 'az login')}"
    root = write(tmp_path, **{"x.yml": text, "Extra.YML": text})
    assert judge(root).lines() == [
        f"oidc-only: FAIL: .github/workflows/{file}:{finding}"
        for file in ("Extra.YML", "x.yml")
        for finding in (f"2: outside the jobs: {NAME_RULE}", f"6: job one: {SIGN_IN_RULE}")
    ]


# The repository's own workflows --------------------------------------------------


def workflow(file: str) -> dict[Any, Any]:
    text = (REPO_ROOT / ".github" / "workflows" / file).read_text(encoding="utf-8")
    loaded = yaml.safe_load(text)
    assert isinstance(loaded, dict)
    return loaded


def test_the_repositorys_own_workflows_pass() -> None:
    """REQ-152.1: every workflow here is read, and none breaks a rule."""
    outcome = judge(REPO_ROOT)
    assert outcome.findings == ()
    files = list((REPO_ROOT / ".github" / "workflows").glob("*.y*ml"))
    assert outcome.note.startswith(f"{len(files)} workflows ")


def test_the_scan_runs_on_every_pull_request_with_no_access() -> None:
    """REQ-152.1: no path filter, no secret, no cloud, and the code's read permission alone."""
    checks = workflow("methodology-checks.yml")
    assert checks[True] == {
        "pull_request": {"types": ["opened", "synchronize", "reopened", "ready_for_review"]}
    }
    assert checks["permissions"] == {}
    job = checks["jobs"]["oidc-only"]
    assert job["name"] == "oidc-only"
    assert job["runs-on"] == "ubuntu-24.04"
    assert job["permissions"] == {"contents": "read"}
    assert not {"if", "environment", "continue-on-error"} & set(job)
    assert not any({"if", "continue-on-error"} & set(step) for step in job["steps"])
    assert "${{" not in str(job)
    assert job["steps"][-1]["run"].endswith(" python tools/ci/check_oidc_only.py")


def test_the_scan_installs_uv_as_the_guards_tests_do() -> None:
    """REQ-112.1: the same pinned action, version, checksum and locked environment."""
    jobs = workflow("methodology-checks.yml")["jobs"]
    guard, scan = jobs["guard-tests"]["steps"], jobs["oidc-only"]["steps"]
    assert scan[:-1] == guard[: len(scan) - 1]
    assert jobs["oidc-only"]["env"]["UV_LOCKED"] == "1"
    for step in (step for job in jobs.values() for step in job["steps"] if "uses" in step):
        assert re.fullmatch(r"[\w.-]+/[\w.-]+@[0-9a-f]{40}", step["uses"])


def test_no_other_workflow_reports_a_check_of_the_gate() -> None:
    """REQ-008.1: the ruleset knows a check by its name, so only main's copy may report it."""
    reported = {
        path.name: {job.get("name", key) for key, job in workflow(path.name)["jobs"].items()}
        for path in (REPO_ROOT / ".github" / "workflows").glob("*.y*ml")
    }
    of_the_gate = reported.pop("guardrail-gate.yml")
    assert "pr-evidence" in of_the_gate
    assert all(not names & of_the_gate for names in reported.values())
