"""The terraform workflow's list of Terraform inputs covers every file a root reads.

The workflow checks and plans the Terraform only when a pull request changes one
of its inputs (``inputs=(...)`` in .github/workflows/terraform.yml), so a file a
root reads with ``file()``, ``filebase64()`` or ``templatefile()`` and the list
leaves out changes cloud resources without a format check, a validate or a plan.
The gateway's policy was such a file until 2026-12-09: CI skipped the plan of #73,
which changed only that policy.

The list holds git pathspecs, in which ``*`` also matches ``/``; ``fnmatchcase``
reads them the same way.
"""

import re
from fnmatch import fnmatchcase
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "terraform.yml"
INFRA = REPO_ROOT / "infra"

INPUTS_BLOCK = re.compile(r"^\s*inputs=\(\n(?P<body>.*?)^\s*\)\s*$", re.MULTILINE | re.DOTALL)
FILE_CALL = re.compile(r"\b(?:file\w*|templatefile)\(")
MODULE_READ = re.compile(
    r"\b(?:file|filebase64|templatefile|filesha256|filebase64sha256)"
    r'\(\s*"\$\{path\.module\}/(?P<path>[^"$]+)"'
)


def listed_inputs(workflow: str) -> list[str]:
    """The pathspecs between ``inputs=(`` and its closing parenthesis, unquoted."""
    found = INPUTS_BLOCK.search(workflow)
    if found is None:
        raise ValueError("the workflow has no inputs=( ... ) list")
    return [line.strip().strip("'\"") for line in found["body"].splitlines() if line.strip()]


def code_lines(source: str) -> str:
    """Terraform without its comment lines, so a comment naming file() is not a read."""
    return "\n".join(
        line for line in source.splitlines() if not line.lstrip().startswith(("#", "//"))
    )


def reads(tf_file: Path, repo_root: Path) -> tuple[list[str], list[str]]:
    """The repository paths ``tf_file`` reads, and the file calls this test cannot follow."""
    source = code_lines(tf_file.read_text(encoding="utf-8"))
    paths = []
    for found in MODULE_READ.finditer(source):
        target = (tf_file.parent / found["path"]).resolve()
        paths.append(target.relative_to(repo_root).as_posix())
    unfollowed = []
    if len(FILE_CALL.findall(source)) != len(paths):
        unfollowed.append(tf_file.relative_to(repo_root).as_posix())
    return paths, unfollowed


def uncovered(paths: list[str], pathspecs: list[str]) -> list[str]:
    """The paths that no pathspec matches."""
    return [path for path in paths if not any(fnmatchcase(path, spec) for spec in pathspecs)]


def terraform_files() -> list[Path]:
    """The .tf files of every root and module, without what ``terraform init`` fetched."""
    return sorted(path for path in INFRA.rglob("*.tf") if ".terraform" not in path.parts)


def test_req_150_every_file_a_root_reads_is_a_listed_input() -> None:
    """REQ-150.1: a change to any file a root reads runs the format check, validate and plan."""
    pathspecs = listed_inputs(WORKFLOW.read_text(encoding="utf-8"))
    read_paths: list[str] = []
    unfollowed: list[str] = []
    for tf_file in terraform_files():
        paths, cannot_follow = reads(tf_file, REPO_ROOT)
        read_paths += paths
        unfollowed += cannot_follow

    assert unfollowed == [], 'a file call not written as file("${path.module}/...")'
    assert "infra/azure/permanent/policies/tool-gateway.xml" in read_paths
    assert uncovered(read_paths, pathspecs) == []


def test_req_150_a_read_the_list_leaves_out_is_reported(tmp_path: Path) -> None:
    """REQ-150.1: the gateway's policy before this fix: read by the root, missing from the list."""
    root = tmp_path / "infra" / "azure" / "permanent"
    root.mkdir(parents=True)
    tf_file = root / "gateway.tf"
    tf_file.write_text(
        '# file("${path.module}/policies/commented.xml") is not a read\n'
        'resource "x" "y" {\n'
        '  xml_content = file("${path.module}/policies/tool-gateway.xml")\n'
        '  custom_data = templatefile("${path.module}/templates/init.sh.tftpl", {})\n'
        "}\n",
        encoding="utf-8",
    )

    paths, unfollowed = reads(tf_file, tmp_path)

    assert paths == [
        "infra/azure/permanent/policies/tool-gateway.xml",
        "infra/azure/permanent/templates/init.sh.tftpl",
    ]
    assert unfollowed == []
    assert uncovered(paths, ["infra/*.tf", "infra/*/templates/*"]) == [
        "infra/azure/permanent/policies/tool-gateway.xml"
    ]
    assert uncovered(paths, ["infra/*/templates/*", "infra/*/policies/*"]) == []


def test_req_150_a_read_outside_infra_resolves_from_the_root(tmp_path: Path) -> None:
    """REQ-150.1: ``..`` in a read is followed, so the alert rules outside infra/ are checked."""
    root = tmp_path / "infra" / "azure" / "permanent"
    root.mkdir(parents=True)
    tf_file = root / "monitoring.tf"
    tf_file.write_text(
        'locals { rules = file("${path.module}/../../../platform/alerts/demo-fault.yaml") }\n',
        encoding="utf-8",
    )

    paths, _ = reads(tf_file, tmp_path)

    assert paths == ["platform/alerts/demo-fault.yaml"]
    assert uncovered(paths, ["infra/*.tf"]) == paths
    assert uncovered(paths, ["platform/alerts/demo-fault.yaml"]) == []


def test_req_150_a_file_call_this_test_cannot_follow_is_reported(tmp_path: Path) -> None:
    """REQ-150.1: a read through a variable is named, never passed over in silence."""
    root = tmp_path / "infra" / "azure" / "lab"
    root.mkdir(parents=True)
    tf_file = root / "main.tf"
    tf_file.write_text("locals { text = file(var.policy_path) }\n", encoding="utf-8")

    paths, unfollowed = reads(tf_file, tmp_path)

    assert paths == []
    assert unfollowed == ["infra/azure/lab/main.tf"]


def test_req_150_a_workflow_without_an_input_list_is_an_error() -> None:
    """REQ-150.1: a renamed or removed list fails the test instead of matching nothing."""
    with pytest.raises(ValueError, match=r"inputs=\("):
        listed_inputs("jobs:\n  plan:\n    runs-on: ubuntu-latest\n")
