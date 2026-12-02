# Units of Work: Phases 1 to 3

This file groups the 16 components in `inception/domain-design/components.md` into seven units of work. The grouping follows the ADRs in `inception/domain-design/decisions.md` and the decisions in `units-generation-questions.md` (Q1 to Q4 and the approved plan). Every story in `inception/user-stories/stories.md` belongs to exactly one unit, and every requirement in `inception/requirements-analysis/requirements.md` is reached through those stories. Build order and the critical path are not set here; Delivery Planning decides them.

## Unit index

| Unit ID | Directory | Name | Kind | Complexity | Deployment model |
|---|---|---|---|---|---|
| U1 | u1-walking-skeleton | Walking skeleton | service | XL | Standalone: Terraform (human apply), Fleet bundles, Azure Functions + Cosmos DB, one Foundry hosted-agent deployment, the tool gateway |
| U2 | u2-coding-agent-guardrails | Coding-agent guardrails | library | M | Embedded: repository tooling (Claude Code hooks, CI workflows) |
| U3 | u3-lab-operations | Lab operations | service | M | Standalone: Terraform (human apply), scheduled teardown job |
| U4 | u4-output-safety | Output safety | library | M | Embedded: in the hosted-agent deployment and the Azure Functions |
| U5 | u5-read-only-agents | Read-only agents | service | L | Shared: the hosted-agent deployment from U1 |
| U6 | u6-remediation | Remediation | service | L | Shared: the hosted-agent deployment, plus tool gateway policies |
| U7 | u7-verification-and-control | Verification and control | service | L | Shared: the hosted-agent deployment and the intake functions, plus the kill-switch policy |

Deployment follows Q4 (hybrid), moved to Azure by repository ADR-0013 and Q5 (revision of 2026-12-01):
- Intake, webhook handling and the ledger run as Azure Functions with Cosmos DB, in East US 2.
- The five agents and the session share one Foundry hosted-agent deployment, built with Microsoft Agent Framework (one process, per the plan's inter-agent control). [Q5]
- The agents call Claude on Microsoft Foundry with their managed identity, and reach every tool through the tool gateway (REQ-107 to REQ-109).
- Terraform and Fleet bundles go out through their own Git paths.
- The guardrails are repository tooling.
- Risk: Foundry hosted agents are newer than the alternatives, and their fit with a custom tool gateway is unproven. U1 proves it; if it fails, this stage is revisited (Q5 option A, Azure Container Apps, is the fallback).

## Unit definitions

### U1 u1-walking-skeleton (service, XL)

- **Description.** The thin end-to-end path the team practice requires first. An alert reaches the intake, an incident record exists, an agent session starts and calls Claude, and the agent makes one read through Rancher behind the tool gateway. Per Q2, it carries the full skeleton stories, including the hardened Rancher, the telemetry stack and the complete alert intake. It also carries US3.10 (keyless, Azure-hosted model access) and US3.11 (the tool gateway spike), because the skeleton's session cannot run without them.
- **Components.** All of:
  - LabInfrastructure: virtual network, AKS, Rancher VM, the Azure Monitor workspace, Log Analytics, Application Insights, Managed Grafana, the alert action group, Cosmos DB, the Service Bus dead-letter queue, Key Vault, the Foundry resource and its three Claude deployments, and the tool gateway.
  - PlatformBundles: the demo, flags, Collector and alert rules.
  - EventIntake: the alert path.
  - IncidentLedger: create, update, attach and the state machine.
  - Notifier: fixed-template dead-letter alerts only.
  - AgentSession: session start, and one keyless model call.
  - InvestigatorAgent: a single Rancher read.
  - ToolGovernance: the tool gateway (chosen by the spike), the Rancher read-only target and read-only policy.
- **Responsibilities.** REQ-020 to REQ-024, REQ-030 to REQ-035, REQ-050, REQ-102 (read side), REQ-107, REQ-108, REQ-109, REQ-121 (first timestamps), REQ-140, REQ-141 (alerts).
- **Boundaries.**
  - No triage logic, root-cause reasoning or write tools.
  - The Investigator here does one fixed read to prove the path.
  - Webhook handling arrives in U7.
- **Notes and constraints.**
  - Human applies all Terraform.
  - Rancher behind TLS, IP allow-list and SSO with MFA (REQ-021).
  - Notifier posts only fixed templates until U4 exists (ADR-006).
  - The skeleton's end-to-end check is confirmed in Delivery Planning.
  - The gateway spike comes first inside U1: it must show per-tool denial, the 60-second kill switch, and that a Foundry hosted agent reaches its tools only through the gateway.
  - The u1 code built on AWS (intake, session, Gateway read) is rebuilt against these Azure services.

### U2 u2-coding-agent-guardrails (library, M)

- **Description.** Guardrails for the coding agent, plus the required CI gates that protect them and enforce the quality and evidence bars.
- **Components.** CodingAgentGuard and GuardrailCiGate. These extend `tools/claude-hooks/`, `.github/workflows/methodology-checks.yml` and `tools/ci/check_pr_body.py`.
- **Responsibilities.** REQ-001 to REQ-015, REQ-073 (agent PRs through the required checks), REQ-074 (the CI review action reaching Claude on Foundry through GitHub OIDC), REQ-112, REQ-150, REQ-151, REQ-152 (CI side).
- **Boundaries.** It touches no lab resource, and its tests run locally and in CI only. The review action's federated credential and its Foundry role assignment are declared in U1's Terraform; U2 owns the workflow that uses them.
- **Notes and constraints.**
  - Changes to this unit's own files are protected paths. After the first merge, every later PR to them needs your `guardrail-change` label.
  - The settings install into `.claude/settings.json` is done by you, as the current runbook already does.

### U3 u3-lab-operations (service, M)

- **Description.** Operating the Phase 1 lab within budget, and the Phase 1 gate.
- **Components.** LabInfrastructure: rebuild and teardown commands (including purging the soft-deleted Foundry resource), the Azure budget, and the nightly or idle teardown job.
- **Responsibilities.** REQ-025, REQ-026, REQ-130, REQ-131, REQ-160.
- **Boundaries.** It adds no new runtime resources beyond the budget and the teardown schedule.
- **Notes and constraints.** The rebuild time is measured and recorded at the gate.

### U4 u4-output-safety (library, M)

- **Description.** One fail-closed path for every outbound text, built before the first Slack summary or recording (ADR-005).
- **Components.**
  - OutputSanitizer.
  - ReplayRecorder.
  - Notifier: summaries and escalations, retries, routed through the sanitizer.
- **Responsibilities.** REQ-063, REQ-090, REQ-091, REQ-103 (Slack webhook custody), REQ-104 (trace export of recorded calls), REQ-105, REQ-106 (configuration plumbing shared by agents).
- **Boundaries.** It makes no agent decisions. It only offers sanitize, record and notify to its callers.

### U5 u5-read-only-agents (service, L)

- **Description.** Phase 2: Triage and the full read-only Investigator, with budgets, tracing and the Phase 2 gate.
- **Components.**
  - TriageAgent.
  - InvestigatorAgent (full).
  - AgentSession: graph order, caps, tracing, persisting results.
  - ToolGovernance: managed Prometheus, Log Analytics and Git read targets.
- **Responsibilities.** REQ-040, REQ-041, REQ-051 to REQ-055, REQ-101, REQ-104, REQ-106, REQ-111, REQ-132, REQ-161.
- **Boundaries.** No write tool other than the session's writes to the ledger and Slack (REQ-111).

### U6 u6-remediation (service, L)

- **Description.** Phase 3 change path: the Remediator's PR in allowed paths, and the independent Reviewer on a different model.
- **Components.**
  - RemediatorAgent.
  - ReviewerAgent.
  - ToolGovernance: GitHub App branch, PR and comment tools; path limits; merge and approve denials.
  - IncidentLedger: per-service remediation lock.
  - AgentSession: send-back loop.
- **Responsibilities.** REQ-060 to REQ-062, REQ-064, REQ-065, REQ-070 to REQ-072, REQ-102 (write side).
- **Boundaries.** It ends when a reviewed PR is waiting for your merge. What happens after the merge belongs to U7.

### U7 u7-verification-and-control (service, L)

- **Description.** Closing the loop after the human decision, the kill switch, and the Phase 3 gate.
- **Components.**
  - EventIntake: GitHub merge and close webhooks with HMAC verification.
  - VerifierAgent.
  - ToolGovernance: kill-switch policy.
  - AgentSession: kill-switch handling.
- **Responsibilities.** REQ-080 to REQ-083, REQ-100, REQ-110, REQ-120, REQ-141 (webhooks), REQ-162.
- **Boundaries.** It can open only one revert PR per incident. It adds no new remediation paths.
