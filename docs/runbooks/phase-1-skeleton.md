# Phase 1 runbook: the walking skeleton

> **This runbook is for the AWS build and can no longer be run.** AWS declined model access on 2026-11-21 and the system moved to Azure ([ADR-0013](../adr/0013-move-to-azure-with-claude-on-foundry.md)). It is kept as the record of how the AWS lab was built and verified, and as the model for the Azure runbook, [azure-lab.md](azure-lab.md). The Terraform roots and the Rancher script it names (`infra/aws/bootstrap`, `permanent`, `lab`, `dashboards` and `tools/lab/configure_rancher.py`) were removed from the tree ([ADR-0019](../adr/0019-remove-the-aws-infrastructure-now-and-the-aws-agents-as-they-are-ported.md)); the commit `ecb06d2` is the last one that holds them, so the links to them below no longer resolve.

This runbook covers unit u1 of Phase 1: the lab on AWS, a hardened Rancher, the alert path and the agent's first read. It covers all four feature PRs: `feat/REQ-020-lab-vpc-eks-rancher` (the lab and Rancher), `feat/REQ-023-demo-telemetry-alerts` (the demo, its telemetry and its alert rule, in "PR 2" below), `feat/REQ-030-intake-ledger` (the alert intake, the incident ledger and the dead-letter notice, in "PR 3" below) and `feat/REQ-034-session-rancher-read` (the agent session and its read through Rancher, with the skeleton demo, its verification and the burst test, in "PR 4" below).

Every step marked **(you)** creates, changes or deletes something. Run it yourself, in your admin terminal with the admin profile (`AWS_PROFILE=sre-lab`), on an up-to-date `main`. Never start Claude Code in that terminal (REQ-014). Claude and CI use read-only roles and apply nothing.

Paste each command block on its own, and check its result before the next. A shell keeps running the lines after one that fails, and a command that asks you to type `yes` reads the next pasted line as your answer, so every block ends where you check a result or answer a question. Blocks hold no `#` comments, because zsh passes a comment's words to the command as arguments unless `setopt interactive_comments` is on.

## Before you start

You need these once.

| What | How | Why |
|---|---|---|
| Your domain, registered in Route 53 | Route 53 console, Registered domains | Its public hosted zone holds `rancher.<your domain>` and the certificate's validation record |
| Four plain String SSM parameters in `us-east-1` | See below | Your personal values reach Terraform from the account, never from Git |
| Terraform 1.17.x, the AWS CLI, the Session Manager plugin, kubectl, uv, the GitHub CLI | `brew install hashicorp/tap/terraform awscli kubectl uv gh`, then `brew install --cask session-manager-plugin` | Each root requires Terraform `~> 1.17.1`, as CI uses 1.17.1. Step 4 opens a shell on the Rancher host through Session Manager. Step 2 stores CI's role with `gh`, signed in with `gh auth login` |
| The coding agent refused the Cognito client secret, before you apply `permanent` | IAM Identity Center, Permission sets, `SreLabReadOnly`, inline policy: add `cognito-idp:DescribeUserPoolClient` to its deny statement, then update the provisioned account | `ReadOnlyAccess` allows `cognito-idp:Describe*`, and `DescribeUserPoolClient` returns the Rancher app client's secret (REQ-013.1) |
| Docker Desktop, with buildx, from PR 4 | Installed for Phase 0 (`brew install --cask docker-desktop`) | Step 15 builds the read server's image, which SUSE publishes to no public registry |

The four parameters **(you)**. Keep the values in your shell only; do not save them in a file.

1. Your domain. Paste this line on its own, press Enter, then type the domain and press Enter:

   ```bash
   read -r DOMAIN
   ```

2. The email address for your Rancher sign-in, the same way:

   ```bash
   read -r EMAIL
   ```

3. Look up your public address and your IAM Identity Center user ID, so neither is copied by hand. The ID comes from the name you signed in with. The last line must print `36`:

   ```bash
   MY_IP=$(curl -s https://checkip.amazonaws.com)
   STORE=$(aws sso-admin list-instances --query 'Instances[0].IdentityStoreId' --output text)
   ME=$(aws sts get-caller-identity --query Arn --output text | awk -F/ '{print $NF}')
   IDC_USER_ID=$(aws identitystore get-user-id --identity-store-id "$STORE" --alternate-identifier "{\"UniqueAttribute\":{\"AttributePath\":\"userName\",\"AttributeValue\":\"$ME\"}}" --query UserId --output text)
   echo "${#IDC_USER_ID}"
   ```

4. Store the four values:

   ```bash
   aws ssm put-parameter --type String --name /sre-lab/domain-name --value "$DOMAIN"
   aws ssm put-parameter --type String --name /sre-lab/allowlist-cidrs --value "$MY_IP/32"
   aws ssm put-parameter --type String --name /sre-lab/cognito-user-email --value "$EMAIL"
   aws ssm put-parameter --type String --name /sre-lab/idc-user-id --value "$IDC_USER_ID"
   ```

To change a value later, for example when your public address changes, run its command again with `--overwrite`.

- `allowlist-cidrs` takes one or more IPv4 CIDRs, comma-separated, each `/16` or narrower. A plan stops on anything else, including `0.0.0.0/0`.
- `idc-user-id` makes you the Grafana admin. With a wrong ID, applying `permanent` stops at `aws_grafana_role_association.admin` with `404: Failed to associate identity`. Set it again with step 3 and `--overwrite`, then plan and apply again.
- All four stay sensitive in every plan, including the plan CI posts on the public pull request.

Fleet reads `platform/` from the public repository over HTTPS, so no deploy key is needed (ADR-0005).

## Before any init: the state bucket is yours

The state bucket's name, `multi-cloud-agentic-sre-tfstate`, is public, so someone could create it first. Before the first `terraform init` on a machine, follow "Before any init" in [infra/aws/bootstrap/README.md](../../infra/aws/bootstrap/README.md): `aws s3api head-bucket --bucket multi-cloud-agentic-sre-tfstate --expected-bucket-owner "$ACCOUNT_ID"`. Never run `init` while that check fails with `403`.

## Apply order

### 1. bootstrap, once (you)

Follow [infra/aws/bootstrap/README.md](../../infra/aws/bootstrap/README.md): apply with local state, then move the state into the bucket with `terraform init -migrate-state`.

### 2. permanent (you)

The certificate for `rancher.<your domain>`, the Cognito user pool and your user, Managed Grafana, the CI plan role, and Transaction Search.

1. Initialize and plan:

   ```bash
   terraform -chdir=infra/aws/permanent init
   terraform -chdir=infra/aws/permanent plan -out=permanent.tfplan
   ```

   Read the plan before you apply it. The first time, it only adds (`0 to change, 0 to destroy`), and your domain, email and Identity Center user ID appear only as `(sensitive value)`.
2. Apply it, and wait for `Apply complete!`. The certificate's DNS validation and Grafana take about 10 minutes:

   ```bash
   terraform -chdir=infra/aws/permanent apply permanent.tfplan
   ```

3. Only after `Apply complete!`, give CI its plan role, and delete the plan file, which holds your personal values in readable form. The ARN carries your account ID, so it goes straight into the repository secret, never onto the screen or into Git:

   ```bash
   terraform -chdir=infra/aws/permanent output -raw ci_plan_role_arn | gh secret set AWS_PLAN_ROLE_ARN
   gh secret list
   rm infra/aws/permanent/permanent.tfplan
   ```

   `gh secret list` shows `AWS_PLAN_ROLE_ARN`, updated today. From the next pull request on, the `terraform` workflow plans `permanent` and `lab` and posts the plans.
4. Cognito emails your user a temporary password from no-reply@verificationemail.com. It is valid for 3 days; keep it for your first sign-in to Rancher (step 6). If it expires, have Cognito send a new one. This prints `FORCE_CHANGE_PASSWORD`:

   ```bash
   aws cognito-idp admin-create-user --user-pool-id "$(terraform -chdir=infra/aws/permanent output -raw cognito_user_pool_id)" --username operator --message-action RESEND --query User.UserStatus --output text
   ```

### 3. lab (you)

The VPC, EKS, the Rancher host, both load balancers and the DNS records.

1. Initialize and plan:

   ```bash
   terraform -chdir=infra/aws/lab init
   terraform -chdir=infra/aws/lab plan -out=lab.tfplan
   ```

   The plan stops if the pinned Kubernetes version has left EKS standard support (`infra/aws/lab/variables.tf`, `kubernetes_version`).
2. Read the plan before you apply it:

   - no `aws_nat_gateway` anywhere (REQ-020, AC2.1.1);
   - `aws_eks_cluster.lab` on version `1.36`, with `upgrade_policy` `STANDARD`;
   - no `*` resource on any write action in a policy (REQ-102.1, until u2 checks this in CI), with one accepted exception: the Collector's `xray:PutTraceSegments`. X-Ray grants that action on `*` only, so the policy limits it to `us-east-1` with `aws:RequestedRegion` instead.
3. Apply it, and wait for `Apply complete!`. EKS takes about 15 minutes:

   ```bash
   terraform -chdir=infra/aws/lab apply lab.tfplan
   ```

   Then delete the plan file, which holds your personal values in readable form: `rm infra/aws/lab/lab.tfplan`.

### 4. Wait for the Rancher host

The host installs K3s and Rancher at first boot, in about ten minutes, and then writes Rancher's generated admin password to the secret `sre-lab/rancher-admin-password`. To follow it **(you)**, open a shell on the host through Session Manager:

```bash
aws ssm start-session --target "$(terraform -chdir=infra/aws/lab output -raw rancher_instance_id)"
```

Then, in that session:

```bash
sudo journalctl -t rancher-bootstrap -f
```

Press Ctrl-C to stop following the log, and type `exit` to close the session. The boot stops, and says why, if a download's SHA-256 does not match its pin.

### 5. Configure Rancher (you)

```bash
uv sync --locked
uv run python tools/lab/configure_rancher.py
```

The script is safe to run again. It waits up to 30 minutes for Rancher, then turns on Cognito sign-in for your user only, creates the `agent-readonly` role and the `sre-agent` user, and registers the EKS cluster. It also gives `sre-agent` the global role `agent-cluster-lookup`: `get` on two cluster records, `local` and the lab cluster, which the read server looks up before every read (ADR-0008). It then prints two commands, and waits. Copy both from its output, and run them in a second admin terminal (`export AWS_PROFILE=sre-lab AWS_REGION=us-east-1` first). They look like this:

```text
aws eks update-kubeconfig --region us-east-1 --name sre-lab-eks
kubectl apply -f https://rancher.<your domain>/v3/import/<token>.yaml
```

The second command carries the cluster's registration token. Treat it like a password: run it, and never paste it into a chat, an issue or a pull request.

The script waits until Rancher reports the cluster Ready. Then it points Fleet at `platform/` on `main`, writes the agent's 30-day token to `sre-lab/rancher-agent-token`, and checks that the stored token signs in. Apart from that registration command, it never prints a password or a token. If you ever need the registration command again, Rancher shows it on the cluster's Registration tab in Cluster Management.

### 6. Sign in to Rancher

Open the address from `terraform -chdir=infra/aws/lab output -raw rancher_url` and choose Amazon Cognito. The first time, Cognito asks for the temporary password from its email, a new password, and to set up an authenticator app. Your Cognito identity is a Rancher admin.

The local `admin` account is for break-glass use only (REQ-021.1). Its password is in Secrets Manager, readable with your admin profile.

## Checks at the end of PR 1

| Check | How | Passes when |
|---|---|---|
| AC2.1.1 | Your `lab` plan in step 3. CI cannot plan PR 1 itself, since the bucket and the plan role do not exist yet; from the next pull request that changes `infra/aws`, the `terraform` workflow's plan comment shows the same | zero NAT gateways; EKS `1.36` |
| AC2.1.2 | `aws eks describe-cluster --name sre-lab-eks --query cluster.status` | `"ACTIVE"`, after your own apply |
| AC2.2.1, address | From a network outside your allow-list (a phone hotspot): `curl -sS --max-time 10 https://rancher.<your domain>/ping` | the connection times out; from inside the allow-list it prints `pong` |
| AC2.2.1, MFA | `aws cognito-idp get-user-pool-mfa-config --user-pool-id "$(terraform -chdir=infra/aws/permanent output -raw cognito_user_pool_id)"`, then a sign-in in a private window where you enter a wrong authenticator code | `"MfaConfiguration": "ON"`; the wrong code is refused and there is no way past the code prompt |
| REQ-013.1 | With the coding agent's read-only profile: `AWS_PROFILE=sre-lab-ro aws secretsmanager get-secret-value --secret-id sre-lab/rancher-agent-token` | `AccessDeniedException` |
| REQ-050.1 | In Rancher, Users & Authentication, Roles, Cluster, `agent-readonly` | get, list and watch only; no Secrets |

AC2.2.2, Fleet reporting a bundle `Ready` at a `main` commit, is checked at the end of PR 2, when `platform/` holds its first bundles.

## PR 2: the demo, its telemetry and the alert rule

`feat/REQ-023-demo-telemetry-alerts` adds:

- **Three Fleet bundles under `platform/`**, deployed to clusters labelled `cloud=aws`:
  - `sre-lab-demo-flags`: the demo's base feature flags, the ConfigMap `flagd-base-flags` in `otel-demo`, built from `platform/base/flags/demo.flagd.json` through the overlay `platform/overlays/aws`;
  - `sre-lab-otel-demo`: the OpenTelemetry Demo, every image by digest, with the load generator at one user and no browser traffic. flagd reads the base flags straight from that ConfigMap, so a flag merged to `main` reaches the running demo within about a minute;
  - `sre-lab-otel-collector`: the platform Collector in `observability`. It sends request, error and duration metrics per service to Managed Prometheus, 10% of traces to CloudWatch, and logs at warning level and above to the log group `/sre-lab/otel-demo`, all labelled `cluster=sre-lab-eks` and `cloud=aws`.
- **In `permanent`**: the Managed Prometheus workspace and its own log group, the alert rule for the demo's fault (`platform/alerts/demo-fault.yaml`: payment charges failing), the alert manager, the lab topic `sre-lab-alerts` that only the alert manager may publish to, the demo's log group, and a Grafana service account for the dashboards root.
- **In `lab`**: the Collector's IAM role, given to `observability/otel-collector` through EKS Pod Identity.
- **A new root, `infra/aws/dashboards`**: the dashboard from `platform/dashboards/skeleton.json`, and its two data sources. CI only formats and validates it; you apply it with a token that lives 30 minutes.

The demo's flag UI is not deployed: flags live in Git (ADR-0006). To set a flag out of band, for a check or for a demo, you edit the ConfigMap in the cluster, and Fleet shows that bundle as `Modified` until you put the Git value back ("Setting a demo flag out of band", below).

### 7. permanent, with PR 2 (you)

1. Plan:

   ```bash
   terraform -chdir=infra/aws/permanent plan -out=permanent.tfplan
   ```

   The plan adds 9 resources and changes or destroys none: two log groups and a log stream, the workspace, the rule group namespace, the alert manager definition, the topic and its policy, and the Grafana service account.
2. Apply it, and wait for `Apply complete!`:

   ```bash
   terraform -chdir=infra/aws/permanent apply permanent.tfplan
   ```

3. Only after `Apply complete!`, delete the plan file:

   ```bash
   rm infra/aws/permanent/permanent.tfplan
   ```

### 8. Point the Collector at the workspace, once

The Collector's remote-write address carries the workspace ID, which exists only now. Print it; it is an identifier, not a secret:

```bash
terraform -chdir=infra/aws/permanent output -raw prometheus_workspace_id
```

In `platform/otel-collector/values-aws.yaml`, replace `SET-ME` with that ID (`ws-` and 36 more characters), in a pull request of its own, for example `chore/collector-prometheus-workspace` with `Requirements: REQ-024`. Claude can open it for you. Merge it before you rebuild the lab. The workspace is permanent, so this is needed only once.

### 9. Rebuild the lab (you)

Follow steps 3 to 6 above. In step 3, read the plan for two more things:

- `aws_iam_role.collector` and `aws_eks_pod_identity_association.collector` for `observability/otel-collector`;
- no warning `permanent_layer_has_the_collector_destinations`. That warning means `permanent` was not applied with PR 2, and the Collector's role would get no metrics or logs permission: stop, and do step 7 first.

When the configuration script in step 5 has finished, Fleet deploys the three bundles from `main`. `sre-lab-otel-demo` starts after `sre-lab-demo-flags` is Ready, and is ready itself about five minutes later.

### 10. The dashboard (you)

1. Create a Grafana token that lives 30 minutes, kept only in this shell. The last line prints the token's length, never the token:

   ```bash
   WS_ID=$(terraform -chdir=infra/aws/permanent output -raw grafana_workspace_id)
   SA_ID=$(terraform -chdir=infra/aws/permanent output -raw grafana_dashboards_service_account_id)
   export GRAFANA_AUTH=$(aws grafana create-workspace-service-account-token --workspace-id "$WS_ID" --service-account-id "$SA_ID" --name "dashboards-$(date -u +%Y%m%d%H%M%S)" --seconds-to-live 1800 --query serviceAccountToken.key --output text)
   echo "${#GRAFANA_AUTH}"
   ```

   A number above 0 means the token is set.
2. Initialize and plan. The first plan adds 4 resources: the two data sources, the folder and the dashboard:

   ```bash
   terraform -chdir=infra/aws/dashboards init
   terraform -chdir=infra/aws/dashboards plan -out=dashboards.tfplan
   ```

3. Apply it, and wait for `Apply complete!`:

   ```bash
   terraform -chdir=infra/aws/dashboards apply dashboards.tfplan
   ```

4. Only after `Apply complete!`, drop the token and the plan file:

   ```bash
   unset GRAFANA_AUTH
   rm infra/aws/dashboards/dashboards.tfplan
   ```

5. Print the dashboard's address, and open it; you sign in through IAM Identity Center:

   ```bash
   terraform -chdir=infra/aws/dashboards output -raw dashboard_url
   ```

To change the dashboard later, change `platform/dashboards/skeleton.json` through a pull request, then repeat this step. Grafana does not let you edit it in place.

### Setting a demo flag out of band (you)

flagd reads `flagd-base-flags` in `otel-demo`. These commands use your EKS context from step 5.

1. Turn on a fault, here `paymentFailure` at `100%`:

   ```bash
   kubectl -n otel-demo get configmap flagd-base-flags -o json | jq '.data["demo.flagd.json"] |= (fromjson | .flags.paymentFailure.defaultVariant = "100%" | tojson)' | kubectl replace -f -
   ```

   It prints `configmap/flagd-base-flags replaced`. flagd picks it up within about a minute, and Fleet shows `sre-lab-demo-flags` as `Modified`.
2. Put the value from Git back, and check it with the first command of AC2.3.1 below:

   ```bash
   kubectl -n otel-demo get configmap flagd-base-flags -o json | jq --rawfile flags platform/base/flags/demo.flagd.json '.data["demo.flagd.json"] = $flags' | kubectl replace -f -
   ```

### Checks at the end of PR 2

**AC2.2.2: each bundle is Ready at the `main` commit.** In Rancher, Continuous Delivery:

- Git Repos: `sre-lab-platform` shows `1/1` under Clusters Ready, and its commit.
- Bundles: the three `sre-lab-*` bundles show Ready. A fourth bundle, `fleet-agent-…`, is Fleet's own agent and not part of this check.

Or, in a Session Manager shell on the Rancher host (step 4):

```bash
sudo k3s kubectl -n fleet-default get gitrepo sre-lab-platform -o jsonpath='{.status.commit}{" "}{.status.display.readyBundleDeployments}{"\n"}'
sudo k3s kubectl -n fleet-default get bundles -l fleet.cattle.io/repo-name=sre-lab-platform -o custom-columns='BUNDLE:.metadata.name,COMMIT:.metadata.labels.fleet\.cattle\.io/commit,READY:.status.display.readyClusters'
```

Type `exit` to close the session. Then, in your terminal:

```bash
git fetch origin
git rev-parse origin/main
```

Passes when every commit shown equals `origin/main` and the three `sre-lab-*` bundles are ready: in Rancher, as above; in the shell, the GitRepo shows `3/3` and each of the three bundles shows `1/1`.

**AC2.3.1: the running flags match Git.**

1. The ConfigMap holds the file from Git. This prints `ConfigMap matches Git`:

   ```bash
   diff <(kubectl -n otel-demo get configmap flagd-base-flags -o jsonpath='{.data.demo\.flagd\.json}' | jq -S .) <(jq -S . platform/base/flags/demo.flagd.json) && echo "ConfigMap matches Git"
   ```

2. flagd serves those values. In a second terminal, forward flagd's evaluation port; it runs until you press Ctrl-C:

   ```bash
   kubectl -n otel-demo port-forward svc/flagd 8016:8016
   ```

3. Back in the first terminal, compare every flag's served variant with its default in Git. This prints `running flags match Git`:

   ```bash
   diff <(curl -s -X POST http://localhost:8016/ofrep/v1/evaluate/flags -H 'Content-Type: application/json' -d '{"context":{"targetingKey":"ac-2-3-1"}}' | jq -S '[.flags[] | {key, variant}] | sort_by(.key)') <(jq -S '[.flags | to_entries[] | {key, variant: .value.defaultVariant}] | sort_by(.key)' platform/base/flags/demo.flagd.json) && echo "running flags match Git"
   ```

   Then stop the port forward with Ctrl-C.

**AC2.3.2: labelled series, logs and traces.**

1. Series in Managed Prometheus carry `cluster` and `cloud=aws`. This signs the query with your admin credentials. They are exported only inside the parentheses, so they don't stay in your shell, where they would outlive your next `aws sso login` and fail later commands:

   ```bash
   WS=$(terraform -chdir=infra/aws/permanent output -raw prometheus_workspace_id)
   (eval "$(aws configure export-credentials --format env)" && curl -s --aws-sigv4 "aws:amz:us-east-1:aps" --user "$AWS_ACCESS_KEY_ID:$AWS_SECRET_ACCESS_KEY" -H "x-amz-security-token: $AWS_SESSION_TOKEN" --data-urlencode 'query=count by (cluster, cloud) (traces_span_metrics_calls_total)' "https://aps-workspaces.us-east-1.amazonaws.com/workspaces/$WS/api/v1/query") | jq -c '.data.result[] | {cluster: .metric.cluster, cloud: .metric.cloud, series: .value[1]}'
   ```

   Passes with one line, `"cluster":"sre-lab-eks","cloud":"aws"`, and a series count above 0. The same query with `count({__name__=~".+"})` gives all active series, which must stay under 2,000 (REQ-130.2).
2. The Collector reports no export error. This prints `0`; for any other count, read those lines with the same command without `-c` ("When something fails", below):

   ```bash
   kubectl -n observability logs deploy/otel-collector --since=15m | grep -c -i -E 'error|denied|forbidden'
   ```

3. Traces reach CloudWatch. This prints the number of spans from the cluster in the last 15 minutes, which must be above 0:

   ```bash
   aws logs filter-log-events --log-group-name aws/spans --start-time "$(( ($(date +%s) - 900) * 1000 ))" --filter-pattern '"sre-lab-eks"' --max-items 20 --query 'length(events)'
   ```

4. Logs reach CloudWatch. Only warnings and errors are kept, and a healthy demo may log none for a while, so set `paymentFailure` to `100%` first ("Setting a demo flag out of band"), wait five minutes, then count the last 15 minutes' events, which must be above 0:

   ```bash
   aws logs filter-log-events --log-group-name /sre-lab/otel-demo --start-time "$(( ($(date +%s) - 900) * 1000 ))" --max-items 20 --query 'length(events)'
   ```

5. While the fault is on, the alert path works up to the lab topic. `PaymentErrorRatioHigh` fires within about five minutes, and the alert manager publishes it. The first command prints the number of messages published in the last 30 minutes, which must be 1 or more; the second prints `0`, the number of errors the workspace logged:

   ```bash
   aws cloudwatch get-metric-statistics --namespace AWS/SNS --metric-name NumberOfMessagesPublished --dimensions Name=TopicName,Value=sre-lab-alerts --start-time "$(date -u -v-30M +%Y-%m-%dT%H:%M:%SZ)" --end-time "$(date -u +%Y-%m-%dT%H:%M:%SZ)" --period 1800 --statistics Sum --query 'sum(Datapoints[].Sum)'
   aws logs filter-log-events --log-group-name /aws/vendedlogs/prometheus/sre-lab --start-time "$(( ($(date +%s) - 1800) * 1000 ))" --query 'length(events)'
   ```

   Nothing subscribes to the topic until PR 3, so the messages go no further. Put the flag back from Git, and check AC2.3.1 again.
6. The dashboard (step 10) shows the demo's request rate, error rate and duration per service, with Cluster `sre-lab-eks` and Cloud `aws`. The pipeline panels stay empty until PR 3.

## PR 3: the alert intake, the incident ledger and the dead-letter notice

`feat/REQ-030-intake-ledger` adds, all in `permanent`, so a lab teardown keeps them:

- **The incident table** `sre-lab-incidents`, with deletion protection and 35 days of point-in-time recovery.
- **Two queues**: `sre-lab-session-starts`, where the intake hands over session starts, and the dead-letter queue `sre-lab-dead-letters`, which keeps for 14 days whatever the intake could not finish.
- **The intake function** `sre-lab-intake`, subscribed to the lab topic: each alert opens, or joins, the incident of its service.
- **The notifier** `sre-lab-notifier`, run by the new operations alarm topic `sre-lab-ops-alarms`. When the dead-letter queue goes from empty to holding items, it posts one fixed notice to Slack, reading the webhook URL from `sre-lab/slack-webhook-url` at that moment.
- **Alarms in CloudWatch**: dead letters waiting, which is the only one that notifies; intake errors; ledger write failures; notice failures; slow record; and throttling of either function.

Nothing reads the session-start queue until the last u1 PR adds the session starter, so no session starts yet: requests wait there for a day, then expire.

### 11. Build the functions' package (you)

Both functions run from one package that you build on your machine. Its name carries the hash of the code it is built from, and `terraform apply` stops when the package of the commit you apply is not there.

```bash
uv sync --locked
make package
```

It prints every file's SHA-256, then three lines. The last one, `package: functions manifest sha256 ...`, must equal the same line in the `python-quality` run of the merged commit: on GitHub, Actions, python-quality, the run for that commit on `main`, step "Build the packages and print their hashes". From PR 4 it builds a second package, for the agent runtime (step 13).

### 12. permanent, with PR 3 (you)

1. Plan:

   ```bash
   terraform -chdir=infra/aws/permanent plan -out=permanent.tfplan
   ```

   Read the plan before you apply it. It adds 29 resources and changes or destroys none. Check that:
   - both `aws_lambda_function` resources have a `filename` ending in the package name from step 11;
   - the intake shows `reserved_concurrent_executions = 10` and the notifier `2`, their caps (SC-1). Reserving them needs the account's Lambda concurrency limit of 1,000 (raised from 10 on 2026-11-13); with a limit of 10 the apply fails;
   - no write action has a `*` resource (REQ-102.1). The notifier's `cloudwatch:GetMetricData` on `*` is a read, and CloudWatch grants it on `*` only.
2. Apply it, and wait for `Apply complete!`:

   ```bash
   terraform -chdir=infra/aws/permanent apply permanent.tfplan
   ```

   If it stops with `no such file or directory` for `build/lambda/functions-...zip`, the package of this commit is not built: do step 11, then plan again.
3. Only after `Apply complete!`, delete the plan file:

   ```bash
   rm infra/aws/permanent/permanent.tfplan
   ```

### Checks at the end of PR 3

The duplicate, attach, below-threshold and dead-letter cases (AC2.6.2 to AC2.6.5) are proven by the tests with recorded messages, in `tests/u1/intake/` and `tests/u1/notifier/` (scenarios S2 to S9). The live check is AC2.6.1, with the demo fault, on a running lab:

1. Set `paymentFailure` to `100%` ("Setting a demo flag out of band"). `PaymentErrorRatioHigh` fires within about ten minutes.
2. List the incidents. This prints one line per incident: service, status, severity, `alert_fired` and `record_created`:

   ```bash
   aws dynamodb scan --table-name sre-lab-incidents --filter-expression "item_type = :t" --expression-attribute-values '{":t":{"S":"incident"}}' --query 'Items[].[service.S, status.S, severity.S, timestamps.M.alert_fired.S, timestamps.M.record_created.S]' --output text
   ```

   Passes with a `payment` line, `open` and `critical`, whose `record_created` is 60 seconds or less after its `alert_fired` (AC2.6.1).
3. The dashboard's pipeline row shows the alert received, the incident created, and the alert-to-record time under its 60 s line.
4. Put the flag back from Git, then do the dead-letter check below. Both counts `0` also confirm that the alert manager's real message has the shape the intake reads (assumption A-01): a message it could not read would be there, with reason `invalid_payload`.

## PR 4: the agent session and its read through Rancher

`feat/REQ-034-session-rancher-read` adds:

- **In `permanent`**, so a lab teardown keeps them:
  - the session starter `sre-lab-session-starter`. It reads the session-start queue, 5 starts at a time, and starts one agent session per incident;
  - the agent runtime `sre_lab_session` on AgentCore Runtime, run as code from its own S3 bucket, with its role and its log group. Each session lists the pods of `otel-demo` once through the Gateway, records what it read on the incident, and escalates the incident;
  - the Gateway `sre-lab-tools`, with IAM sign-in, its role, and its call log kept 30 days;
  - the ECR repository `sre-lab/rancher-ai-mcp`, for the read server's image, and the certificate for `rancher-mcp.<your domain>`;
  - two alarms, start failures and slow session, and the starter's throttling alarm.
- **In `lab`** (ADR-0007): the read server, `rancher-ai-mcp`, in K3s on the Rancher host; its own internal load balancer; the Gateway's target `k8s-read` and the credential provider that reads the agent's token; and the SSM parameter `/sre-lab/rancher-cluster-id`.
- **`tools/lab/configure_rancher.py`** now writes the agent's token as `{"token": ...}`, the form the credential provider reads, and the cluster's Rancher ID to `/sre-lab/rancher-cluster-id`.
- **`tools/skeleton/verify.py`**: the skeleton's verification (step 17).

Until AWS Support lifts the account's Bedrock block ("Error 002"), every model call fails, so each session ends `session_error` at its first step, and steps 5 and 6 of the verification fail. Everything else can be checked meanwhile: the record, the session start, the access reviews and the Gateway's refusal.

### 13. Build both packages (you)

```bash
uv sync --locked
make package
```

It builds two packages from the same sources, each named after their hash: `functions-<hash>.zip` for the three functions, and `runtime-<hash>.zip` for the agent runtime, with its dependencies for AgentCore's arm64 Python 3.13. After each, it prints a line to compare with the same line in CI's `python-quality` run of the merged commit, as in step 11: `package: functions manifest sha256 ...`, then `package: runtime manifest sha256 ...`.

### 14. permanent, with PR 4 (you)

1. Plan:

   ```bash
   terraform -chdir=infra/aws/permanent plan -out=permanent.tfplan
   ```

   Read the plan before you apply it. It adds 29 resources, changes 2 and destroys none: the intake and the notifier change in place, because the code they share changed. Check that:
   - `aws_s3_object.runtime_package` uploads `build/lambda/runtime-<hash>.zip`, with the hash of step 13, and the three functions use `functions-<hash>.zip`;
   - `aws_bedrockagentcore_agent_runtime.session` has the entry point `opentelemetry-instrument`, `main.py`, network mode `PUBLIC`, and `SKELETON_MODEL_ID` `us.anthropic.claude-haiku-4-5-20251001-v1:0`;
   - `aws_bedrockagentcore_gateway.tools` has `authorizer_type = "AWS_IAM"` and no `exception_level`;
   - the starter shows `reserved_concurrent_executions = 5`, and its queue mapping `maximum_concurrency = 5`;
   - no write action has a `*` resource without a condition (REQ-102.1). Two have one, each held by a condition: the runtime's trace writes, which X-Ray grants on `*` only, to `us-east-1`; and its `cloudwatch:PutMetricData`, to the namespaces `SreLab/Skeleton` and `bedrock-agentcore`.
2. Apply it, and wait for `Apply complete!`:

   ```bash
   terraform -chdir=infra/aws/permanent apply permanent.tfplan
   ```

   If it stops with `no such file or directory` for `build/lambda/runtime-...zip`, the packages of this commit are not built: do step 13, then plan again. If the agent runtime fails because its role cannot be assumed, IAM had not caught up yet: plan and apply again.

   If it stops at `aws_cloudwatch_log_group.runtime` with `ResourceAlreadyExistsException`, AgentCore created the runtime's log group itself, before Terraform could. Bring it under Terraform, which then sets its 14-day retention, and run step 14 again from its plan:

   ```bash
   terraform -chdir=infra/aws/permanent import aws_cloudwatch_log_group.runtime "$(aws logs describe-log-groups --log-group-name-prefix /aws/bedrock-agentcore/runtimes/sre_lab_session- --query 'logGroups[0].logGroupName' --output text)"
   ```
3. Only after `Apply complete!`, delete the plan file:

   ```bash
   rm infra/aws/permanent/permanent.tfplan
   ```

### 15. The read server's image, once (you)

`rancher-ai-mcp` publishes no public image (ADR-0002), so you build v1.2.0-alpha.5 from its pinned commit, for the Rancher host's x86, and push it to the repository from step 14. Its tags are immutable, so this is needed once.

1. Sign Docker in to the repository. Its address carries your account ID, so it goes into a variable, not onto the screen. The second command prints `Login Succeeded`:

   ```bash
   REPO_URL=$(aws ecr describe-repositories --repository-names sre-lab/rancher-ai-mcp --query 'repositories[0].repositoryUri' --output text)
   aws ecr get-login-password | docker login --username AWS --password-stdin "${REPO_URL%%/*}"
   ```

2. Build and push, straight from the commit on GitHub, as the Phase 0 spike did. Building for x86 on a Mac takes a few minutes:

   ```bash
   docker buildx build --platform linux/amd64 --provenance=false --build-arg VERSION=v1.2.0-alpha.5 --build-arg COMMIT=46f49c7e4e296e003b01c05ab97fb918c733cb49 -f package/Dockerfile -t "$REPO_URL:v1.2.0-alpha.5" --push 'https://github.com/rancher/rancher-ai-mcp.git#46f49c7e4e296e003b01c05ab97fb918c733cb49'
   ```

3. Check that ECR holds it, and read its scan. The first command prints the image's digest; the second, once the scan is done, the count of findings by severity:

   ```bash
   aws ecr describe-images --repository-name sre-lab/rancher-ai-mcp --image-ids imageTag=v1.2.0-alpha.5 --query 'imageDetails[0].imageDigest' --output text
   aws ecr describe-image-scan-findings --repository-name sre-lab/rancher-ai-mcp --image-id imageTag=v1.2.0-alpha.5 --query 'imageScanFindings.findingSeverityCounts'
   ```

   Tell Claude about any `CRITICAL` finding before you go on.
4. Sign Docker out:

   ```bash
   docker logout "${REPO_URL%%/*}"
   ```

### 16. Rebuild the lab (you)

Follow steps 3 to 6. In step 3, read the plan for four more things:

- no warning `read_server_image_is_in_ecr`. It means ECR holds no image for the pinned tag, and the Rancher host would come up without the read server: stop, and do step 15 first. Adding the image after the apply replaces the Rancher host;
- no warning `permanent_layer_has_the_gateway`. It means `permanent` was not applied with PR 4: do step 14 first;
- `aws_lb.rancher_mcp` is internal, with `drop_invalid_header_fields = false`, and both `aws_lb.rancher` load balancers keep `true`;
- `aws_bedrockagentcore_api_key_credential_provider.rancher_agent[0]` reads `sre-lab/rancher-agent-token` (`api_key_secret_source = "EXTERNAL"`, `json_key = "token"`), and `aws_bedrockagentcore_gateway_target.k8s_read[0]` sends the token in `R_token`;
- `aws_secretsmanager_secret_version.rancher_agent_token_placeholder` shows `secret_string_wo` as `(write-only attribute)`. It gives the token secret a placeholder, `{"token": "unset"}`, so the credential provider can be created in the same apply. Step 5 writes the real token over it, and reads through the Gateway work only from then on.

In step 4, the boot log says `The read server (LC19) waits for Rancher's settings.`, and, a few minutes after the admin password, `The read server (LC19) starts: Rancher's settings are filled.` In step 5, the script also prints `Cluster ID: ... is in /sre-lab/rancher-cluster-id.`; the ID is an identifier, not a secret.

Then check the read server. In a Session Manager shell on the host (step 4), the first command shows one pod, `Running` and `1/1` ready; the second prints Rancher's in-cluster address, which the server reads, starting with `https://`:

```bash
sudo k3s kubectl -n cattle-ai-agent-system get pods
sudo k3s kubectl get settings.management.cattle.io internal-server-url -o jsonpath='{.value}{"\n"}'
```

Type `exit`. Back in your terminal, the MCP load balancer finds the server healthy. This prints `healthy`:

```bash
aws elbv2 describe-target-health --target-group-arn "$(aws elbv2 describe-target-groups --names sre-lab-rancher-mcp --query 'TargetGroups[0].TargetGroupArn' --output text)" --query 'TargetHealthDescriptions[].TargetHealth.State' --output text
```

The Gateway target's `READY` status proves nothing by itself (ADR-0002); step 17 calls through it.

### 17. The skeleton checkpoint: demo and verification (you)

This is the demo the skeleton must pass (functional-spec.md, "Skeleton acceptance scenario"), and the checkpoint where you sign it off.

1. Note the time, in UTC:

   ```bash
   SINCE=$(date -u +%Y-%m-%dT%H:%M:%SZ)
   ```

2. Turn on the fault: `paymentFailure` at `100%` ("Setting a demo flag out of band").
3. Run the verification from the repository root. It waits up to 20 minutes for the `payment` incident to end, then up to 5 more for each piece of evidence that arrives late: metrics, spans and the Gateway's log:

   ```bash
   uv run python -m tools.skeleton.verify --since "$SINCE"
   ```

4. Put the flag back from Git ("Setting a demo flag out of band"), then do the dead-letter check below.

It prints a line per step, then `Result: PASS` or `Result: FAIL`, and exits with 0 or 1. Paste its output into the pull request as evidence: it names the incident and counts things, and never prints the token, your domain or your account ID.

| Step | Checks | Proves |
|---|---|---|
| 3 | `record_created` is 60 s or less after `alert_fired` | AC2.6.1 |
| 4 | `session_started` is 120 s or less after `alert_fired`, and the `AlertToSessionSeconds` metric agrees | AC3.1.1 |
| 5 | one allowed `k8s_read` call; its ReadCheck succeeded with 1 or more pods; one `execute_tool k8s_read` span carries the incident ID | AC3.1.2 |
| 6 | the incident is `escalated` with `skeleton_read_done`, and `SessionsEnded` counted a `read_ok` end | the session's end write |
| 7 | with the agent's token, 36 access reviews answer as expected: 16 no in the lab cluster; in Rancher's own cluster, 18 no and 2 yes (`get` on the `local` record and on the lab cluster's record); the Gateway lists only `k8s-read___listKubernetesResources`, refuses `k8s-read___patchKubernetesResource` as `not_in_catalogue`, and logs the refusal | AC3.1.3, BR7.1 to BR7.4, REQ-050.1 (ADR-0008) |

Step 7 needs your admin profile: it reads the agent's token, which the coding agent's role may not (BR7.4). It changes nothing (BR7.3): an access review only asks Kubernetes a question, and the Gateway refuses the unlisted tool before any server sees the call, which carries no arguments. To check one incident, add `--incident-id <ID>`.

The reviews in Rancher's own cluster go through `/k8s/clusters/local` and prove that `agent-cluster-lookup` (ADR-0008) stays as narrow as `configure_rancher.py` writes it. The 2 that must answer yes are the lookups the read server makes before every read. The 18 that must answer no: list or watch the cluster records; get a record that is neither of the two (`c-other`); create a record, update or patch `local`, delete the lab cluster's; get or list Secrets, cluster-wide and in `cattle-system`; list the pods in `cattle-system`; list users, tokens, global roles and global role bindings; create a global role binding, update a global role. The full list and the reasons are in the docstring of `rancher_cluster_reviews` in `tools/skeleton/verify.py`. If Rancher refuses them with HTTP 403, the agent has lost `get` on the `local` record, which is Rancher's gate to its own cluster: run `configure_rancher.py` again.

### The burst test

The design's burst is 200 alerts across 15 services in one minute, in three shapes: single alerts, groups of 20, and late joiners (scalability-design.md, SC-1).

- **Recorded, on every pull request.** `tests/u1/intake/test_intake.py` sends that burst, with 4 malformed alerts, through the intake against moto, and checks that every alert is recorded once or dead-lettered, with one open incident per service and one session start each. CI runs it; to run it yourself:

  ```bash
  uv run pytest tests/u1/intake -k burst -q
  ```

- **Against the real lab, not in u1.** It needs a tool that publishes the burst to the lab topic, which no u1 PR adds, and while Bedrock is blocked the sessions it starts would end at their first model call. You chose to leave the live burst to performance validation (2026-11-14).

### Checks at the end of PR 4

| Check | How | Passes when |
|---|---|---|
| AC3.1.1, AC3.1.2, AC3.1.3 | Step 17 | `Result: PASS, 5 of 5 steps passed.` |
| REQ-111.1: unsigned calls are refused | `curl -s -o /dev/null -w '%{http_code}\n' -X POST "$(terraform -chdir=infra/aws/permanent output -raw gateway_url)"` | `401` or `403` |
| REQ-013.1: the coding agent cannot read the token | `AWS_PROFILE=sre-lab-ro aws secretsmanager get-secret-value --secret-id sre-lab/rancher-agent-token` | `AccessDeniedException` |
| REQ-110.2: the Gateway's call log | `aws logs describe-log-groups --log-group-name-prefix /aws/vendedlogs/bedrock-agentcore/gateway/sre-lab-tools --query 'logGroups[].retentionInDays'` | `30` |
| No session start left waiting | `aws sqs get-queue-attributes --queue-url "$(terraform -chdir=infra/aws/permanent output -raw session_start_queue_url)" --attribute-names ApproximateNumberOfMessages --query Attributes`, then the dead-letter check below | both counts `0` |

## After each demo: the dead-letter check

Alerts that cannot be recorded wait in the dead-letter queue (LC8), which PR 3 adds. A notice reaches Slack only when the queue goes from empty to holding items, and only once (observability-design.md, OD-4), so after each demo run, check it yourself. The queue's URL carries your account ID, so it goes into a variable, not onto the screen:

```bash
DEAD_LETTER_QUEUE_URL=$(terraform -chdir=infra/aws/permanent output -raw dead_letter_queue_url)
aws sqs get-queue-attributes --queue-url "$DEAD_LETTER_QUEUE_URL" --attribute-names ApproximateNumberOfMessages ApproximateNumberOfMessagesNotVisible --query Attributes
```

Both counts must be `0`. If not, find and fix the cause, then replay the items from the repository root:

```bash
uv run python -m tools.lab.replay_dead_letters
```

It prints one line per item: its shape, what it did, and the result, never the item's content. An alert goes back through the intake, where an alert already recorded changes nothing; a session start goes back to the session-start queue, unless its incident is finished or its session started, when it is dropped with that reason. Items it cannot replay stay in the queue, and the last line counts them. Running it again is safe.

## Teardown by hand, after each session (you)

Until u3 adds the teardown command and the nightly job, destroy the lab layer yourself whenever you stop working; left running, it costs about US$250 a month (ADR-0005).

```bash
terraform -chdir=infra/aws/lab destroy
```

- The permanent layer, the state bucket and your SSM parameters stay. So do, from PR 2, the Prometheus workspace and its history, the alert rule, the lab topic, the demo's logs and the dashboard; from PR 3, the incident table, the two queues, the intake, the notifier and their alarms, which cost nothing while idle; and, from PR 4, the starter, the agent runtime, the Gateway and its log, and the read server's image.
- The two Rancher secrets are deleted at once, with no recovery window, so the next rebuild can create them again.
- The Collector's role and its Pod Identity association go with the lab, and come back with the next rebuild. So do, from PR 4, the read server and its load balancer, the Gateway's target, its credential provider and `/sre-lab/rancher-cluster-id`. The destroy waits while AgentCore removes the target's private endpoint, which can take several minutes. A session started while the lab is down ends `session_error`, since it finds no cluster ID.
- Check that nothing billable is left:

  ```bash
  aws resourcegroupstaggingapi get-resources --tag-filters Key=teardown-policy,Values=destroy \
    --query 'ResourceTagMappingList[].ResourceARN'
  ```

  The list must be empty. A deleted resource can stay in this list for a few minutes; delete anything still there after that yourself.

To rebuild, repeat steps 3 to 6. Each rebuild takes the newest Ubuntu 24.04 image and issues the agent a new token.

## Rollback

| What changed | How to roll back |
|---|---|
| Terraform in `permanent` or `lab`, the alert rule included | A revert pull request; after it merges, apply the same root again |
| A broken lab | `terraform -chdir=infra/aws/lab destroy`, then rebuild |
| Rancher's settings | Run `tools/lab/configure_rancher.py` again; it corrects the role, the bindings, the sign-in and the Fleet repository |
| A Fleet bundle under `platform/` | A revert pull request; Fleet deploys the reverted `main` by itself |
| A flag set out of band | Put the Git value back ("Setting a demo flag out of band") |
| The dashboard or its data sources | A revert pull request; after it merges, repeat step 10 |
| The intake, the notifier or their alarms (PR 3) | A revert pull request; after it merges, repeat steps 11 and 12. A revert that removes the incident table stops at its deletion protection, on purpose (REQ-140.3) |
| The session path (PR 4): the starter, the runtime, the Gateway, the read server | A revert pull request; after it merges, repeat steps 13 and 14, then rebuild the lab. The token's form and the credential provider change together, so revert `configure_rancher.py` with them, and run it again after the rebuild |
| Stop new sessions at once, before a revert merges | Turn the starter's queue mapping off: `aws lambda update-event-source-mapping --uuid "$(aws lambda list-event-source-mappings --function-name sre-lab-session-starter --query 'EventSourceMappings[0].UUID' --output text)" --no-enabled`. Starts then wait in the queue for a day. The same command with `--enabled` turns it back on, and so does the next apply of `permanent` |

## When something fails

- **The script says Rancher did not answer.** Look at the host's boot log (step 4), and at the targets' health: EC2, Target groups, `sre-lab-rancher-public`. The health check calls `/healthz` on port 443.
- **The cluster does not turn active.** On EKS: `kubectl -n cattle-system get pods` and `kubectl -n cattle-system logs deploy/cattle-cluster-agent`. The agents reach Rancher through the internal load balancer, as `rancher.<your domain>` resolves inside the VPC to it.
- **A CI plan fails on `lab` before `permanent` is applied.** Expected: `lab` reads the permanent layer's state and the SSM parameters.
- **The `lab` plan warns `permanent_layer_has_the_collector_destinations`.** `permanent` has not been applied with PR 2 yet. CI shows this warning on PR 2 itself, which is expected; before your own apply of `lab`, apply `permanent` first (step 7).
- **A bundle stays `NotReady`.** Open it in Rancher, Continuous Delivery, Git Repos, `sre-lab-platform`, or look at the pods on EKS: `kubectl -n otel-demo get pods` and `kubectl -n observability get pods`. The demo needs about five minutes after the flags bundle is Ready.
- **The Collector restarts, logging `could not retrieve credential provider`.** It started before the lab's Pod Identity association existed, so it has no AWS credentials. With the lab applied, restart it once: `kubectl -n observability rollout restart deployment otel-collector`.
- **The Collector logs 403 or 404 for `aps-workspaces`.** `platform/otel-collector/values-aws.yaml` still holds `SET-ME`, or another workspace's ID (step 8).
- **The Collector logs 403 for `logs` or `xray`.** Compare its role, `sre-lab-otel-collector`, with `infra/aws/lab/collector.tf`, and check that CloudWatch Transaction Search is on (PR 1, `permanent`).
- **No alert reaches the lab topic.** Look at the workspace's own log group, `/aws/vendedlogs/prometheus/sre-lab`: it records rule errors and failed publishes, a template error included.
- **The alert fired but no incident appears.** Read the intake's log group, `/aws/lambda/sre-lab-intake`: each alert logs `alert applied` with its outcome, or `work dead-lettered` with its reason, and never the alert's content. Then do the dead-letter check.
- **The incident stays `open`: no session started.** Read the starter's log group, `/aws/lambda/sre-lab-session-starter`, and its alarm, `sre-lab-start-failures`. A start the runtime refused is received twice more, then moves to the dead-letter queue, and the starter logs `session_start_failed` on the last attempt. Replay it once the cause is fixed.
- **The session ends `session_error` at once.** Read the runtime's log group, `/aws/bedrock-agentcore/runtimes/<runtime ID>-DEFAULT` (`terraform -chdir=infra/aws/permanent output -raw runtime_log_group_name`). Every model call fails while the account's Bedrock block lasts ("Error 002"). `/sre-lab/rancher-cluster-id` still `unset` means `configure_rancher.py` has not run since the rebuild.
- **The session ends `read_failed`.** The read itself failed; the incident's ReadCheck holds its kind. `unreachable` with an internal error from the Gateway: the target's private endpoint, the MCP load balancer's health, or the Gateway role's access to the token (ADR-0002: the role needs its own workload identity as well). `denied`: Rancher refused the token, so run `configure_rancher.py` again. `invalid_response`, with the server's text `get cluster ID error:` and nothing after it: Rancher refused the read server's lookup of the cluster record, because `sre-agent` lacks the `agent-cluster-lookup` role or the role names an earlier rebuild's cluster (ADR-0008), so run `configure_rancher.py` again. The Gateway's call log, `/aws/vendedlogs/bedrock-agentcore/gateway/sre-lab-tools`, shows each call and its error.
- **The lab apply fails creating `aws_bedrockagentcore_api_key_credential_provider.rancher_agent[0]`** with `Secrets Manager can't find the specified secret value for staging label: AWSCURRENT`. The token secret has no current value, which the placeholder version prevents. Check that `aws_secretsmanager_secret_version.rancher_agent_token_placeholder` was created in the same apply. If you need the lab before the cause is found, run step 5, which writes the token, then plan and apply again.
- **The lab apply fails creating `aws_bedrockagentcore_gateway_target.k8s_read`** with a validation error on its tool schema. AWS documents only that the static schema must follow the MCP specification; this one is shaped as a `tools/list` result, `{"tools": [...]}` (ADR-0007). Tell Claude the error: the other shape is a list of the tools alone.
- **The boot log ends `Timed out waiting for Rancher's settings internal-server-url and internal-cacerts`.** Rancher ran, but did not fill the two settings the read server needs within 30 minutes, so the host never gave K3s the server's manifest. Look at Rancher's own log: `sudo k3s kubectl -n cattle-system logs deploy/rancher`. Rebuilding the Rancher host starts over.
- **Every read fails with `host must be a URL or a host:port pair` and `/k8s/clusters/local`.** The read server started while `internal-server-url` was empty, and it reads that setting only at start. The host's boot now waits for it, so this means a host built before that change: restart the server once in a Session Manager shell, `sudo k3s kubectl -n cattle-ai-agent-system rollout restart deployment rancher-mcp-server`.
- **The read server's pod stays in `ImagePullBackOff`.** K3s's kubelet pulls from ECR through the credential provider in `/var/lib/rancher/credentialprovider`, with the host role's `pull-read-server-image` policy. The boot log (step 4) says whether the provider was fetched; `sudo k3s kubectl -n cattle-ai-agent-system describe pod` shows the pull error.
- **The MCP target group is unhealthy.** The read server's pod is not ready, or its node port, 30992, is closed to the load balancer: compare the security groups with `infra/aws/lab/rancher_mcp.tf`.
- **Step 4 or 6 of the verification fails for a missing metric** while the incident looks right. The runtime writes its metrics with PutMetricData, which its role allows only in the namespaces `SreLab/Skeleton` and `bedrock-agentcore`; its log says `metric not written` with the error.
- **Step 5 finds no span.** Spans arrive a minute or two after the session, through Transaction Search (PR 1), and the verification waits 5 minutes for them. AgentCore puts a new runtime's spans in the runtime's own log group, stream `spans`; older runtimes use `aws/spans`. The verification reads both. None at all means the runtime's OpenTelemetry instrumentation did not start, or X-Ray may not write to the runtime's log group: the runtime's log shows why.

## Versions pinned in PR 1

| Component | Version | Source |
|---|---|---|
| Terraform AWS provider | 6.73.0, in all roots | Terraform Registry, newest release on 2026-11-11 |
| EKS | 1.36, add-ons at their 1.36 defaults | `eks:DescribeClusterVersions` and `DescribeAddonVersions`, us-east-1, 2026-11-11; Rancher 2.15.3 supports EKS up to 1.36 |
| Rancher | chart and app 2.15.3 | newest 2.15 release (2026-10-29); chart SHA-256 from the stable repository's index |
| K3s | v1.36.6+k3s1 | newest v1.36 release; binary SHA-256 from its `sha256sum-amd64.txt` |
| Ubuntu | 24.04 LTS, current image | Canonical's public SSM parameter, read at each rebuild |
| Managed Grafana | 13.2 | `grafana:ListVersions`, us-east-1, 2026-11-11 |

## Versions pinned in PR 2

Every image is pinned by the digest of its multi-arch index, which holds linux/arm64 for the Graviton nodes. Digests were read from the registries on 2026-11-12, and are in `platform/otel-demo/values.yaml` and `platform/otel-collector/values.yaml`.

| Component | Version | Source |
|---|---|---|
| OpenTelemetry Demo chart | 0.42.6 (app 3.1.0) | The chart repository's index, newest on 2026-11-12 |
| Demo images | 3.1.0, 22 images | `ghcr.io/open-telemetry/demo` |
| flagd | v0.16.0, the chart's own pin | `ghcr.io/open-feature/flagd` |
| PostgreSQL and Valkey | 18.4 and 9.0.4-alpine3.23, the chart's own pins | Docker Hub and `ghcr.io/valkey-io/valkey` |
| busybox, for the init containers | 1.38.0 | Docker Hub; the chart asked for `latest` |
| OpenTelemetry Collector chart | 0.178.3 | The chart repository's index, newest on 2026-11-12 |
| OpenTelemetry Collector | contrib 0.163.2 | Docker Hub `otel/opentelemetry-collector-contrib` |
| Terraform Grafana provider | 4.54.0, in `dashboards` | Terraform Registry, newest release on 2026-11-12 |

## Versions pinned in PR 4

The agent runtime's Python packages are pinned exactly in `pyproject.toml`, in its `runtime` group, and locked with their hashes in `uv.lock`.

| Component | Version | Source |
|---|---|---|
| `rancher-ai-mcp`, the read server | v1.2.0-alpha.5, commit `46f49c7e4e296e003b01c05ab97fb918c733cb49`; the image by the digest of your build (step 15) | ADR-0002 |
| ECR credential provider, for K3s's kubelet | v1.31.7, SHA-256 `7644623e4ec9ad443ab352a8a5800a5180ee28741288be805286ba72bb8e7164` | artifacts.k8s.io; v1.31.8, v1.32.8, v1.33.4, v1.34.3, v1.35.0 and v1.36.1 are not published there (checked 2026-11-14) |
| Agent runtime | AgentCore Runtime, `PYTHON_3_13` on arm64, code from S3 | Terraform AWS provider 6.73.0 |
| Model | Claude Haiku 4.5, `us.anthropic.claude-haiku-4-5-20251001-v1:0` | `skeleton_model_id` in `infra/aws/permanent/variables.tf` (BR5.9) |
| Strands Agents | 1.65.0 | `pyproject.toml`, `runtime` group |
| Bedrock AgentCore SDK | 1.26.0 | `pyproject.toml`, `runtime` group |
| MCP Python SDK | 1.30.0 | `pyproject.toml`, `runtime` group |
| AWS Distro for OpenTelemetry (Python) | 0.22.0, with `opentelemetry-api` 1.45.1 | `pyproject.toml`, `runtime` group |
