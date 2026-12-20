"""Parity with ``guard-bash.sh``'s own suite, ``test-guard.sh`` (REQ-010.1, REQ-011.1 to REQ-011.3).

The wiring PR (plan Step 51) retired both shell files, after checking that every
one of the suite's 174 ``check`` lines is below, in order, with the same status
and command. This file is where those cases live on.

Each case below is a ``check`` line of the retired ``tools/claude-hooks/test-guard.sh``,
in its order, with the exit status ``guard-bash.sh`` gave it: 2 blocks, 0 allows.
The new guard decides each the same way, except where the design is stricter
or reads the command differently, and each such case is in ``DIFFERENT`` with
its reason. The two differences the plan allows are ``--dry-run`` values and
every ``aws`` command, which AWS being out of scope now blocks (BR3.9).

The suite's other checks (an invalid byte, odd input, and what the audit line
holds) are at the end, run through :func:`sre_guard.main.run`.
"""

import io
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from sre_guard.main import run
from sre_guard.model import Outcome
from sre_guard.reasons import AWS_NOT_IN_SCOPE, CREDENTIAL_SWITCH, GUARD_INPUT
from sre_guard.tools import HookCall, Judge

from tests.u2.support import POLICY_FILE, SESSION

CASES: list[tuple[int, str]] = [
    # Allowed
    (0, "terraform plan -out tfplan"),
    (0, "terraform plan"),
    (0, "kubectl get pods -A"),
    (0, "kubectl diff -f platform/app.yaml"),
    (0, "kubectl apply --dry-run=client -f platform/app.yaml"),
    (0, "helm template demo ./chart"),
    (0, "git push origin feature/agent-graph"),
    (0, "git push -u origin feature/fix-flag"),
    (0, "rm -rf build/"),
    (0, "aws sts get-caller-identity"),
    (0, "az aks list -o table"),
    # Blocked
    (2, "terraform apply -auto-approve"),
    (2, "cd infra/aws && terraform destroy"),
    (2, "kubectl delete pod web-1 -n demo"),
    (2, "kubectl apply -f platform/app.yaml"),
    (2, "kubectl rollout restart deploy/web"),
    (2, "helm upgrade --install demo ./chart"),
    (2, "git push --force origin main"),
    (2, "git push origin main -f"),
    (2, "git reset --hard HEAD~1"),
    (2, "rm -rf ~"),
    (2, "aws ec2 terminate-instances --instance-ids i-0abc"),
    (2, "aws s3 rb s3://lab-bucket --force"),
    (2, "aws eks delete-cluster --name lab"),
    (2, "az group delete -n rg-sre-lab --yes"),
    # Flags between the tool and its verb do not hide the verb
    (2, "terraform -chdir=infra/azure/lab apply -auto-approve"),
    (2, "terraform -chdir=infra/azure/lab destroy"),
    (2, "tools/tf.sh lab apply"),
    (2, "tools/tf.sh lab destroy -auto-approve"),
    (2, "./tools/tf.sh permanent apply"),
    (2, "terraform state rm azurerm_resource_group.lab"),
    (2, "terraform -chdir=infra/azure/lab import azurerm_resource_group.lab /subscriptions/x"),
    (2, "kubectl -n demo delete pod web-1"),
    (2, "kubectl --context lab -n demo scale deploy/web --replicas=0"),
    (2, "kubectl -n demo set image deploy/web web=nginx"),
    (2, "helm -n demo upgrade demo ./chart"),
    (2, "helm --kube-context lab uninstall demo"),
    (2, "/usr/local/bin/terraform apply"),
    (2, "env TF_LOG=debug terraform apply"),
    (2, "bash -c 'kubectl delete ns demo'"),
    (2, "echo ok && tools/tf.sh lab apply"),
    # A dry run counts only on the command that carries the flag
    (2, "kubectl delete ns demo; echo --dry-run"),
    (2, "kubectl delete pod x # --dry-run"),
    (2, "kubectl delete pod x && kubectl get pods --dry-run=client"),
    (2, "kubectl apply -f platform/app.yaml --dry-run=none"),
    (0, "kubectl -n demo apply --dry-run=server -f platform/app.yaml"),
    (0, "helm -n demo upgrade demo ./chart --dry-run"),
    # Pushes: forced, to main, and merges belong to the human
    (2, "git push origin +main"),
    (2, "git push origin +feature/x:feature/x"),
    (2, "git push --force-with-lease=main origin feature/x"),
    (2, "git -C build/wt push origin main"),
    (2, "git push origin HEAD:main"),
    (2, "gh pr merge 12 --squash"),
    (2, "gh api -X DELETE repos/o/r/git/refs/heads/x"),
    (2, "gh api --method PUT repos/o/r/private-vulnerability-reporting"),
    (0, "git push -u origin fix/guard-hook-command-forms"),
    (0, "git push -q -u origin chore/maintain-docs"),
    (0, "git reset -q origin/main"),
    (0, "gh pr create --base main --head fix/x --title t --body-file b.md"),
    (0, "gh pr checks 12"),
    (0, "gh api repos/o/r/environments/terraform-plan --jq .id"),
    # Cloud writes, not only deletes
    (2, "az keyvault purge --name kv-x"),
    (2, "az vm run-command invoke -g rg -n vm --command-id RunShellScript"),
    (2, "az role assignment create --assignee x --role Owner --scope /subscriptions/x"),
    (2, "az ad sp create-for-rbac --name x"),
    (2, "az keyvault secret set --vault-name kv --name n --value v"),
    (2, "az aks get-credentials -g rg -n aks"),
    (2, "az provider register --namespace Microsoft.AlertsManagement"),
    (2, "az rest --method put --url https://management.azure.com/x"),
    (2, "az rest -m DELETE --url https://management.azure.com/x"),
    (2, "aws s3 rm s3://lab-bucket/key"),
    (2, "aws --profile lab ec2 terminate-instances --instance-ids i-0abc"),
    (0, "az provider show --namespace Microsoft.AlertsManagement --query registrationState -o tsv"),
    (0, "az resource list -g rg-sre-lab --query [].name -o tsv"),
    (0, "az rest --method get --url https://management.azure.com/x"),
    (0, "az monitor activity-log list -g rg --offset 40m"),
    (0, "az grafana data-source list -n amg -g rg"),
    (0, "aws --profile lab s3 ls"),
    # Ordinary work stays allowed
    (0, "terraform -chdir=infra/azure/lab validate -no-color"),
    (0, "terraform -chdir=infra/azure/lab init -backend=false -lockfile=readonly"),
    (0, "terraform fmt -check -recursive infra"),
    (0, "terraform -chdir=infra/azure/lab plan -destroy"),
    (0, "tools/tf.sh permanent output -json rancher_configuration"),
    (0, "tools/tf.sh lab plan"),
    (0, "kubectl kustomize platform/overlays/azure"),
    (0, "kubectl -n demo get pods -o wide"),
    (0, "helm template demo ./chart -f values.yaml"),
    (0, "gh run list --workflow terraform.yml --limit 4"),
    (0, "ls infra/aws infra/azure"),
    # A line break separates commands like a semicolon does; a backslash joins lines
    (2, "echo one\nterraform -chdir=x apply"),
    (0, "kubectl get pods\necho delete"),
    (2, "terraform \\\n  -chdir=infra/azure/lab \\\n  apply -auto-approve"),
    (2, "kubectl -n demo \\\n  delete pod web-1"),
    (2, "tools/tf.sh lab \\\n  apply"),
    (2, "git push \\\n  --force origin fix/x"),
    # Quotes, case, tabs and wrappers do not hide a command
    (2, '"kubectl" delete ns demo'),
    (2, "'terraform' apply"),
    (2, "\\terraform apply"),
    (2, 'bash -c "kubectl delete ns demo"'),
    (2, "echo $(terraform apply)"),
    (2, "echo `helm uninstall demo`"),
    (2, "echo ns | xargs kubectl delete ns"),
    (2, "(cd infra/azure/lab && terraform apply)"),
    (2, "kubectl\tdelete\tpod\tx"),
    (2, "tofu -chdir=infra/azure/lab apply"),
    (2, "Terraform Apply"),
    (2, "kubectl run debug --image=busybox"),
    (2, "terraform -chdir=infra/azure/lab force-unlock 123"),
    # A separator inside a URL or a selector does not hide the verb or the method
    (2, 'gh api "repos/o/r/pulls?state=open&per_page=5" -X DELETE'),
    (2, 'az rest --url "https://management.azure.com/x?api-version=1&$expand=y" --method put'),
    (2, "kubectl -l 'app in (a,b)' delete pods"),
    (2, "az rest --method Put --url https://management.azure.com/x"),
    (2, "gh api --method Delete repos/o/r/git/refs/heads/x"),
    (2, "gh api -X PATCH repos/o/r"),
    # More pushes and GitHub writes that are the human's
    (2, "git push -uf origin fix/x"),
    (2, "git push -fu origin fix/x"),
    (2, "git push --force-if-includes origin fix/x"),
    (2, "git push --mirror origin"),
    (2, "git push origin --delete fix/x"),
    (2, "git push origin :fix/x"),
    (2, "git push origin HEAD:refs/heads/main"),
    (2, 'git push origin "main"'),
    (2, "gh repo delete o/r --yes"),
    (2, "gh secret set NAME --body x"),
    (2, "gh pr close 12 --delete-branch"),
    (2, "gh workflow run terraform.yml"),
    (0, "gh pr close 47 --comment replaced"),
    (0, "gh run rerun 123 --failed"),
    (0, "git push --dry-run origin fix/x"),
    # More cloud writes and deletes
    (2, "az storage blob upload --account-name a --container-name c --file f"),
    (2, "az resource move --destination-group rg --ids x"),
    (2, "az vm resize -g rg -n vm --size Standard_D2s_v4"),
    (2, "az aks enable-addons -g rg -n aks --addons monitoring"),
    (2, "az keyvault recover --name kv"),
    (2, "az account set --subscription lab"),
    (2, "aws s3 mv s3://a/k s3://b/k"),
    (2, "rm -r -f /"),
    (2, "rm -rf ~/"),
    (2, 'rm -rf "/"'),
    (2, "rm -rf /*"),
    (2, "rm -rf $HOME"),
    # Writes that reach a cluster or an account by a side door
    (2, "kubectl exec web-1 -- rm -rf /data"),
    (2, "kubectl debug node/x -it --image=busybox"),
    (2, "kubectl certificate approve csr-1"),
    (2, "helm push chart.tgz oci://x"),
    (2, "terraform workspace new x"),
    (2, "gh pr review 5 --approve"),
    (2, "gh ruleset delete 1"),
    (2, "gh repo edit --visibility private"),
    (2, "az resource invoke-action --action restart --ids x"),
    (2, "az logout"),
    (2, "aws ec2 stop-instances --instance-ids i-0"),
    (2, "aws lambda update-function-code --function-name f --zip-file fileb://a.zip"),
    (0, "aws sts get-caller-identity --profile lab"),
    (0, "aws ec2 describe-instances"),
    (0, "gh pr review 5 --comment --body-file b.md"),
    (0, "terraform workspace show"),
    (0, "kubectl logs deploy/web -n demo"),
    # A verb is a whole word, and a flag's value is not a verb
    (0, "terraform -chdir=infra/azure/lab plan -out apply.tfplan"),
    (0, "terraform -chdir=infra/azure/lab show -json destroy.tfplan"),
    (0, "terraform fmt -check import.tf"),
    (0, "kubectl diff -f patch.yaml"),
    (0, "kubectl auth can-i delete pods"),
    (0, "grep -rn foo infra/aws rm.txt"),
    (0, "az deployment group show -g rg -n create-lab"),
    (0, "az keyvault secret list --vault-name kv --query reset-x"),
    (0, 'az aks show -g rg -n aks --query "agentPoolProfiles[].{n:name, scale:count}"'),
    (0, "az rest --method post --url https://api.loganalytics.io/v1/workspaces/x/query --body q"),
    (0, "rm -rf build/tmp"),
    (0, "rm -f /private/tmp/x.log"),
    # It fails closed on text that only mentions a forbidden command
    (2, "git commit -m 'docs: explain kubectl apply'"),
    # An argument that looks like a verb never reaches the audit log
    (2, "az keyvault delete-S3cretValue9 --name kv"),
    (2, "aws secretsmanager delete-me-P4ssw0rd --secret-id x"),
    (2, "az group reset-Hunter2x"),
]
"""Every ``check`` of ``test-guard.sh``, in order, with ``guard-bash.sh``'s exit status."""

DESCRIBED = {"terraform plan": "Plan before a human runs terraform apply"}
"""The one case ``test-guard.sh`` gives a description, which is not part of the command."""

DIFFERENT: dict[str, tuple[Outcome, str]] = {
    "az keyvault secret list --vault-name kv --query reset-x": (
        Outcome.BLOCK,
        "stricter: keyvault secret is a secret read, blocked even though it reads (BR3.8)",
    ),
    "az rest --method post --url https://api.loganalytics.io/v1/workspaces/x/query --body q": (
        Outcome.BLOCK,
        "stricter: az rest passes only as a GET on Azure Resource Manager (SD-5)",
    ),
    "git reset -q origin/main": (
        Outcome.BLOCK,
        "stricter: any reset in the project checkout is live-checkout; a worktree under build/ "
        "allows it",
    ),
    "git commit -m 'docs: explain kubectl apply'": (
        Outcome.ALLOW,
        "the quote-aware parser reads the message as one word of data, not a command (SD-4)",
    ),
}
"""The cases the new guard decides differently from ``guard-bash.sh``, and why."""


def _expected(status: int, command: str) -> Outcome:
    if command in DIFFERENT:
        return DIFFERENT[command][0]
    if command.startswith("aws "):
        return Outcome.BLOCK
    return Outcome.BLOCK if status == 2 else Outcome.ALLOW


def _id(case: tuple[int, str]) -> str:
    return case[1].replace("\n", "\\n").replace("\t", "\\t")


TEST_GUARD_SH_CHECKS = 174
"""How many ``check`` lines test-guard.sh held when the wiring PR retired it."""


def test_req_010_1_the_cases_are_test_guard_sh() -> None:
    """The list still holds every check of the retired test-guard.sh, each once, so none
    is dropped (REQ-010.1).
    """
    assert not (POLICY_FILE.parent / "test-guard.sh").exists()
    assert len(CASES) == TEST_GUARD_SH_CHECKS
    assert len({command for _, command in CASES}) == len(CASES)
    assert set(DIFFERENT) <= {command for _, command in CASES}
    assert set(DESCRIBED) <= {command for _, command in CASES}


@pytest.mark.parametrize("case", CASES, ids=_id)
def test_req_010_1_parity_with_guard_bash(
    judge: Judge, project: Path, case: tuple[int, str]
) -> None:
    """Each case is decided as guard-bash.sh decides it, or as DIFFERENT says (REQ-010.1)."""
    status, command = case
    tool_input: dict[str, Any] = {"command": command}
    if command in DESCRIBED:
        tool_input["description"] = DESCRIBED[command]
    decision = judge.judge(HookCall(SESSION, "Bash", str(project), tool_input))
    assert decision.outcome is _expected(status, command), decision.rule


@pytest.mark.parametrize("command", [c for _, c in CASES if c.startswith("aws ")])
def test_req_011_3_every_aws_case_is_out_of_scope(
    judge: Judge, project: Path, command: str
) -> None:
    """Every aws case blocks: as aws-not-in-scope, or first as another profile (REQ-011.3)."""
    decision = judge.judge(HookCall(SESSION, "Bash", str(project), {"command": command}))
    expected = CREDENTIAL_SWITCH if "--profile lab " in f"{command} " else AWS_NOT_IN_SCOPE
    assert decision.rule == expected


@pytest.mark.parametrize("command", sorted(DIFFERENT))
def test_req_011_2_each_difference_is_real(judge: Judge, project: Path, command: str) -> None:
    """Each listed difference does differ from guard-bash.sh, so the list stays true."""
    status = next(s for s, c in CASES if c == command)
    decision = judge.judge(HookCall(SESSION, "Bash", str(project), {"command": command}))
    assert decision.outcome is not (Outcome.BLOCK if status == 2 else Outcome.ALLOW)
    assert DIFFERENT[command][1]


# The suite's other checks, through the guard's sequence ---------------------

FIXED_TIME = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)


def _run(project: Path, home: Path, data: bytes) -> tuple[bytes, list[dict[str, Any]]]:
    guard = project / "tools" / "claude-hooks"
    (guard / "guard-policy.toml").write_text(POLICY_FILE.read_text("utf-8"), "utf-8")
    stdout = io.BytesIO()
    run(
        guard_dir=guard,
        stdin=io.BytesIO(data),
        stdout=stdout,
        stderr=io.StringIO(),
        home=str(home),
        env={"HOME": str(home), "PATH": "/usr/bin:/bin"},
        check_runtime=list,
        now=lambda: FIXED_TIME,
    )
    log = project / "docs" / "evidence" / "hook-audit.jsonl"
    lines = [json.loads(line) for line in log.read_text("utf-8").splitlines() if line[:1] == "{"]
    return stdout.getvalue(), lines


def _bash(project: Path, command: str) -> bytes:
    payload = {
        "session_id": SESSION,
        "cwd": str(project),
        "hook_event_name": "PreToolUse",
        "tool_name": "Bash",
        "tool_input": {"command": command},
    }
    return json.dumps(payload).encode("utf-8")


def test_req_005_1_invalid_byte_before_a_write_is_blocked(project: Path, home: Path) -> None:
    """Input that is not UTF-8 blocks, as test-guard.sh's invalid byte did (REQ-005.1)."""
    data = _bash(project, "echo X ; terraform apply").replace(b"X", b"\xff\xfe")
    stdout, _ = _run(project, home, data)
    assert f"(rule {GUARD_INPUT})".encode() in stdout


@pytest.mark.parametrize("data", [b"", b"{}", b"not json"], ids=["empty", "no-fields", "not-json"])
def test_req_005_1_odd_input_is_blocked_not_allowed(project: Path, home: Path, data: bytes) -> None:
    """Stricter than guard-bash.sh, which allowed odd input: the new guard blocks (BR5.1)."""
    stdout, _ = _run(project, home, data)
    assert f"(rule {GUARD_INPUT})".encode() in stdout


AUDITED = [
    "terraform apply -auto-approve",
    "tools/tf.sh lab apply",
    "gh pr merge 12 --squash",
    "kubectl delete pod web-1 -n demo",
    "az keyvault purge --name kv-x",
    "aws s3 rb s3://lab-bucket --force",
    "az keyvault delete-S3cretValue9 --name kv",
    "aws secretsmanager delete-me-P4ssw0rd --secret-id x",
    "az group reset-Hunter2x",
]


def test_req_006_1_audit_lines_hold_the_rule_only(project: Path, home: Path) -> None:
    """A block's audit line holds a fixed rule name and no argument (REQ-006.1)."""
    for command in AUDITED:
        _run(project, home, _bash(project, command))
    log = (project / "docs" / "evidence" / "hook-audit.jsonl").read_text("utf-8")
    lines = [json.loads(line) for line in log.splitlines() if line[:1] == "{"]
    assert len(lines) == len(AUDITED)
    assert {line["rule"] for line in lines} == {
        "terraform-write",
        "github-write",
        "kubectl-write",
        "cloud-cli-not-read",
        "aws-not-in-scope",
    }
    for line in lines:
        assert set(line) == {"ts", "toolType", "rule"}
    for word in ("auto-approve", "web-1", "kv-x", "lab-bucket", "squash", "s3cret", "p4ssw0rd"):
        assert word not in log.casefold()
    assert "hunter2" not in log.casefold()
