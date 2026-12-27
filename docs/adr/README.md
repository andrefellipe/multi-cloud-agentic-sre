# Architecture decision records

Each significant decision of the project is recorded here, including suggestions the owner rejected. A new record starts from [0000-template.md](0000-template.md).

The system was first designed for AWS and moved to Azure on 2026-12-01 ([ADR-0013](0013-move-to-azure-with-claude-on-foundry.md)). The records from before that date describe the AWS design; their status says what replaced them and which parts still hold.

| ADR | Title | Date | Status |
| --- | --- | --- | --- |
| [0001](0001-adopt-ai-dlc-and-project-plan.md) | Adopt AI-DLC with Claude Code, on the project plan baseline | 2026-11-09 | Accepted |
| [0002](0002-rancher-mcp-through-agentcore-gateway.md) | The agent reads Rancher through rancher-ai-mcp, behind AgentCore Gateway, privately | 2026-11-14 | Superseded by ADR-0013 and ADR-0014; the `sre-agent` read-only identity still holds |
| [0003](0003-aks-collector-federates-to-aws.md) | The AKS collector reaches AWS with its service-account token, through IAM's OIDC federation | 2026-11-14 | Superseded by ADR-0013 |
| [0004](0004-guardrail-hook-fails-closed.md) | The guardrail hook fails closed, and a human installs it | 2026-11-10 | Accepted |
| [0005](0005-lab-cost-envelope-and-access.md) | The lab's cost envelope, and how Rancher is reached | 2026-11-12 | Superseded by ADR-0013; no deploy key for Fleet still holds |
| [0006](0006-demo-flags-and-telemetry-path.md) | The demo's flags in Git, and the path of its telemetry and alerts | 2026-11-12 | Partly superseded by ADR-0013; the flags and the alert rule still hold |
| [0007](0007-read-server-on-the-rancher-host.md) | The Kubernetes read server runs in K3s on the Rancher host, behind its own internal load balancer | 2026-11-14 | Superseded by ADR-0013 and ADR-0014 |
| [0008](0008-agent-gets-its-cluster-records.md) | The agent may get its cluster records in Rancher's own cluster | 2026-11-15 | Accepted, not yet carried to Azure |
| [0009](0009-wait-for-bedrock-access.md) | Wait for AWS to lift the Bedrock block, with no Anthropic API fallback for now | 2026-11-17 | Superseded by ADR-0013 |
| 0010 | Approve the walking skeleton with its two model steps owed | — | Never merged: PR #35 was closed (see ADR-0013) |
| 0011 | Reserved for the coding-agent guardrails unit (u2) | — | Never used: u2's record is ADR-0025 |
| 0012 | Call Claude through the Anthropic API instead of Bedrock | — | Never merged: PR #36 was closed (see ADR-0013) |
| [0013](0013-move-to-azure-with-claude-on-foundry.md) | Move the system to Azure, with Claude on Microsoft Foundry and Microsoft Agent Framework | 2026-12-01 | Accepted |
| [0014](0014-tool-gateway-choice.md) | Choose the agents' tool gateway by spike | 2026-12-02 | Accepted |
| [0015](0015-lab-vm-size-d2s-v4.md) | The lab's machines use Standard_D2s_v4 | 2026-12-03 | Accepted |
| [0016](0016-collector-connection-string-through-the-rancher-script.md) | The Collector's connection string reaches the cluster through the Rancher script | 2026-12-03 | Accepted |
| [0017](0017-demo-telemetry-keeps-30-days.md) | The demo's telemetry keeps 30 days, not 4 | 2026-12-03 | Accepted |
| [0018](0018-harden-the-repository-before-pr-4.md) | Harden the repository before PR 4, and remove the AWS build early | 2026-12-03 | Accepted; point 4 amended by ADR-0019 |
| [0019](0019-remove-the-aws-infrastructure-now-and-the-aws-agents-as-they-are-ported.md) | Remove the AWS infrastructure now, and the AWS agent code as each part is ported | 2026-12-07 | Accepted |
| [0020](0020-let-the-queue-dead-letter-and-space-session-start-retries-in-the-function.md) | Let the queue dead-letter, and space session-start retries in the function | 2026-12-07 | Accepted |
| [0021](0021-pipeline-infrastructure-where-the-build-departs-from-the-design.md) | Pipeline infrastructure: where the build departs from the design | 2026-12-07 | Accepted |
| [0022](0022-read-server-on-container-apps-behind-the-gateway.md) | The read server runs on Container Apps behind the gateway, and reaches Rancher privately | 2026-12-08 | Accepted |
| [0023](0023-hosted-agent-telemetry-under-its-own-setting-with-entra.md) | The hosted agent sends its telemetry under its own setting, signed in with Entra | 2026-12-08 | Proposed |
| [0024](0024-pipeline-logs-and-metrics-through-opentelemetry-in-each-process.md) | Each process sends the pipeline's logs and metrics to Application Insights through OpenTelemetry | 2026-12-09 | Accepted |
| [0025](0025-coding-agent-identities-and-merge-gate.md) | The coding agent works as its own GitHub and Entra users, and `main` needs your approval as code owner | 2026-12-10 | Proposed |
| [0026](0026-review-action-own-foundry-resource.md) | The review action calls Claude on a Foundry resource of its own | 2026-12-10 | Proposed |
| [0027](0027-coding-agent-guard-hardening.md) | The coding agent's guard is hardened before it is wired in | 2026-12-15 | Proposed; u2's `functional-design/rules.md` gains its three rule names at the code generation review |
| [0028](0028-lab-teardown-split-and-unattended-stop-job.md) | Teardown is split in two, and an unattended job with stop-only rights stops the idle lab | 2026-12-27 | Proposed |

The full status of each record, with what replaced it, is on its `Status:` line.
