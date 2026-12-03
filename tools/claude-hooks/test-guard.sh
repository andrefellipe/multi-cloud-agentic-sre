#!/usr/bin/env bash
# Tests for guard-bash.sh. Runs locally and in CI (methodology-checks).
# shellcheck disable=SC2016  # the cases are literal command text; nothing in them should expand
set -u
here="$(cd "$(dirname "$0")" && pwd)"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
pass=0
fail=0

check() { # expected_exit command [description]
  expected="$1"; cmd="$2"; desc="${3:-run a command}"
  # Encode the command as a JSON string: backslashes, quotes, tabs and line ends.
  esc=$(printf '%s' "$cmd" | sed -e 's/\\/\\\\/g' -e 's/"/\\"/g' -e 's/	/\\t/g' | awk 'NR > 1 { printf "\\n" } { printf "%s", $0 }')
  json=$(printf '{"tool_name":"Bash","tool_input":{"command":"%s","description":"%s"}}' "$esc" "$desc")
  printf '%s' "$json" | CLAUDE_PROJECT_DIR="$tmp" bash "$here/guard-bash.sh" >/dev/null 2>&1
  got=$?
  if [ "$got" -eq "$expected" ]; then
    pass=$((pass + 1))
  else
    fail=$((fail + 1))
    echo "FAIL (expected exit $expected, got $got): $cmd"
  fi
}

# Allowed
check 0 "terraform plan -out tfplan"
check 0 "terraform plan" "Plan before a human runs terraform apply"
check 0 "kubectl get pods -A"
check 0 "kubectl diff -f platform/app.yaml"
check 0 "kubectl apply --dry-run=client -f platform/app.yaml"
check 0 "helm template demo ./chart"
check 0 "git push origin feature/agent-graph"
check 0 "git push -u origin feature/fix-flag"
check 0 "rm -rf build/"
check 0 "aws sts get-caller-identity"
check 0 "az aks list -o table"

# Blocked
check 2 "terraform apply -auto-approve"
check 2 "cd infra/aws && terraform destroy"
check 2 "kubectl delete pod web-1 -n demo"
check 2 "kubectl apply -f platform/app.yaml"
check 2 "kubectl rollout restart deploy/web"
check 2 "helm upgrade --install demo ./chart"
check 2 "git push --force origin main"
check 2 "git push origin main -f"
check 2 "git reset --hard HEAD~1"
check 2 "rm -rf ~"
check 2 "aws ec2 terminate-instances --instance-ids i-0abc"
check 2 "aws s3 rb s3://lab-bucket --force"
check 2 "aws eks delete-cluster --name lab"
check 2 "az group delete -n rg-sre-lab --yes"

# Flags between the tool and its verb do not hide the verb
check 2 "terraform -chdir=infra/azure/lab apply -auto-approve"
check 2 "terraform -chdir=infra/azure/lab destroy"
check 2 "tools/tf.sh lab apply"
check 2 "tools/tf.sh lab destroy -auto-approve"
check 2 "./tools/tf.sh permanent apply"
check 2 "terraform state rm azurerm_resource_group.lab"
check 2 "terraform -chdir=infra/azure/lab import azurerm_resource_group.lab /subscriptions/x"
check 2 "kubectl -n demo delete pod web-1"
check 2 "kubectl --context lab -n demo scale deploy/web --replicas=0"
check 2 "kubectl -n demo set image deploy/web web=nginx"
check 2 "helm -n demo upgrade demo ./chart"
check 2 "helm --kube-context lab uninstall demo"
check 2 "/usr/local/bin/terraform apply"
check 2 "env TF_LOG=debug terraform apply"
check 2 "bash -c 'kubectl delete ns demo'"
check 2 "echo ok && tools/tf.sh lab apply"

# A dry run counts only on the command that carries the flag
check 2 "kubectl delete ns demo; echo --dry-run"
check 2 "kubectl delete pod x # --dry-run"
check 2 "kubectl delete pod x && kubectl get pods --dry-run=client"
check 2 "kubectl apply -f platform/app.yaml --dry-run=none"
check 0 "kubectl -n demo apply --dry-run=server -f platform/app.yaml"
check 0 "helm -n demo upgrade demo ./chart --dry-run"

# Pushes: forced, to main, and merges belong to the human
check 2 "git push origin +main"
check 2 "git push origin +feature/x:feature/x"
check 2 "git push --force-with-lease=main origin feature/x"
check 2 "git -C build/wt push origin main"
check 2 "git push origin HEAD:main"
check 2 "gh pr merge 12 --squash"
check 2 "gh api -X DELETE repos/o/r/git/refs/heads/x"
check 2 "gh api --method PUT repos/o/r/private-vulnerability-reporting"
check 0 "git push -u origin fix/guard-hook-command-forms"
check 0 "git push -q -u origin chore/maintain-docs"
check 0 "git reset -q origin/main"
check 0 "gh pr create --base main --head fix/x --title t --body-file b.md"
check 0 "gh pr checks 12"
check 0 "gh api repos/o/r/environments/terraform-plan --jq .id"

# Cloud writes, not only deletes
check 2 "az keyvault purge --name kv-x"
check 2 "az vm run-command invoke -g rg -n vm --command-id RunShellScript"
check 2 "az role assignment create --assignee x --role Owner --scope /subscriptions/x"
check 2 "az ad sp create-for-rbac --name x"
check 2 "az keyvault secret set --vault-name kv --name n --value v"
check 2 "az aks get-credentials -g rg -n aks"
check 2 "az provider register --namespace Microsoft.AlertsManagement"
check 2 "az rest --method put --url https://management.azure.com/x"
check 2 "az rest -m DELETE --url https://management.azure.com/x"
check 2 "aws s3 rm s3://lab-bucket/key"
check 2 "aws --profile lab ec2 terminate-instances --instance-ids i-0abc"
check 0 "az provider show --namespace Microsoft.AlertsManagement --query registrationState -o tsv"
check 0 "az resource list -g rg-sre-lab --query [].name -o tsv"
check 0 "az rest --method get --url https://management.azure.com/x"
check 0 "az monitor activity-log list -g rg --offset 40m"
check 0 "az grafana data-source list -n amg -g rg"
check 0 "aws --profile lab s3 ls"

# Ordinary work stays allowed
check 0 "terraform -chdir=infra/azure/lab validate -no-color"
check 0 "terraform -chdir=infra/azure/lab init -backend=false -lockfile=readonly"
check 0 "terraform fmt -check -recursive infra"
check 0 "terraform -chdir=infra/azure/lab plan -destroy"
check 0 "tools/tf.sh permanent output -json rancher_configuration"
check 0 "tools/tf.sh lab plan"
check 0 "kubectl kustomize platform/overlays/azure"
check 0 "kubectl -n demo get pods -o wide"
check 0 "helm template demo ./chart -f values.yaml"
check 0 "gh run list --workflow terraform.yml --limit 4"
check 0 "ls infra/aws infra/azure"

# A line break separates commands like a semicolon does; a backslash joins lines
check 2 $'echo one\nterraform -chdir=x apply'
check 0 $'kubectl get pods\necho delete'
check 2 $'terraform \\\n  -chdir=infra/azure/lab \\\n  apply -auto-approve'
check 2 $'kubectl -n demo \\\n  delete pod web-1'
check 2 $'tools/tf.sh lab \\\n  apply'
check 2 $'git push \\\n  --force origin fix/x'

# Quotes, case, tabs and wrappers do not hide a command
check 2 '"kubectl" delete ns demo'
check 2 "'terraform' apply"
check 2 '\terraform apply'
check 2 'bash -c "kubectl delete ns demo"'
check 2 'echo $(terraform apply)'
check 2 'echo `helm uninstall demo`'
check 2 'echo ns | xargs kubectl delete ns'
check 2 "(cd infra/azure/lab && terraform apply)"
check 2 "kubectl	delete	pod	x"
check 2 "tofu -chdir=infra/azure/lab apply"
check 2 "Terraform Apply"
check 2 "kubectl run debug --image=busybox"
check 2 "terraform -chdir=infra/azure/lab force-unlock 123"

# A separator inside a URL or a selector does not hide the verb or the method
check 2 'gh api "repos/o/r/pulls?state=open&per_page=5" -X DELETE'
check 2 'az rest --url "https://management.azure.com/x?api-version=1&$expand=y" --method put'
check 2 "kubectl -l 'app in (a,b)' delete pods"
check 2 "az rest --method Put --url https://management.azure.com/x"
check 2 "gh api --method Delete repos/o/r/git/refs/heads/x"
check 2 "gh api -X PATCH repos/o/r"

# More pushes and GitHub writes that are the human's
check 2 "git push -uf origin fix/x"
check 2 "git push -fu origin fix/x"
check 2 "git push --force-if-includes origin fix/x"
check 2 "git push --mirror origin"
check 2 "git push origin --delete fix/x"
check 2 "git push origin :fix/x"
check 2 "git push origin HEAD:refs/heads/main"
check 2 'git push origin "main"'
check 2 "gh repo delete o/r --yes"
check 2 "gh secret set NAME --body x"
check 2 "gh pr close 12 --delete-branch"
check 2 "gh workflow run terraform.yml"
check 0 "gh pr close 47 --comment replaced"
check 0 "gh run rerun 123 --failed"
check 0 "git push --dry-run origin fix/x"

# More cloud writes and deletes
check 2 "az storage blob upload --account-name a --container-name c --file f"
check 2 "az resource move --destination-group rg --ids x"
check 2 "az vm resize -g rg -n vm --size Standard_D2s_v4"
check 2 "az aks enable-addons -g rg -n aks --addons monitoring"
check 2 "az keyvault recover --name kv"
check 2 "az account set --subscription lab"
check 2 "aws s3 mv s3://a/k s3://b/k"
check 2 "rm -r -f /"
check 2 "rm -rf ~/"
check 2 'rm -rf "/"'
check 2 'rm -rf /*'
check 2 'rm -rf $HOME'

# Writes that reach a cluster or an account by a side door
check 2 "kubectl exec web-1 -- rm -rf /data"
check 2 "kubectl debug node/x -it --image=busybox"
check 2 "kubectl certificate approve csr-1"
check 2 "helm push chart.tgz oci://x"
check 2 "terraform workspace new x"
check 2 "gh pr review 5 --approve"
check 2 "gh ruleset delete 1"
check 2 "gh repo edit --visibility private"
check 2 "az resource invoke-action --action restart --ids x"
check 2 "az logout"
check 2 "aws ec2 stop-instances --instance-ids i-0"
check 2 "aws lambda update-function-code --function-name f --zip-file fileb://a.zip"
check 0 "aws sts get-caller-identity --profile lab"
check 0 "aws ec2 describe-instances"
check 0 "gh pr review 5 --comment --body-file b.md"
check 0 "terraform workspace show"
check 0 "kubectl logs deploy/web -n demo"

# A verb is a whole word, and a flag's value is not a verb
check 0 "terraform -chdir=infra/azure/lab plan -out apply.tfplan"
check 0 "terraform -chdir=infra/azure/lab show -json destroy.tfplan"
check 0 "terraform fmt -check import.tf"
check 0 "kubectl diff -f patch.yaml"
check 0 "kubectl auth can-i delete pods"
check 0 "grep -rn foo infra/aws rm.txt"
check 0 "az deployment group show -g rg -n create-lab"
check 0 "az keyvault secret list --vault-name kv --query reset-x"
check 0 'az aks show -g rg -n aks --query "agentPoolProfiles[].{n:name, scale:count}"'
check 0 "az rest --method post --url https://api.loganalytics.io/v1/workspaces/x/query --body q"
check 0 "rm -rf build/tmp"
check 0 "rm -f /private/tmp/x.log"

# It fails closed on text that only mentions a forbidden command
check 2 "git commit -m 'docs: explain kubectl apply'"

# It fails closed when it cannot read the command as text
printf '{"tool_input":{"command":"echo \377\376 ; terraform apply"}}' |
  CLAUDE_PROJECT_DIR="$tmp" LC_ALL=en_US.UTF-8 bash "$here/guard-bash.sh" >/dev/null 2>&1
got=$?
if [ "$got" -eq 2 ]; then
  pass=$((pass + 1))
else
  fail=$((fail + 1))
  echo "FAIL: an invalid byte before a forbidden command was not blocked"
fi

# Empty input and input with no command are allowed, with exit 0
for odd in '' '{}' 'not json'; do
  printf '%s' "$odd" | CLAUDE_PROJECT_DIR="$tmp" bash "$here/guard-bash.sh" >/dev/null 2>&1
  got=$?
  if [ "$got" -eq 0 ]; then
    pass=$((pass + 1))
  else
    fail=$((fail + 1))
    echo "FAIL: odd input was not allowed: $odd"
  fi
done

# A block must leave an audit line with the rule only
if grep -q '"rule":"terraform apply"' "$tmp/docs/evidence/hook-audit.jsonl" 2>/dev/null &&
   ! grep -q 'auto-approve' "$tmp/docs/evidence/hook-audit.jsonl"; then
  pass=$((pass + 1))
else
  fail=$((fail + 1))
  echo "FAIL: audit log missing or contains command arguments"
fi

# The audit line names the tool and its verb for the new forms too
if grep -q '"rule":"tf.sh apply"' "$tmp/docs/evidence/hook-audit.jsonl" 2>/dev/null &&
   grep -q '"rule":"gh pr merge"' "$tmp/docs/evidence/hook-audit.jsonl" 2>/dev/null &&
   ! grep -Eq 'web-1|kv-x|lab-bucket|squash' "$tmp/docs/evidence/hook-audit.jsonl"; then
  pass=$((pass + 1))
else
  fail=$((fail + 1))
  echo "FAIL: audit log lacks the new rule names or contains command arguments"
fi

# An argument that looks like a verb never reaches the audit log
check 2 "az keyvault delete-S3cretValue9 --name kv"
check 2 "aws secretsmanager delete-me-P4ssw0rd --secret-id x"
check 2 "az group reset-Hunter2x"
names='terraform|tofu|tf\.sh|kubectl|helm|git push --force|git push --delete|git push main|git reset --hard|rm|aws|az|az rest|gh pr merge|gh|gh api|guard error'
if ! grep -Eiq 's3cret|p4ssw0rd|hunter2' "$tmp/docs/evidence/hook-audit.jsonl" &&
   ! grep -Ev "^\{\"ts\":\"[0-9TZ:-]+\",\"event\":\"blocked\",\"rule\":\"($names)( [a-z-]+)?\"\}$" "$tmp/docs/evidence/hook-audit.jsonl" | grep -q .; then
  pass=$((pass + 1))
else
  fail=$((fail + 1))
  echo "FAIL: an audit line holds something other than a fixed rule name"
fi

echo "guard-bash tests: $pass passed, $fail failed"
[ "$fail" -eq 0 ]
