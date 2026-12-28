# Azure lab runbook: build, check and tear down

This runbook builds the Azure lab of the walking skeleton, checks it with read-only queries, and tears it down. Every step comes from a script header or from a pull request that was run against the real lab: #43 (permanent layer and bootstrap), #44 (lab layer and the Rancher script), #48 and #49 (telemetry and the alert rule), #55 (cost guards).

Steps marked **(you)** create, change or delete cloud resources, or need your own sign-in. Run them yourself, in a terminal outside Claude Code. The coding agent works with read-only credentials, and its guard hook blocks it from running them.

Run each block on its own and read its result before you run the next one. No block holds a comment, so each one can be pasted whole into any shell.

## What the lab is made of

| Layer | Resource group | What it holds | Created by | Removed by teardown |
| --- | --- | --- | --- | --- |
| Bootstrap | `rg-sre-lab-state` | Terraform state storage, the App Configuration store with your private values, the CI plan identity `sre-lab-ci-plan` | `infra/azure/bootstrap.sh`, once | No |
| Permanent | `rg-sre-lab` | DNS zone, two Key Vaults, the Rancher host's identity, Entra app registrations, the log and metrics stores, the alert rule groups, the two action groups, and the alert pipeline: Service Bus, the Cosmos DB ledger and four function apps | `infra/azure/permanent` | No |
| Budget | None: the budget belongs to the subscription | The US$200 budget and its alerts | `infra/azure/permanent` until u3; since then `infra/azure/budget` holds it ([u3-lab-operations.md](u3-lab-operations.md), rollout step 4) | No |
| DNS delegation | Route 53, in AWS | One NS record that delegates `lab.<your domain>` to the Azure zone | `infra/aws/dns`, once | No |
| Lab | `rg-sre-lab-env` (and `rg-sre-lab-aks-nodes`, which AKS manages) | Virtual network, AKS cluster `aks-sre-lab`, Rancher host `vm-sre-rancher`, Managed Grafana `amg-sre-lab`, the nightly shutdown | `infra/azure/lab` | Yes |

The lab runs in East US 2 (`eastus2`). Check any quota or machine size against that region, not East US.

While the lab layer exists it costs about US$0.29 an hour for its three machines, plus disks, a public address and Managed Grafana. The Rancher host stops every night at 03:00 UTC (see [Start the Rancher host after the nightly shutdown](#start-the-rancher-host-after-the-nightly-shutdown)); the AKS nodes do not. Tearing the lab layer down is what ends its cost.

## Before you start

You need, on your own machine:

- the Azure CLI, signed in with `az login` as the subscription's owner;
- the GitHub CLI, signed in with `gh auth login` as the repository's owner;
- Terraform, `uv`, `kubectl` and `jq` (see [phase-0.md](phase-0.md), step 2);
- `kubelogin`, the AKS sign-in helper:

```
brew install Azure/kubelogin/kubelogin
```

- the AWS CLI with your AWS admin profile, for the DNS delegation only.

Run every command from the root of a checkout of `main`.

## One-time setup

You do this once for the subscription. A later rebuild of the lab skips it: the bootstrap's resources, the permanent layer, the state files, the DNS delegation and the Rancher sign-in secret all survive a teardown.

### 1. Protect the GitHub environment (you)

The CI plan identity trusts any job that runs in the GitHub environment `terraform-plan`, so that environment must exist and name you as its required reviewer before the identity is created. The bootstrap checks this and stops without creating anything if it is not so. If it stops, it prints the command that creates or protects the environment; run that command, then run the bootstrap again.

### 2. Run the bootstrap (you)

```
infra/azure/bootstrap.sh
```

It registers the resource providers, creates the state storage, the App Configuration store and the CI plan identity, and asks you, one value at a time, for six private values: your address ranges for the allowlist, your e-mail address, your Entra object ID, your domain, and the organisation name and country code for the Claude deployments. What you type is not shown and not saved to disk. Pressing Enter keeps a value that is already stored.

It must end with `bootstrap: complete`.

The script also sets up u2's two CI identities, and it checks the GitHub environments `guardrail-checks` and `claude-review` before it creates anything. On a first setup, create those two environments first, as [the u2 runbook's rollout step 5](u2-coding-agent-guardrails.md#rollout-step-5-the-reviews-foundry-resource-the-ci-environments-the-labels-and-the-two-ci-identities) says. The review identity's part needs the permanent layer applied, so on a first setup the script stops at the end with `the review's Foundry resource is not in rg-sre-lab yet`; run it again after step 5, and it then ends with `bootstrap: complete`.

It is safe to run again. Run it again whenever a pull request changes it (for example, when a new resource provider is added), and only after your checkout is at the merged `main`: an old copy of the script reports `complete` without the new change.

To change a stored value later, such as your allowlist after your public address changes, run the bootstrap again and type the new value at its prompt.

### 3. Set the four environment secrets (you)

The bootstrap's last lines name four values. Set each one as a **secret** of the `terraform-plan` environment, not as a variable: a variable's value is printed in the public workflow log. Each command asks for the value; paste it at the prompt.

```
gh secret set AZURE_CLIENT_ID --env terraform-plan
```

```
gh secret set AZURE_TENANT_ID --env terraform-plan
```

```
gh secret set AZURE_SUBSCRIPTION_ID --env terraform-plan
```

```
gh secret set TFSTATE_STORAGE_ACCOUNT --env terraform-plan
```

They are identifiers, not credentials. Do not paste them into a file in the repository or into a chat.

### 4. Initialise each root once (you)

The CI plan identity is read-only, so it cannot create a root's first, empty state file. You create all three once:

```
tools/tf.sh permanent init -lockfile=readonly
```

```
tools/tf.sh lab init -lockfile=readonly
```

```
tools/tf.sh budget init -lockfile=readonly
```

Each must print `Terraform has been successfully initialized!`. After this, CI can plan all three roots, and a rebuild of the lab needs no new `init` on the same machine. Since u3's PR 5 the budget root holds no `import` block, so in an empty subscription it creates the budget when you apply it. Azure accepts a budget's start date in the past only within the current month, so a later month needs the `budget_start_date` default moved first, in a pull request. Where the budget already exists in Azure but in no state, the apply stops and says that it must be imported. This runbook's u3 rewrite adds the step that applies the budget root.

### 5. Apply the permanent layer (you)

```
tools/tf.sh permanent plan -out=permanent.tfplan
```

Read the plan. A resource to destroy is a reason to stop.

```
tools/tf.sh permanent apply permanent.tfplan
```

It must end with `Apply complete!`.

If the apply fails because the subscription is not registered for a resource provider, your bootstrap was older than the pull request that needs it: update your checkout, run the bootstrap again (step 2), then plan and apply again. Registration can take two or three minutes to spread.

### 6. Delegate the lab's DNS zone (you)

Follow [infra/aws/dns/README.md](../../infra/aws/dns/README.md). It plans and applies one Route 53 NS record with your AWS admin profile, and checks the delegation with `dig`. Rancher's certificate is issued through this zone, so the delegation must work before the lab layer is applied.

### 7. Store the Rancher sign-in secret (you)

Rancher signs you in through the Entra app registration `sre-lab-rancher`. Its client secret is created by you, outside Terraform, so that it never sits in Terraform state. This command creates it and writes it straight into the workload Key Vault as `rancher-entra-client-secret`; the value is never shown:

```
az keyvault secret set --vault-name "$(tools/tf.sh permanent output -raw key_vault_uri | sed -E 's|https://([^.]*)\..*|\1|')" --name rancher-entra-client-secret --value "$(az ad app credential reset --id "$(tools/tf.sh permanent output -raw rancher_application_client_id)" --append --display-name rancher-sign-in --years 1 --query password --output tsv --only-show-errors)" --only-show-errors --output none && echo "client secret stored"
```

It must print `client secret stored`. The secret expires after one year; run the same command again before then.

## Deploy the alert pipeline

The permanent layer also holds the alert pipeline: a Service Bus namespace with the queues `alerts` and `session-starts`, the incident ledger in Cosmos DB, and four function apps (intake, pipeline, starter, notifier). Terraform creates the apps empty. This section has not been run against the real lab yet; see [What has not been tested](#what-has-not-been-tested).

If your permanent layer was applied before the pipeline was added, run the bootstrap again first (step 2): it registers three more resource providers and lets the CI plan identity read the ledger's account. Then run `init` for `permanent` again (step 4), because the root gained a local module, and plan and apply it (step 5).

Then follow [tools/deploy/functions.md](../../tools/deploy/functions.md). It stores the Slack webhook in the workload Key Vault, builds the four packages, deploys them, and checks the apps with read-only commands.

The pipeline costs nothing while idle and is not removed by a teardown. Until the hosted agent is connected ([phase-1-skeleton.md](phase-1-skeleton.md), step 9), the starter refuses every session start: the request is kept, dead-lettered after three deliveries, and the notifier tells you in Slack.

## Build the lab

Run this for the first build and for every rebuild after a teardown.

### 8. Choose the Rancher host's image version (you)

The lab layer pins the Ubuntu image of the Rancher host to an exact version, which you set for each plan. `tools/tf.sh` refuses to plan or apply the lab without it.

```
export TF_VAR_rancher_image_version="$(az vm image list --publisher Canonical --offer ubuntu-24_04-lts --sku server --all --location eastus2 --query "[].version" --output tsv | sort | tail -n 1)"
```

```
echo "$TF_VAR_rancher_image_version"
```

It must print one version, such as `24.04.202611301`. Keep this terminal open for the next two steps: the variable lives only in it.

### 9. Apply the lab layer (you)

```
tools/tf.sh lab plan -out=lab.tfplan
```

From an empty lab layer, the plan must end with `Plan: 30 to add, 0 to change, 0 to destroy.` On a lab that is already up, it must say `No changes.`

```
tools/tf.sh lab apply lab.tfplan
```

It must end with `Apply complete! Resources: 30 added, 0 changed, 0 destroyed.`

The Rancher host installs K3s and Rancher on its first boot and gets its certificate from Let's Encrypt through the DNS zone. That takes several minutes after the apply.

### 10. Wait for Rancher

This is a read; Claude can run it too.

```
curl -s "https://$(tools/tf.sh permanent output -raw rancher_hostname)/ping"
```

It must print `pong`. Until Rancher is up it prints nothing or an error; try again a minute later.

### 11. Configure Rancher (you)

```
tools/tf.sh permanent output -json rancher_configuration | uv run python tools/lab/configure_rancher_azure.py --settings -
```

The script signs in as Rancher's local admin, turns on Entra sign-in for your identity, creates the read-only role and the `sre-agent` user, points Fleet at `platform/` on `main`, issues the agent's token into Key Vault, and creates the Collector's Secret on the cluster. Its header in `tools/lab/configure_rancher_azure.py` lists every step.

Partway through, it pauses and prints three commands that register the AKS cluster with Rancher:

1. an `az aks get-credentials` line;
2. `kubelogin convert-kubeconfig -l azurecli`;
3. a `kubectl apply -f https://...` line.

Open a **second** terminal, signed in with `az login`, and run those three there, exactly as printed, one at a time. Copy them from your terminal. The third one holds a registration token and Rancher's host name: run it and paste it nowhere, not into a chat, an issue or a file. It is the one write to the cluster in this step, and it is yours to run.

The first terminal waits by itself. Within a few minutes it prints that the cluster `aks-sre-lab` is ready and carries on. Fleet then deploys the bundles under `platform/`, and the script waits up to 10 minutes for Fleet to create the `observability` namespace before it writes the Collector's Secret there.

It must end with:

```
Rancher is configured.
```

If it stops earlier, fix the cause it names and run the same command again: it is safe to repeat. If it says the `observability` namespace is not on the cluster yet, Fleet has not finished; wait a few minutes and run it again.

### 12. Load the dashboard into Grafana (you)

Managed Grafana is part of the lab layer, so the dashboard goes with every teardown and is loaded again after every rebuild.

```
az grafana dashboard update --name amg-sre-lab --resource-group rg-sre-lab-env --definition platform/dashboards/skeleton.json --overwrite true
```

It must report `"status": "success"` for the dashboard with uid `sre-lab-skeleton`. If `az` says the `grafana` command needs an extension, let it install the `amg` extension and run the command again.

## Check the lab

These are reads, run with your own `az login`. They are the checks used on the live lab on 2026-12-03. Metrics took about ten minutes to appear after the first apply; give a fresh lab that long before you judge them.

### Scrape target

The managed Prometheus add-on must scrape exactly one target, the platform Collector. More than one job means the settings that turn off the add-on's default targets are not being honoured, and the metrics bill grows.

```
ep="$(az resource show --resource-group rg-sre-lab --name amw-sre-lab --resource-type Microsoft.Monitor/accounts --query properties.metrics.prometheusQueryEndpoint --output tsv)" && az rest --method get --url "$ep/api/v1/query" --url-parameters "query=count by (job)(up)" --resource https://prometheus.monitor.azure.com --query "data.result[].{job:metric.job, targets:value[1]}" --output tsv 2>/dev/null
```

It must print one line, for the Collector's job.

### Span metrics

The alert rule reads the span metrics the Collector makes from the demo's traces. On 2026-12-03 they covered 16 services.

```
ep="$(az resource show --resource-group rg-sre-lab --name amw-sre-lab --resource-type Microsoft.Monitor/accounts --query properties.metrics.prometheusQueryEndpoint --output tsv)" && az rest --method get --url "$ep/api/v1/query" --url-parameters "query=count(count by (service_name)(traces_span_metrics_calls_total))" --resource https://prometheus.monitor.azure.com --query "data.result[].value[1]" --output tsv 2>/dev/null
```

It must print a number of services greater than zero.

### Log store

The Collector sends 10% of the demo's traces, and its logs at warning level and above, to Application Insights, which stores them in the Log Analytics workspace `log-sre-lab`. Data there also proves that the Rancher script's Secret step worked.

```
wid="$(az resource show --resource-group rg-sre-lab --name log-sre-lab --resource-type Microsoft.OperationalInsights/workspaces --query properties.customerId --output tsv)" && az rest --method post --url "https://api.loganalytics.io/v1/workspaces/$wid/query" --resource https://api.loganalytics.io --body '{"query":"union withsource=T App* | where TimeGenerated > ago(2h) | summarize n=count(), newest=max(TimeGenerated) by T"}' --query "tables[0].rows" --output json 2>/dev/null
```

It must list `AppRequests` and `AppDependencies` with recent times. The `2>/dev/null` matters: an error from this API can print your tenant ID.

### Dashboard

Open Grafana from the Azure portal (`amg-sre-lab` in `rg-sre-lab-env`) and open the dashboard `sre-lab-skeleton`. Its panels must show data.

## Start the Rancher host after the nightly shutdown

Azure stops and deallocates the Rancher host every day at 03:00 UTC (#55). Nothing starts it again. While it is stopped, Rancher is down and Fleet does not sync; AKS and the demo keep running.

Start it (you):

```
az vm start --resource-group rg-sre-lab-env --name vm-sre-rancher
```

Then wait for Rancher as in [step 10](#10-wait-for-rancher). K3s and Rancher come back as services, and the host keeps its public address. This was tested on 2026-12-03: Rancher loaded again after the host was started following a deallocation.

To change the time or the time zone of the shutdown, set the variables `rancher_shutdown_time` and `rancher_shutdown_timezone` of the lab layer in a pull request.

## Tear the lab down

### 13. Destroy the lab layer (you)

Read the plan of the destroy first. `tools/tf.sh` plans the lab only with an exact image version, so set `TF_VAR_rancher_image_version` as in [step 8](#8-choose-the-rancher-hosts-image-version-you) if this terminal does not hold it.

```
tools/tf.sh lab plan -destroy
```

Every resource in it must belong to the lab layer. Nothing in `rg-sre-lab` or `rg-sre-lab-state` may appear.

Then destroy. It asks you to type `yes`:

```
tools/tf.sh lab destroy
```

It must end with `Destroy complete!`.

### 14. Check what is left

This is a read.

```
az group list --query "[?starts_with(name, 'rg-sre-lab')].name" --output tsv
```

It must print `rg-sre-lab` and `rg-sre-lab-state`, and neither `rg-sre-lab-env` nor `rg-sre-lab-aks-nodes`.

### What survives a teardown

- the bootstrap's resources: the state storage and its state files, the App Configuration store with your private values, the CI plan identity;
- the permanent layer: the DNS zone, both Key Vaults with the Rancher host's certificate and keys and the Rancher sign-in secret, the identities and app registrations, the log and metrics stores with the telemetry already collected, the alert rules and the action groups, and the alert pipeline with the incidents already recorded;
- the budget and its alerts, in their own root, `infra/azure/budget`;
- the NS record in Route 53.

So a rebuild starts at [step 8](#8-choose-the-rancher-hosts-image-version-you). It needs no bootstrap, no `init` and no new sign-in secret. The Rancher script issues the agent a fresh token on each run.

What goes with the lab layer: the AKS cluster and everything Fleet deployed on it, Rancher and its configuration, the Grafana workspace and its dashboard, and the nightly shutdown schedule.

## What has not been tested

- **The alert firing end to end.** The alert rule's cases pass in CI, but no fault has been injected in the demo on the Azure lab. Once the alert pipeline is applied and deployed, a firing alert calls the intake; no real notification has reached it yet, so how Azure Monitor writes the alert rule's ID in one is still an assumption of the code.
- **The alert pipeline on Azure.** Its Terraform validates and its code is unit-tested, but nothing of it has been applied or deployed. The first apply must show that a serverless Cosmos DB account accepts strong consistency and the 30-day continuous backup, and that the function apps accept their publishing settings; the comments in `infra/azure/permanent/cosmos.tf` and `modules/function_app/main.tf` name each fallback. The first deployment must show the three points listed at the end of [tools/deploy/functions.md](../../tools/deploy/functions.md), that the ledger's container-scoped roles are enough for the apps to start, and that an app wakes within a minute of a message arriving.
- **A lab rebuild from zero since #57.** #57 declared the AKS node pool's upgrade settings so that the lab plan stays clean. The first apply from an empty lab layer after it has not happened yet. When it does, the plan right after it must say `No changes.`
- **The Rancher script's retries on the live lab.** Since #59 its waits treat a connection error, a timeout or a 5xx answer as "not ready yet". That was tested with unit tests only.

## Related

- [infra/aws/dns/README.md](../../infra/aws/dns/README.md): the DNS delegation
- [ADR-0015](../adr/0015-lab-vm-size-d2s-v4.md): why the lab's machines are `Standard_D2s_v4`
- [ADR-0016](../adr/0016-collector-connection-string-through-the-rancher-script.md): why the Rancher script writes the Collector's Secret
- [ADR-0017](../adr/0017-demo-telemetry-keeps-30-days.md): how long the telemetry is kept
- [phase-1-skeleton.md](phase-1-skeleton.md): the agent's session, the tool gateway and the read server (PR 5), then the skeleton checkpoint
