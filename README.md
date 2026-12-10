# Multi-Cloud Agentic SRE

An open, evaluated SRE agent system on Azure. It investigates incidents across Azure AKS and Amazon EKS through Rancher, proposes every fix as a pull request that a human merges, and then verifies that the fix worked.

The system first targeted AWS (Amazon Bedrock AgentCore and Strands Agents). AWS declined Bedrock model access for the account, so the system moved to Azure on 2026-12-01: see [ADR-0013](docs/adr/0013-move-to-azure-with-claude-on-foundry.md).

## Architecture

Alerts flow in read-only. Fixes leave only as pull requests that a human merges.

```mermaid
flowchart LR
    subgraph clusters["Clusters managed by Rancher"]
        AKS["Azure AKS<br/>demo app"]
        EKS["Amazon EKS<br/>joins in Phase 5"]
    end
    subgraph azure["Azure"]
        MON["Azure Monitor<br/>managed Prometheus, alert rules"]
        FUNC["Azure Functions<br/>intake, starter, sweep, notifier"]
        SB[("Service Bus<br/>queues, dead-letter")]
        COSMOS[("Cosmos DB<br/>incident ledger")]
        AGENT["Foundry hosted agent<br/>Microsoft Agent Framework"]
        CLAUDE["Claude on Microsoft Foundry"]
        APIM["API Management<br/>tool gateway, kill switch"]
        READ["Kubernetes read server"]
        RANCHER["Rancher and Fleet<br/>on an Azure VM"]
    end
    GIT["GitHub<br/>platform/ on main"]
    HUMAN(["Human<br/>only merger"])
    SLACK["Slack"]

    AKS -- metrics --> MON
    MON -- alert --> FUNC
    FUNC --> SB
    FUNC --> COSMOS
    FUNC -- starts session --> AGENT
    FUNC -- notice --> SLACK
    AGENT -- keyless, Entra ID --> CLAUDE
    AGENT -- tool calls --> APIM
    APIM -- read-only --> READ
    READ --> RANCHER
    RANCHER --> AKS
    RANCHER --> EKS
    AGENT -. "fix as a pull request (Phase 3)" .-> GIT
    HUMAN -- merges --> GIT
    GIT -- Fleet sync --> RANCHER
```

The same flow in words:

1. **Detect.** Azure Monitor's managed Prometheus scrapes the clusters. An alert rule fires and calls the intake with an Entra-signed webhook.
2. **Record.** Azure Functions put the alert on a Service Bus queue, deduplicate it, and write an incident to the Cosmos DB ledger. Failed messages go to a dead-letter queue, and a notifier posts to Slack.
3. **Investigate.** A starter function opens an agent session: a Microsoft Foundry hosted agent built with Microsoft Agent Framework. It calls Claude on Microsoft Foundry with a managed identity, so no model key exists.
4. **Read through one gate.** Every tool call passes through Azure API Management. The gateway allows only the tools in its catalogue, holds the tool credentials, and carries a kill switch that denies every tool call within 60 seconds ([ADR-0014](docs/adr/0014-tool-gateway-choice.md)). Behind it, a read-only Kubernetes server reaches the clusters through Rancher.
5. **Fix by pull request.** The agent has no write access to any cluster or cloud. It proposes a fix as a pull request against `platform/`, a human merges it, and Fleet syncs the clusters from `main`.
6. **Verify.** After the merge, the agent checks that the service recovered and records the result.

Where each part runs:

| Part | Service |
| --- | --- |
| Models | Claude Haiku 5.5, Sonnet 5.5 and Opus 5.5 on Microsoft Foundry, East US 2, hosted on Azure in the US data zone |
| Agents | Microsoft Agent Framework, in Foundry hosted agents |
| Tool gateway | Azure API Management, Consumption tier |
| Alert intake | Azure Functions, Service Bus, Cosmos DB |
| Clusters | Azure AKS, plus one Amazon EKS cluster in `us-east-1`; both managed by Rancher on an Azure VM, deployed by Fleet |
| Telemetry | OpenTelemetry, Azure Monitor managed Prometheus, Application Insights, Azure Managed Grafana |
| Identity and secrets | Microsoft Entra ID managed identities, Key Vault |
| Infrastructure as code | Terraform (`azurerm`, `azapi`, `azuread`), applied by a human from a reviewed plan |

AWS keeps only the EKS cluster, its VPC and a read-only CI role.

## Status

Current phase: **1, Foundation on Azure**. Phase 0 closed on 2026-11-14.

The walking skeleton (one alert becomes an incident record, an agent session opens, the agent makes one read through Rancher) runs end to end on Azure. It was first built on AWS in November 2026, where every step passed except the two that call the model, which AWS then declined to provide ([ADR-0013](docs/adr/0013-move-to-azure-with-claude-on-foundry.md)). The Azure rebuild passed its verification on the live lab on 2026-12-09: the incident record was written 20.5 s after the alert fired, the agent called Claude with its managed identity and read 25 pods through the tool gateway and Rancher, and all 36 access reviews passed. The skeleton was signed off the same day.

The rebuild on Azure, step by step:

| Step | What it delivers | State on 2026-12-09 |
| --- | --- | --- |
| 0 | Tool gateway spike and the gateway decision ([ADR-0014](docs/adr/0014-tool-gateway-choice.md)) | Merged (#39), [evidence](docs/evidence/gateway-spike/) |
| 1 | Python stack and CI moved to Azure, keyless plan identity | Merged (#42) |
| 2 | The lab: network, AKS, Rancher on a VM, DNS, Key Vault | Merged (#43 to #45), applied |
| 3 | The demo, its telemetry and the alert rule | Merged (#48, #49), applied; traces, metrics and the dashboard checked on the live lab |
| 4 | Alert intake and the incident ledger | Merged (#63 to #65), applied and deployed |
| 5 | Keyless agent session and the first read through Rancher | Merged (#67 to #74), applied and deployed; verified end to end on the live lab |
| 6 | Removal of the AWS build, and the pipeline's logs and metrics sent to Application Insights ([ADR-0024](docs/adr/0024-pipeline-logs-and-metrics-through-opentelemetry-in-each-process.md)) | Merged (#62, #75 to #78), applied and deployed; verified again on the live lab |

The code under `agents/` is the Azure version. What is left of AWS is the DNS delegation in `infra/aws/dns`. Next is the coding agent's guardrails, the second unit of work.

A review of the whole repository on 2026-12-03 led to a run of hardening pull requests before step 4; [ADR-0018](docs/adr/0018-harden-the-repository-before-pr-4.md) lists what it found and what is still owed.

Since the move, the phase gates have no fixed dates: each gate is held when its work is done. [docs/plan.md](docs/plan.md) and the diagrams in `docs/diagrams/` still describe the AWS design; where they and this README differ, this README and the ADRs are current.

| Phase | Goal |
| --- | --- |
| 0. Inception and spikes | Requirements approved; Rancher tool access and cross-cloud identity proven |
| 1. Foundation on Azure | AKS, Rancher + Fleet, telemetry, first alert, one agent read through the gateway |
| 2. Agent prototype, read-only | Correct root cause on 3 AKS scenarios |
| 3. Closed-loop remediation | Fix by PR, human merge, verified recovery |
| 4. Evaluation harness | Baseline scorecard v0 in CI |
| 5. Multi-cloud | EKS joined; all 15 scenarios; gray failures handled |
| 6. Multi-agent, memory, governance | Full agent graph; OWASP agentic controls |
| 7. Console, benchmark, release | v1.0 with its evidence pack |

## How it's built

The project follows the AI-Driven Development Lifecycle (AI-DLC), run with [awslabs/aidlc-workflows](https://github.com/awslabs/aidlc-workflows) in Claude Code. Every step leaves evidence:

- AI-DLC records (requirements, designs, approvals, audit trail) in `aidlc/`; [aidlc/README.md](aidlc/README.md) explains how to read them
- Architecture decisions in `docs/adr/`, listed with their current status in [docs/adr/README.md](docs/adr/README.md)
- Guardrail logs, rulesets, telemetry, spike results and reports in `docs/evidence/`
- An "AI involvement" section in every pull request, checked by CI

The coding agent works under the same rule as the SRE agent: it plans and proposes, and a human merges and applies. It works with read-only cloud credentials; a [command guard hook](tools/claude-hooks/README.md) stops the ordinary forms of a forbidden command as a second line behind that.

## Repository map

| Path | Contents |
| --- | --- |
| `infra/` | Terraform: `infra/azure` for the system; `infra/aws` holds the DNS delegation today and will hold the EKS cluster |
| `platform/` | Fleet bundles: demo app, flag settings, collectors (agent PRs land here) |
| `agents/` | Agents, prompts, tools, and the alert intake functions |
| `evals/` | Scenarios, replays, evaluators, scorecards |
| `console/` | React/Vite approval console |
| `aidlc/` | AI-DLC records, created by aidlc-workflows |
| `docs/` | Plan, ADRs, runbooks, diagrams, evidence |
| `tools/` | Claude Code guardrail hooks, CI checks, lab scripts, spikes |

## Getting started

[docs/runbooks/phase-0.md](docs/runbooks/phase-0.md) sets up the repository and its guardrails. [docs/runbooks/azure-lab.md](docs/runbooks/azure-lab.md) builds, checks and tears down the Azure lab. [docs/runbooks/u2-coding-agent-guardrails.md](docs/runbooks/u2-coding-agent-guardrails.md) sets up the coding agent's own read-only Azure identity. [docs/runbooks/phase-1-skeleton.md](docs/runbooks/phase-1-skeleton.md) is the AWS runbook and can no longer be run.

To run the checks a pull request is held to (needs [uv](https://docs.astral.sh/uv/)):

```bash
uv sync
make check
```

`make help` lists the other targets.

## Licence and security

The code is under the [Apache License 2.0](LICENSE). The AI-DLC framework files under `.claude/` come from [awslabs/aidlc-workflows](https://github.com/awslabs/aidlc-workflows) and keep their own licence. To report a vulnerability, see [SECURITY.md](SECURITY.md).

This is a solo project: issues are welcome, and pull requests are not expected.
