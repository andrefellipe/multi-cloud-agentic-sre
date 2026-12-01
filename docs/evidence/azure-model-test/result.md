# Azure model test evidence (2026-11-23 to 2026-12-01)

**Question:** can this project's Azure subscription call Claude through Microsoft Foundry, with the agents' framework and authentication? It asks for:
- Haiku, Sonnet and Opus;
- hosted on Azure, with processing kept in the US;
- a keyless call;
- a tool call through Microsoft Agent Framework.

## Setup

You ran it from your own terminal with the scripts in `tools/spikes/azure-model-test/`:
- Resource group `sre-lab-foundry-test` in East US 2.
- A Foundry resource with kind `AIServices` and SKU `S0`, a random-suffixed name, and the project `sre-lab-proj`.
- Model deployments with SKU `DataZoneStandard` (pool US), version `2` (hosted on Azure), and a capacity of 10, meaning 10,000 tokens a minute.

## Checks

| Date | Check | Result |
|---|---|---|
| 2026-11-23 | Azure CLI | 2.92.0 |
| 2026-11-23 | Subscription | `Enabled`; quota ID and spending limit read `None` |
| 2026-11-23 | The three resource providers | All `Registered` |
| 2026-11-23 | Resource group and Foundry resource | Both `Succeeded` |
| 2026-11-23 | Deployable Claude models | 24 entries. Haiku 5.5, Sonnet 5.5, Opus 5.5, Sonnet 5 and Opus 5 and 4.8 each have version `2` with `DataZoneStandard`. Haiku 4.5 is `GlobalStandard` only. |
| 2026-11-23 | Claude quota in East US 2 | Every model and offering had a limit of `0` |
| 2026-11-23 | First deploy, with API `2025-09-01` | Refused: `InvalidModelProviderData`, "ModelProviderData is required for Anthropic model deployments but was not provided", although the request carried it |
| 2026-11-23 | Deploy with API `2025-10-01-preview` | Refused: `InsufficientQuota`, "0 / 0 quota units" for Haiku 5.5, in both `DataZoneStandard` and `GlobalStandard` |
| 2026-11-24 | Quota request on Microsoft's form, one per model | Denied |
| 2026-12-01 | Claude quota in East US 2, rechecked | Tokens a minute, in thousands, for `DataZoneStandard` (`.Azure`): Haiku 5.5 27, Sonnet 5.5 80, Opus 5.5 40. `GlobalStandard` (both hostings): Haiku 5.5 80, Sonnet 5.5 80, Opus 5.5 40. It is not known what changed. |
| 2026-12-01 | Deploy `claude-haiku-5-5`, then Sonnet 5.5, then Opus 5.5 | Each accepted, and each `Succeeded` within minutes |
| 2026-12-01 | Haiku 5.5, API key | `HTTP 200`; `end_turn`, 18 tokens in, 4 out |
| 2026-12-01 | Haiku 5.5, your Entra token | `HTTP 200`; `end_turn`, 18 tokens in, 4 out |
| 2026-12-01 | Haiku 5.5, Python `AnthropicFoundry` with an Entra token | `SDK-ENTRA OK claude-haiku-5-5 end_turn 18 4` |
| 2026-12-01 | Haiku 5.5, Microsoft Agent Framework (`agent-framework-anthropic`, prerelease) with one tool | `MAF tool calls: ['otel-demo']`; answer: "There are 7 pods running in the `otel-demo` namespace." |
| 2026-12-01 | Sonnet 5.5, API key | `HTTP 200`; `end_turn`, 18 tokens in, 4 out |
| 2026-12-01 | Opus 5.5, API key | `HTTP 200`; `end_turn`, 18 tokens in, 4 out |

This record leaves out the subscription ID, the Foundry resource's name suffix, and the billing name and country that the deployments carry.

## State afterwards

The resource group, the Foundry resource, the project and the three deployments stay in place. They bill per token only, so they cost nothing while idle. The teardown is in `tools/spikes/azure-model-test/README.md`.
