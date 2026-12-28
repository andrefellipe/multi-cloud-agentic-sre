"""tools/tf.sh with its third root, budget, and its values passed per root (PR 4).

u3's ``infrastructure-specification.md``, "The budget's place (BR6.1)": the budget
moves to infra/azure/budget, which you plan and apply with ``tools/tf.sh budget``.
Each root gets only the private values it declares, so the budget root gets your
email address and nothing else.

``az`` and ``terraform`` are fakes: ``/bin/sh`` scripts in ``tmp_path``, first on a
PATH that holds nothing else but the system's own folders. The fake ``az`` answers
the five read calls tf.sh makes with made-up values (invented GUIDs, ``example.com``
addresses). The fake ``terraform`` records its arguments and the names, never the
values, of the ``TF_VAR_`` and ``ARM_`` variables it receives, as JSON lines. Only
``plan``, ``init`` and ``output`` are run through it.

The private values are those CI gives placeholders for in the terraform workflow,
and the state account's name; each root's share is checked against the variables
its own ``.tf`` files declare.
"""

import json
import os
import re
import stat
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
TF_SH = REPO_ROOT / "tools" / "tf.sh"
AZURE = REPO_ROOT / "infra" / "azure"
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "terraform.yml"
BASH = "/bin/bash"

ROOTS = ("permanent", "lab", "budget")
ALLOWED = frozenset({"plan", "init", "output"})
"""The only Terraform subcommands these tests run through tf.sh."""

USAGE = "tf.sh: usage: tools/tf.sh permanent|lab|budget TERRAFORM_ARGUMENT...\n"
UNKNOWN_ROOT = "tf.sh: the first argument must be permanent, lab or budget\n"
IMAGE_VERSION = "TF_VAR_rancher_image_version"
EXACT_IMAGE_VERSION = "24.04.209912310"
STATE_VARIABLE = "state_storage_account_name"
VARIABLE = re.compile(r'^variable "(\w+)" \{\n(.*?)^\}', re.MULTILINE | re.DOTALL)
DEFAULT = re.compile(r"^\s+default\s*=", re.MULTILINE)

# Made-up values. None of them is real, and none may be printed.
SUBSCRIPTION_ID = "5d1e7f3a-0000-4000-8000-00000000a001"
TENANT_ID = "6c2d8e4b-0000-4000-8000-00000000a002"
STATE_ACCOUNT = "stexamplestate0001"
CONFIG_STORE = "appcs-example-0001"
STORE_VALUES = {
    "allowlist-cidrs": "192.0.2.10/32, 198.51.100.0/24",
    "operator-email": "operator-made-up@example.com",
    "operator-object-id": "7b3c9d5e-0000-4000-8000-00000000a003",
    "domain-name": "made-up-lab.example.com",
    "claude-org-name": "made-up-claude-org",
    "claude-country-code": "QZ",
    "hosted-agent-principal-id": "8a4bae6f-0000-4000-8000-00000000a004",
    "coding-agent-object-id": "9f5cbf70-0000-4000-8000-00000000a005",
    "read-server-image-digest": "sha256:" + "ab" * 32,
    "a-key-no-root-declares": "made-up-unused-value",
}

AZ_CALLS = [
    "account show --query id --output tsv",
    "account show --query tenantId --output tsv",
    "storage account list --resource-group rg-sre-lab-state"
    " --query [?tags.purpose=='terraform-state'].name --output tsv",
    "appconfig list --resource-group rg-sre-lab-state --query [].name --output tsv",
    f"appconfig kv list --name {CONFIG_STORE} --auth-mode login --all"
    " --query [].[key, value] --output tsv",
]
"""The read calls tf.sh makes, in order, as the fake receives them."""

FAKE_AZ = f"""#!/bin/sh
printf '%s\\n' "$*" >> "$FAKE_AZ_LOG"
case "$*" in
  "account show --query id --output tsv") printf '%s\\n' {SUBSCRIPTION_ID} ;;
  "account show --query tenantId --output tsv") printf '%s\\n' {TENANT_ID} ;;
  "storage account list "*) printf '%s\\n' {STATE_ACCOUNT} ;;
  "appconfig list "*) printf '%s\\n' {CONFIG_STORE} ;;
  "appconfig kv list "*) cat "$FAKE_STORE" ;;
  *) printf 'fake az: unexpected call\\n' >&2; exit 3 ;;
esac
"""

FAKE_TERRAFORM = r"""#!/bin/sh
escape() { printf '%s' "$1" | sed -e 's/\\/\\\\/g' -e 's/"/\\"/g'; }
names() { env | sed -n "s/^\($1[A-Za-z0-9_]*\)=.*/\1/p" | sort; }
line='{"args": ['
separator=''
for argument in "$@"; do
  line="$line$separator\"$(escape "$argument")\""
  separator=', '
done
for kind in TF_VAR_ ARM_; do
  line="$line], \"$kind\": ["
  separator=''
  for name in $(names "$kind"); do
    line="$line$separator\"$name\""
    separator=', '
  done
done
printf '%s]}\n' "$line" >> "$FAKE_TERRAFORM_LOG"
"""


def private_variables() -> set[str]:
    """The private values' variables: CI's placeholders, and the state account's name."""
    workflow = WORKFLOW.read_text(encoding="utf-8")
    placeholders = set(re.findall(r"^\s+TF_VAR_(\w+):", workflow, re.MULTILINE))
    assert "operator_email" in placeholders, "the workflow's placeholders were not found"
    return placeholders | {STATE_VARIABLE}


def declared(root: str) -> dict[str, bool]:
    """The variables of a root, its modules left out, each with whether it has a default."""
    variables: dict[str, bool] = {}
    for path in sorted((AZURE / root).glob("*.tf")):
        source = path.read_text(encoding="utf-8")
        for found in VARIABLE.finditer(source):
            variables[found.group(1)] = DEFAULT.search(found.group(2)) is not None
    assert variables, f"no variable found in infra/azure/{root}"
    return variables


@dataclass
class Run:
    """One run of tf.sh: its exit status, its output, and what the fakes received."""

    status: int
    stdout: str
    stderr: str
    terraform: list[dict[str, Any]]
    az: list[str]

    @property
    def tf_vars(self) -> set[str]:
        assert len(self.terraform) == 1
        return {name.removeprefix("TF_VAR_") for name in self.terraform[0]["TF_VAR_"]}


@pytest.fixture
def tf_sh(tmp_path: Path) -> Any:
    """Run tools/tf.sh with the fakes first on PATH and nothing of yours in the environment."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, script in (("az", FAKE_AZ), ("terraform", FAKE_TERRAFORM)):
        path = bin_dir / name
        path.write_text(script, encoding="utf-8")
        path.chmod(path.stat().st_mode | stat.S_IXUSR)
    store = tmp_path / "store.tsv"
    terraform_log = tmp_path / "terraform.jsonl"
    az_log = tmp_path / "az.log"

    def run(
        *arguments: str,
        environment: dict[str, str] | None = None,
        values: dict[str, str] | None = None,
    ) -> Run:
        if len(arguments) >= 2:
            assert arguments[1] in ALLOWED, "only plan, init and output run through the fake"
        store_values = values or STORE_VALUES
        lines = [f"{key}\t{value}" for key, value in store_values.items()]
        store.write_text("\n".join(lines) + "\n", encoding="utf-8")
        for log in (terraform_log, az_log):
            log.unlink(missing_ok=True)
        env = {
            "PATH": f"{bin_dir}{os.pathsep}/usr/bin{os.pathsep}/bin",
            "HOME": str(tmp_path),
            "LC_ALL": "C",
            "FAKE_STORE": str(store),
            "FAKE_TERRAFORM_LOG": str(terraform_log),
            "FAKE_AZ_LOG": str(az_log),
            **(environment or {}),
        }
        done = subprocess.run(  # noqa: S603 - the repository's own script, with fakes on PATH
            [BASH, str(TF_SH), *arguments],
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        calls = []
        if terraform_log.exists():
            calls = [json.loads(line) for line in terraform_log.read_text("utf-8").splitlines()]
        az = az_log.read_text("utf-8").splitlines() if az_log.exists() else []
        for call in calls:
            assert call["args"][1] in ALLOWED
        printed = done.stdout + done.stderr
        made_up = (SUBSCRIPTION_ID, TENANT_ID, STATE_ACCOUNT, CONFIG_STORE, *store_values.values())
        for value in made_up:
            assert value not in printed, "tf.sh printed a value"
        return Run(done.returncode, done.stdout, done.stderr, calls, az)

    return run


def lab_environment(root: str) -> dict[str, str]:
    return {IMAGE_VERSION: EXACT_IMAGE_VERSION} if root == "lab" else {}


# --- Roots ---------------------------------------------------------------------------------


@pytest.mark.parametrize("root", ROOTS)
def test_req_130_each_root_runs_in_its_own_folder(tf_sh: Any, root: str) -> None:
    """REQ-130: tf.sh accepts budget beside permanent and lab, and runs Terraform with -chdir on
    the root's own folder and your arguments, as they were given."""
    run = tf_sh(root, "plan", "-input=false", environment=lab_environment(root))
    assert (run.status, run.stdout, run.stderr) == (0, "", "")
    assert len(run.terraform) == 1
    chdir, *rest = run.terraform[0]["args"]
    assert Path(chdir.removeprefix("-chdir=")).resolve() == (AZURE / root).resolve()
    assert chdir.startswith("-chdir=")
    assert rest == ["plan", "-input=false"]
    assert run.terraform[0]["ARM_"] == ["ARM_SUBSCRIPTION_ID", "ARM_TENANT_ID"]


@pytest.mark.parametrize("root", ["aws", "Budget", "budgets", "permanent/../lab", ""])
def test_req_130_any_other_root_is_a_usage_error(tf_sh: Any, root: str) -> None:
    """REQ-130: a root that is not one of the three stops with status 2, before any call."""
    run = tf_sh(root, "plan")
    assert (run.status, run.stdout, run.stderr) == (2, "", UNKNOWN_ROOT)
    assert (run.terraform, run.az) == ([], [])


@pytest.mark.parametrize("arguments", [(), ("budget",), ("lab",), ("permanent",)])
def test_req_130_too_few_arguments_is_a_usage_error(tf_sh: Any, arguments: tuple[str, ...]) -> None:
    """REQ-130: a root and at least one Terraform argument, or status 2 and the usage line."""
    run = tf_sh(*arguments)
    assert (run.status, run.stdout, run.stderr) == (2, "", USAGE)
    assert (run.terraform, run.az) == ([], [])


# --- The values each root gets -------------------------------------------------------------


@pytest.mark.parametrize("root", ROOTS)
def test_req_130_each_root_gets_only_the_private_values_it_declares(tf_sh: Any, root: str) -> None:
    """REQ-130, REQ-103.5: a root receives the private values its own variables declare, and no
    other: the budget root gets operator_email alone. Every variable a root declares without a
    default is given."""
    run = tf_sh(root, "plan", environment=lab_environment(root))
    assert run.status == 0
    variables = declared(root)
    expected = private_variables() & set(variables)
    given = run.tf_vars - ({"rancher_image_version"} if root == "lab" else set())
    assert given == expected
    assert given <= set(variables)
    assert {name for name, has_default in variables.items() if not has_default} <= given
    assert "a_key_no_root_declares" not in given


def test_req_130_the_budget_root_gets_your_email_address_alone(tf_sh: Any) -> None:
    """REQ-130: the budget's alerts need operator_email, and the budget root is given nothing
    else, not even the state account's name."""
    run = tf_sh("budget", "plan")
    assert run.tf_vars == {"operator_email"}


def test_req_130_a_root_never_reads_a_value_it_does_not_declare(tf_sh: Any) -> None:
    """REQ-130, REQ-103.5: a malformed allowlist stops the lab, which reads it, with the key's
    name and not its value; the budget root does not read it and runs."""
    values = {**STORE_VALUES, "allowlist-cidrs": "192.0.2.10/32; made-up-bad-range"}
    lab = tf_sh("lab", "plan", environment=lab_environment("lab"), values=values)
    assert lab.status == 1
    assert lab.stderr == (
        "tf.sh: the key allowlist-cidrs must hold IPv4 ranges separated by commas\n"
    )
    assert "made-up-bad-range" not in lab.stdout + lab.stderr
    assert lab.terraform == []
    budget = tf_sh("budget", "plan", values=values)
    assert budget.status == 0
    assert budget.tf_vars == {"operator_email"}


@pytest.mark.parametrize("root", ROOTS)
def test_req_130_init_passes_the_state_account_to_every_root(tf_sh: Any, root: str) -> None:
    """REQ-130: init gets the backend's storage account, found in rg-sre-lab-state, for every
    root, before your own arguments."""
    run = tf_sh(root, "init", "-lockfile=readonly")
    assert run.status == 0
    assert run.terraform[0]["args"][1:] == [
        "init",
        f"-backend-config=storage_account_name={STATE_ACCOUNT}",
        "-lockfile=readonly",
    ]


@pytest.mark.parametrize("root", ROOTS)
def test_req_130_tf_sh_only_reads_from_azure(tf_sh: Any, root: str) -> None:
    """REQ-130, REQ-103.5: the five calls to az are reads: the subscription, the tenant, the
    state account, the store, and the store's values."""
    run = tf_sh(root, "output", environment=lab_environment(root))
    assert run.status == 0
    assert run.az == AZ_CALLS


# --- The lab's image version ---------------------------------------------------------------


@pytest.mark.parametrize("version", [None, "", "latest"])
def test_req_112_the_lab_plan_needs_an_exact_image_version(tf_sh: Any, version: str | None) -> None:
    """REQ-112.1: the lab's VM image is pinned by you for each plan; without an exact version,
    or with CI's placeholder, tf.sh stops with status 2 before any call."""
    environment = {} if version is None else {IMAGE_VERSION: version}
    run = tf_sh("lab", "plan", environment=environment)
    assert run.status == 2
    assert run.stderr.startswith("tf.sh: set TF_VAR_rancher_image_version to an exact")
    assert (run.terraform, run.az) == ([], [])


@pytest.mark.parametrize(
    ("root", "arguments"),
    [
        ("lab", ("init", "-lockfile=readonly")),
        ("lab", ("output", "-raw", "rancher_public_ip")),
        ("budget", ("plan",)),
        ("permanent", ("plan",)),
    ],
)
def test_req_112_only_the_lab_plan_asks_for_the_image_version(
    tf_sh: Any, root: str, arguments: tuple[str, ...]
) -> None:
    """REQ-112.1: init and output need no image version, and neither do the other two roots."""
    run = tf_sh(root, *arguments)
    assert run.status == 0
    assert run.terraform[0]["args"][1] == arguments[0]
    assert IMAGE_VERSION not in run.terraform[0]["TF_VAR_"]
