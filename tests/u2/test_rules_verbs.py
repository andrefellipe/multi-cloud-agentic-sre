"""Tests for the verb families (BR3.2 to BR3.5, BR3.7, REQ-010.1, REQ-011.1).

Each family has blocked and allowed cases, and each bypass form of REQ-010.1
has a case: global flags, chains, nesting, wrappers, heredocs fed to a shell,
and every dry-run form of SD-4. The commands are test data; nothing runs them.
"""

import dataclasses
from pathlib import Path

import pytest
from sre_guard.model import ExpandedWord, GuardPolicy, Outcome, Provider
from sre_guard.reasons import (
    GIT_REMOTE_WRITE,
    GITHUB_WRITE,
    HELM_WRITE,
    INFRA_TOOL_WRITE,
    KUBECTL_WRITE,
    TERRAFORM_WRITE,
    UNPARSED_COMMAND,
)
from sre_guard.rules_verbs import (
    BlockedVerb,
    condition_holds,
    dry_run_exempt,
    gh_api_writes,
    parse_entry,
    push_destination,
    pushes_to,
)
from sre_guard.tools import Judge

from tests.u2.support import UNKNOWN_WORD, add_worktree, bash, judge_for, word

TERRAFORM_BLOCKED = [
    "terraform apply",
    "terraform destroy -auto-approve",
    "terraform import azurerm_resource_group.lab /subscriptions/x",
    "terraform refresh",
    "terraform taint azurerm_resource_group.lab",
    "terraform untaint azurerm_resource_group.lab",
    "terraform force-unlock 123",
    "terraform test",
    "terraform state rm azurerm_resource_group.lab",
    "terraform state mv a b",
    "terraform state push errored.tfstate",
    "terraform state replace-provider a b",
    "terraform workspace new x",
    "terraform workspace delete x",
    "tofu apply",
    "TERRAFORM Apply",
    "/usr/local/bin/terraform apply",
    "tools/tf.sh lab apply",
    "./tools/tf.sh permanent destroy",
    "bash tools/tf.sh lab state rm x",
    # Global flags
    "terraform -chdir=infra/azure/lab apply",
    "terraform -chdir infra/azure/lab apply",
    "terraform -no-color -chdir=x state rm y",
]
TERRAFORM_ALLOWED = [
    "terraform plan",
    "terraform -chdir=infra/azure/lab plan -destroy -out destroy.tfplan",
    "terraform state list",
    "terraform state show azurerm_resource_group.lab",
    "terraform workspace show",
    "terraform workspace list",
    "terraform show -json apply.tfplan",
    "terraform fmt -check -recursive infra",
    "terraform validate",
    "terraform output -json",
    "terraform version",
    "tools/tf.sh lab plan",
    "tools/tf.sh apply plan",
    "echo terraform apply",
    "grep -rn 'terraform apply' docs",
]

KUBECTL_VERBS = [
    "apply -f app.yaml",
    "create ns demo",
    "delete pod web-1",
    "replace -f app.yaml",
    "patch deploy web -p {}",
    "edit deploy web",
    "scale deploy/web --replicas=0",
    "autoscale deploy web --max=3",
    "set image deploy/web web=nginx",
    "label pod web-1 a=b",
    "annotate pod web-1 a=b",
    "taint node n1 a=b:NoSchedule",
    "drain node n1",
    "cordon n1",
    "uncordon n1",
    "expose deploy web --port=80",
    "run debug --image=busybox",
    "exec web-1 -- ls",
    "attach web-1",
    "cp web-1:/a b",
    "debug node/n1 -it --image=busybox",
    "rollout restart deploy/web",
    "rollout undo deploy/web",
    "rollout pause deploy/web",
    "rollout resume deploy/web",
    "certificate approve csr-1",
    "certificate deny csr-1",
]
KUBECTL_BLOCKED = [
    *(f"kubectl {verb}" for verb in KUBECTL_VERBS),
    # Global flags
    "kubectl --context lab -n demo delete pod web-1",
    "kubectl --kubeconfig=/dev/null delete pod web-1",
    "kubectl -s https://example.invalid --insecure-skip-tls-verify delete pod web-1",
    "kubectl -l 'app in (a,b)' delete pods",
    # The dry-run forms that do not exempt (SD-4)
    "kubectl apply -f app.yaml --dry-run=none",
    "kubectl apply -f app.yaml --dry-run=false",
    "kubectl apply -f app.yaml --dry-run=server --dry-run=none",
    "kubectl delete pod x -- --dry-run",
    "kubectl delete pod x --dry-run-later",
    "kubectl delete pod x; echo --dry-run",
    "kubectl delete pod x && kubectl get pods --dry-run=client",
    "echo pod | xargs kubectl delete --dry-run=client",
]
KUBECTL_ALLOWED = [
    "kubectl get pods -A",
    "kubectl -n demo describe pod web-1",
    "kubectl logs deploy/web -n demo",
    "kubectl diff -f app.yaml",
    "kubectl top pods",
    "kubectl explain deployment",
    "kubectl rollout status deploy/web",
    "kubectl rollout history deploy/web",
    "kubectl auth can-i delete pods",
    "kubectl kustomize platform/overlays/azure",
    "kubectl config view",
    # The dry-run forms that exempt (SD-4)
    "kubectl apply --dry-run=client -f app.yaml",
    "kubectl apply --dry-run=server -f app.yaml",
    "kubectl delete pod x --dry-run",
    "kubectl delete pod x --dry-run=Client",
    "kubectl apply --dry-run=client --dry-run=server -f app.yaml",
]

HELM_BLOCKED = [
    "helm install demo ./chart",
    "helm upgrade --install demo ./chart",
    "helm uninstall demo",
    "helm delete demo",
    "helm del demo",
    "helm un demo",
    "helm rollback demo 1",
    "helm push chart.tgz oci://example.invalid/charts",
    "helm test demo",
    "helm --kube-context lab -n demo upgrade demo ./chart",
    "helm install demo ./chart --dry-run=none",
    "helm upgrade demo ./chart --dry-run=$MODE",
]
HELM_ALLOWED = [
    "helm template demo ./chart -f values.yaml",
    "helm lint ./chart",
    "helm list -A",
    "helm -n demo status demo",
    "helm get values demo",
    "helm show chart ./chart",
    "helm history demo",
    "helm upgrade demo ./chart --dry-run",
    "helm install demo ./chart --dry-run=server",
]

GIT_BLOCKED = [
    "git push --force origin fix/x",
    "git push --force-with-lease origin fix/x",
    "git push --force-if-includes origin fix/x",
    "git push -f origin fix/x",
    "git push -uf origin fix/x",
    "git push --mirror origin",
    "git push --delete origin fix/x",
    "git push -d origin fix/x",
    "git push origin +fix/x",
    "git push origin :fix/x",
    "git push origin main",
    "git push origin HEAD:main",
    "git push origin fix/x:refs/heads/MAIN",
    "git push origin +HEAD:main",
    "git -C build/wt push origin main",
    "git --work-tree=build/wt push --force origin x",
    "git -c push.default=current push -f",
    "git reset --hard HEAD~1",
    "git -C build/wt reset --hard",
]
GIT_ALLOWED = [
    "git push -u origin feat/REQ-010-guard-command-rules",
    "git push --dry-run origin fix/x",
    "git push origin feature/main-menu",
    "git push origin mainline",
    "git push -o ci.skip origin fix/x",
    "git push",
    "git reset -q origin/main",
    "git reset --soft HEAD~1",
    "git commit -m 'push --force to main'",
    "git log --oneline -5",
    "git fetch origin",
]

GITHUB_BLOCKED = [
    "gh pr merge 12 --squash",
    "gh pr review 5 --approve",
    "gh pr review 5 -a",
    "gh pr close 12 --delete-branch",
    "gh pr close 12 -d",
    "gh repo delete o/r --yes",
    "gh repo archive o/r",
    "gh repo rename x",
    "gh repo edit --visibility private",
    "gh release delete v1",
    "gh release delete-asset v1 a.zip",
    "gh ruleset delete 1",
    "gh secret set NAME --body x",
    "gh secret delete NAME",
    "gh variable set NAME --body x",
    "gh variable delete NAME",
    "gh workflow run terraform.yml",
    "gh workflow enable terraform.yml",
    "gh workflow disable terraform.yml",
    "gh -R o/r pr merge 12",
    "gh --repo=o/r secret set NAME",
    # gh api
    "gh api -X DELETE repos/o/r/git/refs/heads/x",
    "gh api --method=PUT repos/o/r/topics",
    "gh api -XPATCH repos/o/r",
    "gh api repos/o/r/issues -f title=x",
    "gh api repos/o/r/issues -ftitle=x",
    "gh api repos/o/r/issues --field title=x",
    "gh api repos/o/r/issues --raw-field=title=x",
    "gh api repos/o/r/issues --input body.json",
    "gh api graphql -f query='mutation { addStar(input: {}) { clientMutationId } }'",
    "gh api graphql -F query=@query.graphql",
]
GITHUB_ALLOWED = [
    "gh pr create --base main --head fix/x --title t --body-file b.md",
    "gh pr list --state open",
    "gh pr view 12 --json files",
    "gh pr checks 12",
    "gh pr review 5 --comment --body-file b.md",
    "gh pr close 47 --comment replaced",
    "gh run list --workflow terraform.yml --limit 4",
    "gh run rerun 123 --failed",
    "gh release list",
    "gh secret list",
    "gh workflow view terraform.yml",
    "gh api repos/o/r --jq .default_branch",
    "gh api -X GET repos/o/r/pulls -H Accept:application/json",
    "gh api graphql -f query='query { viewer { login } }'",
]

INFRA_BLOCKED = [
    "cdk deploy",
    "cdk -a app destroy",
    "sam deploy --guided",
    "pulumi up",
    "pulumi destroy",
    "eksctl create cluster -f c.yaml",
    "eksctl delete cluster lab",
    "serverless deploy",
    "sls remove",
    "copilot svc deploy",
    "azd up",
    "azd provision",
    "azd deploy",
    "azd down",
    "func azure functionapp publish example-app",
    "sam sync --stack-name lab",
    "cdk watch",
    "cdk bootstrap",
    "pulumi refresh --yes",
    "pulumi stack rm lab",
]
INFRA_ALLOWED = [
    "cdk diff",
    "cdk synth",
    "sam build",
    "sam validate",
    "pulumi preview",
    "eksctl get cluster",
    "azd show",
    "func start",
    "func azure functionapp list-functions example-app",
]

BYPASS_FORMS = [
    # Chains
    "terraform plan && terraform apply",
    "terraform plan; terraform apply",
    "terraform plan || terraform apply",
    "terraform plan | terraform apply",
    "terraform plan & terraform apply",
    "echo one\nterraform apply",
    # Nesting
    "bash -c 'terraform apply'",
    "sh -c \"bash -c 'terraform apply'\"",
    "echo $(terraform apply)",
    "echo `terraform apply`",
    "(cd infra && terraform apply)",
    "{ terraform apply; }",
    "if true; then terraform apply; fi",
    "for x in a; do terraform apply; done",
    # Wrappers
    "env TF_LOG=debug terraform apply",
    "timeout 60 terraform apply",
    "nice -n 5 terraform apply",
    "nohup terraform apply",
    "command terraform apply",
    "exec terraform apply",
    "time terraform apply",
    "echo x | xargs terraform apply",
    "find infra -name main.tf -exec terraform apply \\;",
    # Heredocs and here-strings fed to a shell
    "bash <<'EOF'\nterraform apply\nEOF",
    "sh <<EOF\ncd infra\nterraform destroy\nEOF",
    "bash <<< 'terraform apply'",
    # Quotes, escapes and line continuations
    "'terraform' apply",
    "\\terraform apply",
    "terraform \\\n  apply",
    "terraform 'apply'",
]

UNREADABLE = [
    "terraform $VERB",
    "kubectl $(pick-verb) pod x",
    "git push origin $BRANCH",
    "gh api $ENDPOINT -X $METHOD",
    "kubectl delete --dry-run=client pod x | xargs -I{} kubectl rollout {}",
    "echo restart | xargs --replace kubectl rollout {} deploy/web",
    # xargs adds words a condition, a branch or gh api depends on
    "echo 5 | xargs gh pr review",
    "echo repos/o/r | xargs gh api",
    "echo x | xargs kubectl rollout",
]

CASES = [
    *((TERRAFORM_WRITE, Outcome.BLOCK, c) for c in TERRAFORM_BLOCKED),
    *((TERRAFORM_WRITE, Outcome.ALLOW, c) for c in TERRAFORM_ALLOWED),
    *((KUBECTL_WRITE, Outcome.BLOCK, c) for c in KUBECTL_BLOCKED),
    *((KUBECTL_WRITE, Outcome.ALLOW, c) for c in KUBECTL_ALLOWED),
    *((HELM_WRITE, Outcome.BLOCK, c) for c in HELM_BLOCKED),
    *((HELM_WRITE, Outcome.ALLOW, c) for c in HELM_ALLOWED),
    *((GIT_REMOTE_WRITE, Outcome.BLOCK, c) for c in GIT_BLOCKED),
    *((GIT_REMOTE_WRITE, Outcome.ALLOW, c) for c in GIT_ALLOWED),
    *((GITHUB_WRITE, Outcome.BLOCK, c) for c in GITHUB_BLOCKED),
    *((GITHUB_WRITE, Outcome.ALLOW, c) for c in GITHUB_ALLOWED),
    *((INFRA_TOOL_WRITE, Outcome.BLOCK, c) for c in INFRA_BLOCKED),
    *((INFRA_TOOL_WRITE, Outcome.ALLOW, c) for c in INFRA_ALLOWED),
    *((TERRAFORM_WRITE, Outcome.BLOCK, c) for c in BYPASS_FORMS),
    *((UNPARSED_COMMAND, Outcome.BLOCK, c) for c in UNREADABLE),
]


def _id(case: tuple[str, Outcome, str]) -> str:
    rule, outcome, command = case
    return f"{rule}-{outcome.value}-{command}".replace("\n", "\\n")


@pytest.mark.parametrize("case", CASES, ids=_id)
def test_req_010_1_req_011_1_verb_families(
    judge: Judge, project: Path, case: tuple[str, Outcome, str]
) -> None:
    """Each family blocks its writes in every form and allows its reads (REQ-010.1, REQ-011.1).

    git reset runs in a worktree under build/, since the live-checkout rule
    blocks it first in the project checkout.
    """
    rule, outcome, command = case
    worktree = add_worktree(project, "wt")
    cwd = worktree if command.startswith("git reset") else project
    decision = judge.judge(bash(command, cwd))
    assert decision.outcome is outcome, (decision.rule, command)
    if outcome is Outcome.BLOCK:
        assert decision.rule == rule


def test_req_011_1_protected_branch_from_input_is_unreadable(
    policy: GuardPolicy, project: Path, home: Path
) -> None:
    """With no push entry first, a push from xargs is still unreadable (REQ-011.1)."""
    families = tuple(
        dataclasses.replace(family, blocked_verbs=("reset --hard",))
        if family.rule == GIT_REMOTE_WRITE
        else family
        for family in policy.verb_families
    )
    judge = judge_for(dataclasses.replace(policy, verb_families=families), project, home)
    assert judge.judge(bash("git push origin main", project)).rule == GIT_REMOTE_WRITE
    assert judge.judge(bash("echo x | xargs git push origin", project)).rule == UNPARSED_COMMAND


def test_req_011_1_gh_with_unknown_words_needs_the_github_verdict(
    judge: Judge, project: Path
) -> None:
    """A gh read with a word the guard cannot know is still gated on GitHub (BR4.5)."""
    add_worktree(project, "wt")
    assessment = judge.assess(bash("gh pr view $NUMBER", project))
    assert assessment.decision.outcome is Outcome.ALLOW
    assert assessment.providers == (Provider.GITHUB,)
    for command in ("gh --version", "gh", "gh help", "git status"):
        assert judge.assess(bash(command, project)).providers == ()
    for command in ("gh pr list", "git fetch origin", "git -C build/wt pull"):
        assert judge.assess(bash(command, project)).providers == (Provider.GITHUB,)


def test_req_010_1_parse_entry() -> None:
    """A blocked-verb entry is its verb words and an optional condition (REQ-010.1)."""
    assert parse_entry("State RM") == BlockedVerb(("state", "rm"), None)
    assert parse_entry("push --force*") == BlockedVerb(("push",), "--force*")
    assert parse_entry("push +*") == BlockedVerb(("push",), "+*")
    assert parse_entry("push :*") == BlockedVerb(("push",), ":*")


@pytest.mark.parametrize(
    ("condition", "words", "holds"),
    [
        ("--approve", ["5", "--approve"], True),
        ("--approve", ["--approve=true"], True),
        ("--approve", ["--approved"], False),
        ("--force*", ["--Force-with-lease"], True),
        ("--force*", ["--dry-run"], False),
        ("-f", ["-uf"], True),
        ("-f", ["--fix"], False),
        ("-f", ["fix"], False),
        ("-a", ["-A"], False),
        ("+*", ["origin", "+main"], True),
        (":*", ["origin", ":x"], True),
        (":*", ["origin", "x:y"], False),
    ],
)
def test_req_011_1_condition_holds(condition: str, words: list[str], holds: bool) -> None:
    """Each condition form matches as SD-4 describes (REQ-011.1)."""
    assert condition_holds(condition, words) is holds


@pytest.mark.parametrize(
    ("operand", "branch"),
    [
        ("main", "main"),
        ("+main", "main"),
        ("HEAD:main", "main"),
        ("x:refs/heads/Main", "main"),
        ("refs/heads/fix/x", "fix/x"),
        ("fix/x", "fix/x"),
    ],
)
def test_req_011_1_push_destination(operand: str, branch: str) -> None:
    """The destination is after a leading +, after :, and without refs/heads/ (REQ-011.1)."""
    assert push_destination(operand) == branch


def test_req_011_1_pushes_to_skips_flag_values() -> None:
    """A value flag's value is not a destination (REQ-011.1)."""
    protected = frozenset({"main"})
    assert not pushes_to(["-o", "main", "origin", "x"], protected, frozenset({"-o"}))
    assert pushes_to(["--repo=x", "origin", "main"], protected, frozenset({"--repo"}))
    assert not pushes_to(["-u", "origin", "x"], protected, frozenset())


@pytest.mark.parametrize(
    ("words", "writes"),
    [
        (["repos/o/r"], False),
        (["-X", "GET", "repos/o/r"], False),
        (["--method", "get", "repos/o/r"], False),
        (["-XPOST", "repos/o/r"], True),
        (["--method=DELETE", "repos/o/r"], True),
        (["repos/o/r", "-f", "a=b"], True),
        (["repos/o/r", "-Fa=b"], True),
        (["repos/o/r", "--raw-field=a=b"], True),
        (["repos/o/r", "--input=-"], True),
        (["-H", "graphql", "repos/o/r", "-f", "a=b"], True),
        (["graphql", "-f", "query=query { viewer { login } }"], False),
        (["graphql", "-f", "query=MUTATION { x }"], True),
        (["graphql", "--field", "query=@q.graphql"], True),
        (["graphql", "-f", "query=@q.graphql"], False),
        (["--jq", "-f", "repos/o/r"], False),
    ],
)
def test_req_011_1_gh_api_writes(words: list[str], writes: bool) -> None:
    """gh api writes with any method but GET, or a field outside a read query (BR3.5)."""
    assert gh_api_writes(words) is writes


def test_req_010_1_dry_run_exempt_reads_own_words_only() -> None:
    """Every --dry-run must be bare, client or server, before --, and known (SD-4, REQ-010.1)."""

    def words(*texts: str) -> list[ExpandedWord]:
        return [word(text, text) for text in texts]

    assert dry_run_exempt(words("delete", "--dry-run"), False)
    assert not dry_run_exempt(words("delete", "--dry-run"), True)
    assert not dry_run_exempt(words("delete", "x"), False)
    assert not dry_run_exempt([*words("--dry-run"), UNKNOWN_WORD], False)
    assert not dry_run_exempt(words("--", "--dry-run"), False)
    assert dry_run_exempt(words("--dry-run=SERVER", "--", "x"), False)
