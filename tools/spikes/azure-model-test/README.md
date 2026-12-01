# Azure model test scripts

These scripts check that Claude can be called through Microsoft Foundry from this project's Azure subscription. They check four things:
- deployment;
- an API-key call;
- a keyless call with Entra ID;
- one tool call through Microsoft Agent Framework.

The test passed on 2026-12-01. ADR-0013 records the decision it supports, and `docs/evidence/azure-model-test/result.md` records the checks. These are the scripts that ran, kept so the test can be repeated. Nothing here runs on its own.

## Who runs what

- **You run every write.** The commands that create, deploy or delete run in your own terminal, signed in with `az login`. Claude does not use credentials that can write.
- **Personal values stay local.** Anthropic's Marketplace terms need a billing name and country on every Claude deployment (`modelProviderData`). Both live only in `~/sre-lab-foundry-test/env`, which you write at a prompt, and never in Git.
- **Keys never print.** `call.sh` passes the API key or the Entra token to `curl` on stdin.

## The settings file

`~/sre-lab-foundry-test/env` holds five lines, which every script reads:

| Variable | Value |
|---|---|
| `RG` | `sre-lab-foundry-test` |
| `LOC` | `eastus2` |
| `NAME` | `sre-lab-foundry-` plus 6 random hex characters, since Foundry names are global |
| `CLAUDE_ORG` | The name on the Azure billing account |
| `CLAUDE_CC` | The billing country, as two letters |

## The steps, in order

| Step | What it does | How |
|---|---|---|
| 1 | Registers `Microsoft.CognitiveServices`, `Microsoft.SaaS` and `Microsoft.MarketplaceOrdering` | `az provider register -n <namespace> --wait` |
| 2 | Creates the resource group, a Foundry resource (`AIServices`, `S0`, custom domain, project management on) and the project `sre-lab-proj` | `az group create`; `az cognitiveservices account create`; `az rest --method put` on `.../projects/sre-lab-proj?api-version=2025-10-01-preview` |
| 3 | Lists the deployable Claude models and the subscription's quota for them | `az cognitiveservices account list-models`; `az cognitiveservices usage list -l eastus2` |
| 4 | Deploys one model | `deploy.sh <model> <version> [sku] [capacity]`, for example `deploy.sh claude-haiku-5-5 2 DataZoneStandard 10` |
| 5 | Calls a deployment with 10 output tokens at most, using the API key or Entra ID | `call.sh <model> key` or `call.sh <model> entra` |
| 6 | Calls a deployment from Python with the `AnthropicFoundry` client and an Entra token from the Azure CLI | `uv run --no-project --python 3.12 --with anthropic --with azure-identity python sdk_entra.py <model>` |
| 7 | Runs a one-tool agent in Microsoft Agent Framework | `maf_test.py`, with `ANTHROPIC_FOUNDRY_API_KEY`, `ANTHROPIC_FOUNDRY_RESOURCE` and `ANTHROPIC_CHAT_MODEL` set; `uv run --no-project --python 3.12 --prerelease allow --with agent-framework-anthropic python maf_test.py` |

Step 6 needs your login to hold `Cognitive Services User` on the Foundry resource.

## Things the test found

- **`deploy.sh` uses the `2025-10-01-preview` API.** The stable `2025-09-01` API drops `modelProviderData` without a warning, and the deployment is then refused with `InvalidModelProviderData`. `az cognitiveservices account deployment create` and Terraform's `azurerm_cognitive_deployment` can't send that field either (azure-rest-api-specs issue 43610, terraform-provider-azurerm issue 31140).
- **Version `2` is the Azure-hosted model.** Each 5.x Claude model is listed in two versions. Version `2` is the only one offered as `DataZoneStandard`, and it matches the quota names that end in `.Azure`. Pass the version explicitly.
- **Deployments on one Foundry resource run one after another.** Start the next only when the last one reads `Succeeded`.

## Teardown

Run each command only after the one before it succeeds:

1. `az cognitiveservices account delete -n "$NAME" -g "$RG"`
2. `az cognitiveservices account purge -n "$NAME" -g "$RG" -l "$LOC"`, because Foundry resources are soft-deleted
3. `az group delete -n "$RG" --yes`
4. `rm -rf ~/sre-lab-foundry-test`
