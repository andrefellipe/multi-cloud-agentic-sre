# ADR-0013: Move the system to Azure, with Claude on Microsoft Foundry and Microsoft Agent Framework

- Status: Accepted
- Date: 2026-12-01
- Requirements: REQ-020 to REQ-026, REQ-030, REQ-033, REQ-034, REQ-050, REQ-100 to REQ-106, REQ-130 to REQ-132, REQ-152, REQ-160; assumption A3; the stack constraint
- Supersedes: ADR-0009

## Context

ADR-0009 chose to wait for AWS to lift the account's Bedrock block. That wait ended without access, and so did the next option:

- **2026-11-21: AWS declined.** AWS Support declined Bedrock model access for the account and closed the case. It gave no date.
  - The same day, Claude Platform on AWS failed at sign-up with "AWS account registration is incomplete or revoked".
- **2026-11-21: the Anthropic API, chosen and then dropped.** You first chose to call Claude through the Anthropic API. That is ADR-0012, in PR #36. Later that day you stopped the project instead, in your words: "Without AWS helping and Amazon Bedrock it is not worth to have workarounds."
  - PR #36 and PR #35 (ADR-0010) were closed unmerged.
  - The repository was made private and archived.
  - You tore the AWS environment down.
- **2026-11-23: Azure.** You asked whether Microsoft Foundry and Azure could take Bedrock's place. Then you decided: "Change everything to Azure and let EKS be a cluster managed by Rancher on Azure."
- **The test.** `docs/evidence/azure-model-test/result.md` holds the checks; `tools/spikes/azure-model-test/` holds the scripts.
  - 2026-11-23: the subscription had zero Claude quota.
  - 2026-11-24: Microsoft denied the quota request.
  - 2026-12-01: quota was present, for reasons unknown.
  - The same day, the test passed:
    - Haiku 5.5, Sonnet 5.5 and Opus 5.5 each answered, hosted on Azure in the US data zone.
    - Haiku also answered with an Entra ID token, both from `curl` and from the Python `AnthropicFoundry` client.
    - Microsoft Agent Framework ran a tool call through Haiku.

## Decision

Everything except the one EKS cluster moves to Azure. You decided this on 2026-11-23, and the test of 2026-12-01 confirmed that the models can be called.

- **Topology flips.**
  - Before, everything ran on AWS except one AKS cluster.
  - Now everything runs on Azure, and AWS holds only the EKS cluster and its VPC in `us-east-1`.
  - Rancher runs on an Azure VM and manages both AKS and the imported EKS cluster. Fleet still deploys from `platform/` by the `cloud=azure` and `cloud=aws` labels.
- **Models: Claude on Microsoft Foundry.**
  - **Region and offering:** East US 2, `DataZoneStandard` (pool US), version `2`, which is hosted on Azure.
  - **Tiers:** Haiku 5.5 for the small tier, Sonnet 5.5 for the large tier, and Opus 5.5 for the Reviewer.
    - Haiku 4.5, the plan's small tier, is hosted on Azure only as `GlobalStandard`, which can process outside the US. So Haiku 5.5 takes its place.
    - Sonnet 4.6 and Opus 4.6 are not hosted on Azure.
  - **Model IDs** stay in configuration (REQ-106).
- **Agent framework: Microsoft Agent Framework** (`agent-framework-anthropic`), in place of Strands Agents.
- **Authentication: Entra ID through managed identities.**
  - The agents reach the models without a key.
  - Production Foundry resources turn local (key) authentication off.
  - Secrets that remain, such as the Rancher token, the GitHub App key and the Slack webhook, go to Key Vault (REQ-103).
- **Infrastructure as code: Terraform, under `infra/azure`.**
  - It uses `azurerm`, plus `azapi` for the Foundry resource, its project and the Claude deployments. `azurerm` can't yet send the `modelProviderData` that every Claude deployment needs (terraform-provider-azurerm issue 31140), and the deployments use the `2025-10-01-preview` API.
  - `modelProviderData` carries your billing name and country, so it comes from a Terraform variable set outside Git.
  - `infra/aws` shrinks to the EKS cluster, its VPC, and the read-only CI role.
- **Platform services: proposed equivalents.** The requirements stage confirms them, and spikes test those marked:

| AWS today | Azure | Requirements |
|---|---|---|
| AgentCore Runtime | Azure Container Apps running the Agent Framework agents (Foundry's hosted agents to be compared) | REQ-034 |
| AgentCore Gateway and Policy, kill switch | Azure API Management in front of the MCP tools. **Spike:** per-tool deny, and denial within 60 s. | REQ-050, REQ-100, REQ-102, REQ-111 |
| AgentCore Identity, Secrets Manager | Managed identities, Key Vault | REQ-103 |
| AgentCore Observability | Application Insights with OpenTelemetry | REQ-104, REQ-105 |
| Managed Prometheus, CloudWatch, Grafana | Azure Monitor managed Prometheus, Log Analytics, Azure Managed Grafana. **Spike:** the EKS collector sending to Azure without keys, the reverse of ADR-0003. | REQ-024 |
| SNS, Lambda, DynamoDB, SQS dead-letter queue | Alert action group, Azure Functions, Cosmos DB, Service Bus dead-letter queue | REQ-030 to REQ-033, REQ-140, REQ-141 |
| AWS Budget | Azure Cost Management budget, plus an AWS budget for what stays there | REQ-130, REQ-131 |
| GitHub OIDC to IAM | GitHub OIDC to an Entra federated credential, and to the read-only IAM role for EKS | REQ-152 |

- **Records.**
  - This ADR changes the stack constraint and assumption A3. A3 now reads "Claude on Microsoft Foundry, hosted on Azure".
  - The AI-DLC workflow reopens at requirements analysis, so the requirements that name AWS services are rewritten and approved before any design or code changes.
  - `docs/plan.md`, `README.md` and `CLAUDE.md` change in a later docs PR.

## Options considered

- **A. Move everything to Azure, keeping one EKS cluster.** Chosen.
  - The models are reachable today.
  - Model calls stay inside Azure and the US data zone.
  - One cloud holds the agents, their identity and their telemetry.
- **B. Only the model on Foundry; everything else stays on AWS.** Rejected. Every model call would cross clouds, and the AWS account itself is in doubt after the Bedrock and Claude Platform refusals.
- **C. The Anthropic API (ADR-0012).** You chose it on 2026-11-21, then withdrew it the same day as a workaround not worth having. It remains the only route with no cloud gate.
- **D. Keep waiting for Bedrock (ADR-0009).** Rejected. AWS gave no date.
- **E. Foundry with `GlobalStandard`, or hosted on Anthropic's infrastructure.** Rejected. `GlobalStandard` can process outside the US, and Anthropic's hosting sends traffic outside Azure. Either one would also give the older models: Haiku 4.5, and Sonnet and Opus 4.6.

## Consequences

- **The model blocker is gone.** The skeleton's two owed steps, and every Phase 2 agent, can now run against a real model.
- **Rework.**
  - The u1 skeleton was built and verified on AWS, and is rebuilt on Azure.
  - The u2 guardrails are mostly cloud-neutral, but their AWS CLI deny rules need `az` counterparts.
  - Phase 0's Spike A (the Rancher MCP server through AgentCore Gateway) is repeated with API Management.
  - ADR-0002, ADR-0003, ADR-0005 and ADR-0007 are reviewed. The ones that no longer hold are superseded in their own PRs.
- **ADR-0010** (PR #35, closed) approved the AWS skeleton with its model steps owed. It is not reopened: the skeleton is rebuilt and approved on Azure.
- **The gates move.** The Phase 1 gate of 2026-12-13 does not hold. Delivery planning sets new dates after requirements are approved.
- **Costs.**
  - The model is billed per token through Azure Marketplace, at Anthropic's prices for the 5.5 models. The per-incident estimate (REQ-132) uses those prices.
  - The cost envelope of ADR-0005 is redrawn across the Azure and AWS budgets.
- **What the project gives up:**
  - the "Claude on Bedrock with AgentCore" stack;
  - the AWS work already proven;
  - one framework it had tested, Strands.
- **To watch.**
  - **Quota.** It is per subscription, and it is small for Haiku in the US data zone: 27,000 tokens a minute. It appeared without explanation, so check it before every gate run.
  - **Preview releases.** Microsoft Agent Framework's Anthropic package is a prerelease, and the deployment API is a preview version. Pin both by exact version (REQ-112).
  - **Phase 3's Claude Code GitHub Action.** It is planned on Bedrock through OIDC, and needs another route. Claude Code supports Foundry, but the Action's support is unverified.

## AI involvement

Claude did the following:
- researched whether Foundry and Azure could replace Bedrock, including subscription eligibility, quota, hosting options, and the Agent Framework's Anthropic client;
- wrote the test scripts;
- found and worked around the stable API dropping `modelProviderData`;
- interpreted the quota results.

It recommended moving the whole platform rather than only the model. You chose the topology: everything on Azure, with EKS as the one AWS cluster. You also chose Microsoft Agent Framework, and you ran every command. Claude wrote this record.
