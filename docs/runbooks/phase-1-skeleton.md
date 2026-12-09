# Phase 1 runbook: the walking skeleton on Azure

This runbook finishes unit u1 of Phase 1 on Azure: the agent's keyless session, its tool gateway and its read through Rancher (plan PR 5, `feat/REQ-034-keyless-session-rancher-read`), then the skeleton checkpoint, where the demo runs end to end and you sign it off. It starts where two other pages end:

- [azure-lab.md](azure-lab.md) builds the lab, configures Rancher and checks the telemetry;
- [tools/deploy/functions.md](../../tools/deploy/functions.md) deploys the alert pipeline's four function apps.

PR 5 lands in two pull requests, as PR 2 did. PR 5a holds the code, the two images, the deploy script and the permanent layer's changes. PR 5b holds the lab layer's: the read server's subnet, its NSG rule, its Container Apps environment and the app itself. The lab layer reads outputs that the permanent layer gains with PR 5a, so CI can plan PR 5b only once PR 5a is merged and the permanent layer is applied from it (step 3). Steps and checks marked **(PR 5b)** wait until PR 5b is merged and your checkout is at it; the rest run with PR 5a.

The design behind this page is in [ADR-0013](../adr/0013-move-to-azure-with-claude-on-foundry.md) (Azure, Claude on Foundry), [ADR-0014](../adr/0014-tool-gateway-choice.md) (API Management as the tool gateway) and [ADR-0022](../adr/0022-read-server-on-container-apps-behind-the-gateway.md) (the read server on Container Apps, its network, and the gateway's policy). The AWS version of this runbook, kept for the record, is in this file's history before PR 5.

Steps marked **(you)** create, change or delete cloud resources, or need your own sign-in. Run them yourself, in a terminal outside Claude Code, signed in with `az login` as the subscription's owner. The coding agent works with read-only credentials, and its guard hook blocks it from running them.

Run each block on its own and read its result before you run the next one. No block holds a comment, so each one can be pasted whole into any shell. Where a step asks you to send something back, send only the line it names: the full output of some commands holds your subscription ID.

## What PR 5 adds

| PR | Layer | What | Name | Why |
| --- | --- | --- | --- | --- |
| 5a | Permanent | Microsoft Foundry resource, key authentication off, with its project | `aif-sre-lab-<suffix>`, `sre-lab-proj` | Claude on Foundry with Entra tokens only (REQ-107) |
| 5a | Permanent | Three Claude deployments, version 2, Data Zone Standard | `claude-haiku-5-5`, `claude-sonnet-5-5`, `claude-opus-5-5` | The declared models (REQ-108); the skeleton calls Haiku |
| 5a | Permanent | Container registry, Basic, admin user off | `acrsrelab<suffix>` | The hosted agent's and the read server's images, pulled by digest with managed identities |
| 5a | Permanent | API Management, Consumption tier, its API, policy, named values, logger and diagnostic | `apim-sre-lab-<suffix>` | The tool gateway: catalogue, kill switch, the agent's token check, the Rancher token from Key Vault, and a decision record for every refusal (REQ-109, REQ-102, REQ-110) |
| 5a | Permanent | Two Entra app registrations, used as token audiences only | `sre-lab-tool-gateway`, `sre-lab-mcp` | The agent's token for the gateway; the gateway's token for the read server |
| 5a | Permanent | The read server's identity | `id-read-server` | Pulls the read server's image |
| 5a | Permanent | The hosted agent's roles, once its identity exists | Cosmos DB ledger writer, Cognitive Services User, Monitoring Metrics Publisher; the starter's Foundry Agent Consumer on the agent | What the session may do, and who may start it |
| 5a | Foundry, not Terraform | The hosted agent | `sre-skeleton` | The session (LC6), created by `tools/deploy/hosted_agent.py` |
| 5b | Lab | A /27 subnet, one NSG rule on Rancher's NSG, a Container Apps environment and the read server | `snet-read-server`, `allow-https-from-read-server`, `cae-sre-lab`, `ca-read-server` | The read server (LC19) reaches Rancher's private address on 443; only the gateway's identity may call it |

The permanent additions cost little while idle: the registry has a small daily charge, the gateway's first million calls each month are free, and the Claude deployments are paid by the token. With PR 5b, one replica of the read server runs while the lab exists, about US$0.008 an hour when idle, and goes with the lab at teardown. Check your first bill after the lab apply for the Container Apps environment's public addresses (an open question in ADR-0022).

## Before you start

- The lab is up and checked: [azure-lab.md](azure-lab.md), steps 1 to 12. The Rancher script has run, so the workload Key Vault holds the agent's token as `rancher-agent-token`.
- The alert pipeline is deployed: [tools/deploy/functions.md](../../tools/deploy/functions.md).
- Your checkout is at the commit you apply, with `uv sync` run once.

No Docker is needed: the images are built in the registry.

## PR 5: the keyless session, the gateway and the read server

Once PR 5a is merged, run steps 1 to 5 and 7 to 10, in that order. Step 6 is PR 5b's: once PR 5b is merged, update your checkout, run step 6, then go on to the skeleton checkpoint.

### 1. Run the bootstrap again (you)

PR 5 adds four resource providers (`Microsoft.ApiManagement`, `Microsoft.App`, `Microsoft.CognitiveServices` and `Microsoft.ContainerRegistry`), and the permanent layer now needs the organisation name and country code for the Claude deployments.

```
infra/azure/bootstrap.sh
```

Press Enter to keep each value it already holds. Type the organisation name and the two-letter country code, in capitals, when it asks for them, if you have not stored them before. What you type is not shown, and a value left empty is skipped (`Skipped. Run this script again to set it.`): step 3's plan then stops with `Invalid value for variable` on `claude_org_name` or `claude_country_code`, and you run the bootstrap again. It must end with `bootstrap: complete`.

### 2. Check that the Rancher token's secret exists (you)

The gateway reads the agent's Rancher token from Key Vault, and its Terraform needs the secret to exist.

```
KEY_VAULT_NAME="$(tools/tf.sh permanent output -raw key_vault_uri | sed -E 's|https://([^.]*)\..*|\1|')"
```

```
az keyvault secret show --vault-name "$KEY_VAULT_NAME" --name rancher-agent-token --query name --output tsv
```

It must print `rancher-agent-token`. If it prints an error that the secret was not found, the Rancher script has not run against this vault yet: run [azure-lab.md](azure-lab.md), step 11, and check again.

### 3. Apply the permanent layer (you)

```
tools/tf.sh permanent plan -out=permanent.tfplan
```

Read the plan. It adds the permanent resources in the table above, and changes one resource in place: the starter function app, which gains two settings that stay empty until step 9. It must destroy nothing. Send back its last line, which must end with `0 to destroy.`

```
tools/tf.sh permanent apply permanent.tfplan
```

It must end with `Apply complete!`. Creating the API Management service takes several minutes. Send back the last line.

### 4. Build the two images (you)

```
make package
```

It prints six lines that end with `(compare this line with CI's)`: four for the function apps, then `session` and `read-server`. Each image's build context is a folder in `build/packages/`, named after the hash of its sources.

```
ACR="$(tools/tf.sh permanent output -raw container_registry_name)"
```

```
SESSION_CONTEXT="$(find build/packages -maxdepth 1 -type d -name 'session-*')" && SESSION_TAG="${SESSION_CONTEXT##*/session-}" && echo "$SESSION_TAG"
```

It must print one hash of 64 characters.

```
az acr build --registry "$ACR" --image "session:$SESSION_TAG" --platform linux/amd64 "$SESSION_CONTEXT"
```

Its log must end with a line saying that the run `was successful`.

```
SESSION_DIGEST="$(az acr repository show --name "$ACR" --image "session:$SESSION_TAG" --query digest --output tsv)" && echo "$SESSION_DIGEST"
```

It must print one line that starts with `sha256:`. Send it back.

```
READ_SERVER_CONTEXT="$(find build/packages -maxdepth 1 -type d -name 'read-server-*')" && READ_SERVER_TAG="${READ_SERVER_CONTEXT##*/read-server-}" && echo "$READ_SERVER_TAG"
```

```
az acr build --registry "$ACR" --image "read-server:$READ_SERVER_TAG" --platform linux/amd64 "$READ_SERVER_CONTEXT"
```

```
READ_SERVER_DIGEST="$(az acr repository show --name "$ACR" --image "read-server:$READ_SERVER_TAG" --query digest --output tsv)" && echo "$READ_SERVER_DIGEST"
```

It must print one line that starts with `sha256:`. Send it back. Keep this terminal open: the next steps use both digests.

### 5. Store the read server's digest (you)

The lab layer deploys the read server by this digest, which `tools/tf.sh` reads from App Configuration. Storing it with PR 5a changes nothing until PR 5b's lab apply (step 6) uses it.

```
CONFIG_STORE="$(az appconfig list --resource-group rg-sre-lab-state --query "[].name" --output tsv)"
```

```
az appconfig kv set --name "$CONFIG_STORE" --auth-mode login --key read-server-image-digest --value "$READ_SERVER_DIGEST" --yes --only-show-errors --output none && echo "read-server digest stored"
```

It must print `read-server digest stored`.

### 6. Apply the lab layer (you) (PR 5b)

Run this step once PR 5b is merged and your checkout is at it. Set the Rancher host's image version to the one the running host was built from. The newest version, as in [azure-lab.md](azure-lab.md), step 8, is for a build from zero: on a lab that is up, a newer image would make the plan replace the Rancher host.

```
export TF_VAR_rancher_image_version="$(az vm show --resource-group rg-sre-lab-env --name vm-sre-rancher --query storageProfile.imageReference.exactVersion --output tsv)"
```

```
echo "$TF_VAR_rancher_image_version"
```

It must print one version, such as `24.04.202611301`. Then:

```
tools/tf.sh lab plan -out=lab.tfplan
```

On the lab that is up, it adds the read server's seven resources: the subnet, the NSG rule, the Container Apps environment, its diagnostic setting, the container app, its authentication settings, and the update of the gateway's `read-server-url`. It must change and destroy nothing. Send back its last line.

```
tools/tf.sh lab apply lab.tfplan
```

It must end with `Apply complete!`. Send back the last line.

The lab first applied on 2026-12-08 was planned before the read server's probes and transport were written as Azure answers them (in another order, and capitalised). Its next plan shows two updates once, and one apply records them: `Plan: 0 to add, 2 to change, 0 to destroy.` (the read server and the gateway's `read-server-url`, whose value stays the same), and the plan after it shows `No changes.`

### 7. Point the gateway at the current Rancher token (you)

The gateway keeps a copy of the Key Vault secret and refreshes it every four hours. Each run of the Rancher script issues a new token and deletes the old one, so refresh the copy now and after every run of the script.

```
APIM="$(tools/tf.sh permanent output -raw tool_gateway_name)"
```

```
az rest --method post --uri "https://management.azure.com$(az apim nv show --service-name "$APIM" --resource-group rg-sre-lab --named-value-id rancher-token --query id --output tsv)/refreshSecret?api-version=2024-05-01" --output none && echo "rancher token refreshed"
```

It must print `rancher token refreshed`.

### 8. Deploy the hosted agent (you)

```
uv run python -m tools.deploy.hosted_agent deploy --settings <(tools/tf.sh permanent output -json hosted_agent_configuration) --image-digest "$SESSION_DIGEST"
```

It checks the agent's environment as the session will at start-up, creates a version of `sre-skeleton` from the session image by digest, and waits up to 25 minutes until the version is active. Its last two lines must be:

- `hosted agent: sre-skeleton version <n> is active`;
- on the first deploy, `hosted agent: its identity is new; store it with principal-id and apply the permanent layer again`; on a later one, `hosted agent: its identity is unchanged; no apply is needed`, and you skip step 9.

Send back those two lines. A line that starts `hosted agent: FAIL` names the cause; see [When something fails](#when-something-fails).

### 9. Store the agent's identity and apply the permanent layer again (you)

The agent's identity gets its roles, and the gateway admits it, only once the permanent layer knows its object ID.

```
AGENT_OID="$(uv run python -m tools.deploy.hosted_agent principal-id --settings <(tools/tf.sh permanent output -json hosted_agent_configuration))" && echo "${#AGENT_OID}"
```

It must print `36`.

```
az appconfig kv set --name "$CONFIG_STORE" --auth-mode login --key hosted-agent-principal-id --value "$AGENT_OID" --yes --only-show-errors --output none && echo "agent identity stored"
```

It must print `agent identity stored`.

```
tools/tf.sh permanent plan -out=permanent.tfplan
```

It must end with `Plan: 4 to add, 2 to change, 0 to destroy.`: the agent's three roles and the starter's role on the agent, the gateway's `agent-oid` value, and the starter's two settings. Send back that line.

```
tools/tf.sh permanent apply permanent.tfplan
```

It must end with `Apply complete! Resources: 4 added, 2 changed, 0 destroyed.` Role assignments can take up to ten minutes to take effect.

### 10. Deploy the starter and check that it is connected (you)

PR 5a changed the starter's code: until this deployment, the starter runs PR 4's, which refuses every start. Step 4's `make package` built its package. Deploying again is safe.

```
az functionapp deployment source config-zip --resource-group rg-sre-lab --name "func-sre-starter-$(tools/tf.sh permanent output -raw name_suffix)" --src build/packages/starter-*.zip --build-remote true --only-show-errors --output none && echo "starter deployed"
```

It takes a few minutes and must print `starter deployed`.

```
az functionapp config appsettings list --name "$(tools/tf.sh permanent output -json function_apps | jq -r .starter.name)" --resource-group rg-sre-lab --query "[?name=='HOSTED_AGENT_NAME'].value" --output tsv
```

It must print `sre-skeleton`. Until it does, the starter refuses every session start, and the start is dead-lettered after three deliveries.

## The skeleton checkpoint (you)

This is the demo the skeleton must pass (functional-spec.md, "Skeleton acceptance scenario"), and the checkpoint where you sign it off. It needs both pull requests: run it once PR 5b is merged and step 6 is applied. Wait ten minutes after step 9, so that the agent's roles have taken effect.

Two things to check before each run:

- **Rancher is up.** The Rancher host stops every night at 03:00 UTC, and nothing starts it again ([azure-lab.md](azure-lab.md#start-the-rancher-host-after-the-nightly-shutdown)). With it stopped, the read times out and the access reviews cannot run. Start it if it is stopped, and wait for `pong`.
- **The last run's alert has cleared.** Wait 15 minutes after putting the flag back. The alert resolves only once the error rate has stayed under its threshold for 5 minutes, and the rate looks back 5 minutes, so that takes up to 10. Turned on again before that, the fault continues the same alert, whose incident has already ended, so no new incident is recorded and steps 3 to 6 fail.

### Setting a demo flag out of band (you)

flagd reads the ConfigMap `flagd-base-flags` in `otel-demo`. These are writes to the cluster, with your own Entra sign-in. First get the cluster's credentials, once per terminal:

```
az aks get-credentials --resource-group rg-sre-lab-env --name aks-sre-lab --overwrite-existing
```

```
kubelogin convert-kubeconfig -l azurecli
```

To turn the fault on, here `paymentFailure` at `100%`:

```
kubectl -n otel-demo get configmap flagd-base-flags -o json | jq '.data["demo.flagd.json"] |= (fromjson | .flags.paymentFailure.defaultVariant = "100%" | tojson)' | kubectl replace -f -
```

It must print `configmap/flagd-base-flags replaced`. flagd picks it up within about a minute, and Fleet shows the bundle as `Modified`.

To put the value from Git back:

```
kubectl -n otel-demo get configmap flagd-base-flags -o json | jq --rawfile flags platform/base/flags/demo.flagd.json '.data["demo.flagd.json"] = $flags' | kubectl replace -f -
```

It must print `configmap/flagd-base-flags replaced`.

### 11. Run the demo and the verification (you) (PR 5b)

The verification reads the lab layer's `verify_configuration` output, which PR 5b adds. Note the time, in UTC:

```
SINCE="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
```

Turn the fault on ([Setting a demo flag out of band](#setting-a-demo-flag-out-of-band-you)). Then run the verification from the repository root:

```
uv run python -m tools.skeleton.verify --settings <(tools/tf.sh permanent output -json verify_configuration) --settings <(tools/tf.sh lab output -json verify_configuration) --since "$SINCE"
```

It waits up to 20 minutes for the `payment` incident to end, then up to 5 more for each piece of evidence that arrives late. It prints one line per step, each starting with the step's name and `PASS` or `FAIL`, then a last line that must be `Result: PASS, 6 of 6 steps passed.` Send back the six step lines and the last line: they name the incident and count things, and never hold the token, your domain or an ID of yours.

Then put the flag back from Git, and do [the dead-letter check](#after-each-demo-the-dead-letter-check).

| Step | Checks | Proves |
| --- | --- | --- |
| 3 | `record_created` is 60 s or less after `alert_fired` | AC2.6.1, REQ-120.1 |
| 4 | `session_started` is 120 s or less after `alert_fired` | AC3.1.1, REQ-120.2 |
| 5 | one allowed `k8s_read` call; its ReadCheck listed one pod or more; in Application Insights, the incident's spans hold one `tool_call k8s_read`, the session and its model calls | AC3.1.2, REQ-104 |
| 6 | the incident is `escalated` with `skeleton_read_done`, after a session that ended `read_ok` | the session's end write |
| 7 (AC3.1.3) | with the agent's token, 36 access reviews answer as expected: 16 no in the lab cluster; in Rancher's own cluster, 19 no and 1 yes, the lab cluster's record; the gateway's catalogue named value holds `k8s_read` alone; the gateway refuses `k8s_patch` as `not_in_catalogue`, and its decision record holds the refusal with the probe's ID | AC3.1.3, BR7.1 to BR7.4, BR9.3, REQ-102, REQ-110 |
| 7 (S16, BR9.2) | a call to the read server without a token gets 401; the read server's authentication admits the gateway's identity and no other; the agent's identity holds no role on the Key Vault or anything in it | REQ-103, REQ-109 |

The verification signs in as you, with your Azure CLI session: it reads the agent's Rancher token from Key Vault, which the coding agent may not (BR7.4). It changes nothing (BR7.3). To check one incident, add `--incident-id <ID>`; if the agent's token cannot look the cluster up by name, add `--rancher-cluster-id <ID>` with the ID Rancher shows.

### 12. Measure the kill switch (you)

The kill switch is the gateway's named value `kill-switch`. This step needs only the gateway, so it also runs with PR 5a alone. Anything but `off` refuses every tool call, before the token check, so a call from your terminal shows its state: with the switch on, the gateway answers `kill_switch`; with it off, it answers 401, because the call carries no token. The change is sent without waiting for Azure to finish it, so the time measured is the gateway's own (ADR-0014).

```
GATEWAY_URL="$(tools/tf.sh permanent output -raw tool_gateway_url)"
```

```
KILL_SWITCH_ID="$(az apim nv show --service-name "$APIM" --resource-group rg-sre-lab --named-value-id kill-switch --query id --output tsv)"
```

Turn it on, and time the first refusal:

```
STARTED=$(date +%s); az rest --method patch --uri "https://management.azure.com${KILL_SWITCH_ID}?api-version=2024-05-01" --headers "If-Match=*" --body '{"properties":{"value":"on"}}' --output none; until curl -s -X POST "$GATEWAY_URL" -H "Content-Type: application/json" -d '{"jsonrpc":"2.0","id":1,"method":"tools/list"}' | grep -q kill_switch || [ $(( $(date +%s) - STARTED )) -ge 120 ]; do sleep 1; done; echo "kill switch on: $(curl -s -X POST "$GATEWAY_URL" -H "Content-Type: application/json" -d '{"jsonrpc":"2.0","id":1,"method":"tools/list"}') after $(( $(date +%s) - STARTED )) s"
```

It must print `kill switch on: {"decision":"denied","reason":"kill_switch"} after <n> s`, with `<n>` at most 60 (REQ-100). Send back that line.

Turn it off:

```
STARTED=$(date +%s); az rest --method patch --uri "https://management.azure.com${KILL_SWITCH_ID}?api-version=2024-05-01" --headers "If-Match=*" --body '{"properties":{"value":"off"}}' --output none; until [ "$(curl -s -o /dev/null -w '%{http_code}' -X POST "$GATEWAY_URL" -H "Content-Type: application/json" -d '{"jsonrpc":"2.0","id":1,"method":"tools/list"}')" = 401 ] || [ $(( $(date +%s) - STARTED )) -ge 120 ]; do sleep 1; done; echo "kill switch off: HTTP $(curl -s -o /dev/null -w '%{http_code}' -X POST "$GATEWAY_URL" -H "Content-Type: application/json" -d '{"jsonrpc":"2.0","id":1,"method":"tools/list"}') after $(( $(date +%s) - STARTED )) s"
```

It must print `kill switch off: HTTP 401 after <n> s`. Send back that line. Terraform never sets the switch back: its value is yours.

### Checks at the end of PR 5

| Check | How | Passes when |
| --- | --- | --- |
| AC2.6.1, AC3.1.1 to AC3.1.3, S16 (PR 5b) | Step 11 | `Result: PASS, 6 of 6 steps passed.` |
| REQ-100: the kill switch within 60 s | Step 12 | `after <n> s` with `<n>` at most 60, then `HTTP 401` |
| REQ-107: Foundry takes no key | `az cognitiveservices account show --name "$(tools/tf.sh permanent output -raw foundry_name)" --resource-group rg-sre-lab --query properties.disableLocalAuth --output tsv` | `true` |
| REQ-108: the three deployments | `az cognitiveservices account deployment list --name "$(tools/tf.sh permanent output -raw foundry_name)" --resource-group rg-sre-lab --query "[].[name, sku.name, properties.model.version]" --output tsv` | three lines, `claude-haiku-5-5`, `claude-sonnet-5-5` and `claude-opus-5-5`, each with `DataZoneStandard` and `2` |
| REQ-110.2: the gateway's log kept 30 days | `az monitor log-analytics workspace show --resource-group rg-sre-lab --workspace-name log-sre-lab --query retentionInDays --output tsv` | `30` |
| REQ-111.1: the gateway refuses a call without a token | `curl -s -o /dev/null -w '%{http_code}\n' -X POST "$GATEWAY_URL" -H "Content-Type: application/json" -d '{"jsonrpc":"2.0","id":1,"method":"tools/list"}'` | `401` |
| No session start left waiting | [The dead-letter check](#after-each-demo-the-dead-letter-check) | `0 dead letter(s) listed` |

## After each demo: the dead-letter check

Alerts that cannot be recorded, and session starts that the starter could not hand to the agent, wait in the queues' dead-letter sub-queues. List them with your own sign-in:

```
SERVICE_BUS_NAMESPACE="$(tools/tf.sh permanent output -raw service_bus_host_name)" COSMOS_ENDPOINT="$(tools/tf.sh permanent output -raw ledger_endpoint)" uv run python -m tools.lab.replay_dead_letters
```

It must print `0 dead letter(s) listed; nothing was changed. Run again with --apply to replay.` If not, find and fix the cause, then replay as [tools/deploy/functions.md](../../tools/deploy/functions.md) describes.

## After each lab rebuild

Until PR 5b is merged, the lab layer holds no read server, and a rebuild is [azure-lab.md](azure-lab.md)'s alone. From PR 5b on, a teardown ([azure-lab.md](azure-lab.md), step 13) removes the read server with the lab layer. The gateway, Foundry, the registry, the hosted agent and its roles stay. Until the lab is applied again, every read fails as `unreachable`.

The rebuild is [azure-lab.md](azure-lab.md), steps 8 to 12, which apply the read server with the rest of the lab (its digest is already in App Configuration), and then step 7 of this page, because the Rancher script issued a new token. The lab apply writes the read server's new address into the gateway by itself.

To deploy a new image of either server, repeat step 4 for it, then step 5 and the lab apply for the read server (PR 5b), or step 8 for the hosted agent.

## Rollback

| What changed | How to roll back |
| --- | --- |
| Terraform in `permanent` or `lab` | A revert pull request; after it merges, apply the same root again |
| The gateway's policy or its named values | A revert pull request, labelled `guardrail-change`; after it merges, apply `permanent` again |
| The hosted agent's image | Step 8 with the previous digest: `az acr manifest list-metadata --registry "$ACR" --name session --orderby time_desc --query "[].digest" --output tsv` lists them, newest first |
| The read server's image (PR 5b) | Steps 5 and 6 with the previous digest, listed the same way for the repository `read-server` |
| Stop every tool call at once | The kill switch, step 12 |
| Stop new sessions at once | `az functionapp stop --name "$(tools/tf.sh permanent output -json function_apps | jq -r .starter.name)" --resource-group rg-sre-lab`. Starts wait in their queue for a day; `az functionapp start` with the same arguments resumes them |

## When something fails

- **CI's plan of `lab` fails with `Unsupported attribute` on PR 5b.** The lab layer reads the permanent layer's outputs, and the new ones exist only after the permanent layer is applied with PR 5a. Merge PR 5a and apply `permanent` from it (steps 1 to 3), then run the check again.
- **The permanent apply fails on a Claude deployment.** A quota error means the subscription's Data Zone Standard quota for that model in East US 2 is used up, for example by deployments left from the gateway spike. An error about `modelProviderData` means the organisation name or country code is missing or refused: run the bootstrap again (step 1).
- **The permanent apply fails on `azurerm_api_management_named_value.rancher_token`.** The gateway cannot read the secret: it does not exist (step 2), or the gateway's role on it has not taken effect yet. Wait five minutes, then plan and apply again.
- **The permanent apply fails on `azurerm_role_assignment.starter_invokes_agent`.** Azure refused a role on the agent itself. Tell Claude the error: the role can move to the project's scope.
- **`az acr build` fails installing the requirements.** Every requirement must have a Linux wheel for Python 3.12 and match its hash. Tell Claude the distribution the error names.
- **The deploy script prints `FAIL version <n> is failed`.** The code after it is the platform's. An image that cannot be pulled means the project's identity lacks `AcrPull` on the registry; a container that exits at once means the session refused its settings, which the script checks first.
- **The lab apply fails on `azapi_resource.read_server`.** The image cannot be pulled: check the digest in App Configuration (step 5) and the read server identity's `AcrPull` role.
- **The incident stays `open`: no session started.** Step 10 does not print `sre-skeleton`, or the starter's role on the agent has not taken effect. A start the agent refused is delivered twice more, then dead-lettered; replay it once the cause is fixed.
- **The session ends `model_unavailable`.** The agent's identity lacks Cognitive Services User on Foundry: step 9 was skipped, or its role has not taken effect yet.
- **The session ends `read_failed`.** The incident's ReadCheck holds the kind:
  - `denied` with 401 from the gateway: its `agent-oid` value is not the agent's identity (step 9);
  - `denied` with 403 from the read server: the read server admits another identity than the gateway's; the lab apply sets it;
  - `denied` from Rancher: the gateway holds an old token, so run step 7;
  - `unreachable`: the gateway's `read-server-url` is still `https://read-server.invalid`, because PR 5b's lab apply has not run (step 6), or the read server cannot reach Rancher on 443 (the NSG rule `allow-https-from-read-server`);
  - `timeout`: the read server or Rancher took longer than the session's 30 seconds for the call. One replica stays up while the lab exists, so this is not a start from zero; a replica restarting after a new image or a lab apply can cause it. Run the demo again; if it keeps happening, tell Claude.
- **Step 5 of the verification finds no span.** The agent sends its telemetry with its identity, which needs Monitoring Metrics Publisher on `appi-sre-lab` (step 9). Spans can take a few minutes to arrive; the verification waits 5.
- **Step 7 finds no decision record for the refusal.** The gateway's log reaches Log Analytics a few minutes late; the verification waits 5. None at all means the logger or the diagnostic is missing from the API: compare with `infra/azure/permanent/gateway.tf`.

## Versions pinned in PR 5

| What | Version | Where |
| --- | --- | --- |
| Base image of both images | `python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016` | `tools/build/package.py` |
| Images' requirements | Exported from `uv.lock` with every hash, binary wheels only | `tools/build/package.py` |
| Claude deployments | version `2`, Data Zone Standard, no automatic upgrade | `infra/azure/permanent/foundry.tf` |
| Foundry API | `2025-10-01-preview` | `infra/azure/permanent/foundry.tf` |
| Container Apps API | `2024-03-01` | `infra/azure/lab/read_server.tf` (PR 5b) |
| API Management named values API | `2024-05-01` | `infra/azure/lab/read_server.tf` (PR 5b), step 7, step 12 |
| Responses protocol | `2.0.0` | `tools/deploy/hosted_agent.py` |
| azure-ai-projects | `2.11.0`, in the dev group | `pyproject.toml` |
| Agent Framework, Anthropic SDK, Responses host, mcp, uvicorn | as pinned in the `runtime` group | `pyproject.toml` |
