# External Dependency Map

These are the things outside the build that a Bolt needs before it can finish. A **Bolt** is one build pass over a piece of the work that ends in something that runs, and the Bolts are listed in `bolt-plan.md`. You confirmed that none of these exist yet (`delivery-planning-questions.md` Q5). Each row says which Bolt it blocks.

| # | Dependency | Owner | Lead time (estimate) | Blocks | If it slips |
|---|---|---|---|---|---|
| D1 | A read-only Azure identity for Claude Code, in its own Azure CLI configuration folder (interim US1.4) | You | Under 1 hour | B1 start | Do not start B1; this is the Q1 safety condition |
| D2 | Slack workspace and an incoming webhook, with its URL stored in Azure Key Vault (ADR-006) | You | Under 1 hour | B1 PR 3 (dead-letter notice) | Leave the dead-letter queue visible in Azure Monitor only; the Slack post follows when it exists |
| D3 | Claude quota on Microsoft Foundry for Haiku 5.5, Sonnet 5.5 and Opus 5.5 (Data Zone Standard, East US 2). **Present since 2026-12-01** (model test in `docs/evidence/azure-model-test/result.md`); recheck before B1 PR 4 and before each gate | You | Done; recheck in minutes | B1 PR 4 (session start), B5 | No model: stop agent work and record an ADR (requirements risk R11) |
| D4 | The tool gateway spike (B1 PR 0): a product that passes contract C9's go/no-go criteria, with `rancher-ai-mcp` or the generic Kubernetes MCP behind it, recorded in an ADR | You with the coding agent (spike) | About 1 to 2 days | B1 PR 4 (`k8s_read` target) | Follow C9's fallback: Container Apps for the agents, then the next gateway product, then stop and revisit REQ-100 and REQ-109 |
| D5 | The SRE agent's GitHub App: created, installed on this repository, contents and pull-request permissions only, not able to merge under the `main` ruleset; key held in Azure Key Vault, readable only by the gateway | You | Under 1 hour | B6 | B6 builds and tests in replay; live PRs wait |
| D6 | A separate GitHub identity for the coding agent, distinct from yours, so CI can tell your `guardrail-change` label from the agent's (open question on contract C11) | You | Under 1 hour | B2 (label check) | The label check can only verify the label's presence, not who added it; accepted risk until resolved |
| D7 | GitHub webhook secret for merge and close events, stored in Azure Key Vault | You | Minutes | B7 | B7 waits |
| D8 | Azure budget alert email confirmed | You | Minutes | B3 | Budget exists but alerts are unseen |
| D9 | The Anthropic Marketplace fields (billing name and country) for each Claude deployment, set as a local Terraform variable outside Git | You | Minutes | B1 PR 4 | The Claude deployments cannot be created |

D1, D2, D4 and D9 gate the walking skeleton; D3 is in place but must be rechecked. D5 to D8 can wait until their Bolt. Revised 2026-12-01 for repository ADR-0013 (move to Azure).
