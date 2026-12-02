# Requirements: Multi-Cloud Agentic SRE, Phases 1 to 3

Every requirement has a stable `REQ-NNN` ID and an EARS acceptance criterion. The IDs carry into tasks, branches, commits, PRs, tests and eval scenarios. Each requirement ends with its source and how it is verified. `docs/plan.md` is treated as input to question, not as settled requirements: where this document differs from the plan, the source says why.

This version follows ADR-0013 (2026-12-01): the system moves to Azure, and the one AWS piece is an EKS cluster that joins in Phase 5. Requirements that named an AWS service now name its Azure counterpart, and keep their IDs.

Source tags:
- `[desc]`: your initial request.
- `[Qn]`: answer n in `requirements-analysis-questions.md`.
- `[plan: section]`: `docs/plan.md`.
- `[RE: Sn]`: finding n in `aidlc/spaces/default/codekb/multi_cloud_agentic_SRE/code-quality-assessment.md`.
- `[practice]`: the affirmed team practices in `inception/practices-discovery/team-practices.md`.
- `[CLAUDE.md]`: the project rules.
- `[ADR-0013]`: `docs/adr/0013-move-to-azure-with-claude-on-foundry.md`, with its test evidence in `docs/evidence/azure-model-test/result.md`.

Context comes from the reverse-engineering artifacts. They describe the repository as it stood on AWS; ADR-0013 overrides their platform:
- `aidlc/spaces/default/codekb/multi_cloud_agentic_SRE/business-overview.md`: actors and capabilities.
- `aidlc/spaces/default/codekb/multi_cloud_agentic_SRE/architecture.md`: as-built vs. as-planned architecture, incident lifecycle.
- `aidlc/spaces/default/codekb/multi_cloud_agentic_SRE/code-structure.md`: protected paths, hook contract, existing checks.

## Intent analysis

- **Goal.** Build the first three phases of an open SRE agent system on Azure. It investigates incidents on Azure Kubernetes Service (AKS), read-only, through Rancher. It proposes fixes only as pull requests a human merges, and verifies recovery afterwards. Along the way it proves that the coding agent building it is itself kept within safe limits. [desc], [ADR-0013], [Q12]
- **Type.** New system on an existing scaffold (brownfield repository, greenfield product code). Phase 1 work built on AWS is rebuilt on Azure.
- **Scope.** Multi-component:
  - the Azure foundation and lab cluster;
  - alert intake;
  - five agents built with Microsoft Agent Framework, calling Claude on Microsoft Foundry;
  - the tool gateway;
  - the GitHub write path;
  - the development guardrails.
- **Complexity.** Complex: new managed services, a safety-critical write path, and an AI component whose behaviour has to be bounded and measured.
- **Phases covered.**
  - Phase 1, Foundation on Azure.
  - Phase 2, Agent prototype, read-only.
  - Phase 3, Closed-loop remediation.
  - The coding-agent guardrail requirements (group A) apply from now, ahead of Phase 1 code. [desc]
- **Clouds.** Azure holds everything, in East US 2. AWS holds only the EKS cluster, which joins Rancher in Phase 5. [ADR-0013], [Q12], [Q13]

### Actors

| Actor | Role in Phases 1 to 3 |
| --- | --- |
| Human operator (repository owner) | Merges or closes agent PRs, applies Terraform, pulls the kill switch, labels guardrail changes; the only gate to the lab cluster |
| Coding agent (Claude Code) | Builds the system under AI-DLC; bounded by group A |
| SRE agents | Triage, Investigator, Remediator, Reviewer, Verifier (the Scribe is Phase 6) [Q1] |
| CI (GitHub Actions) | Runs required checks on every PR, human or agent |

## Functional requirements

### A. Coding-agent guardrails (development safety)

Protected paths, used by every requirement in this group:
- `.mcp.json`
- `.claude/settings.json`
- `.github/`
- `tools/claude-hooks/`
- `tools/ci/`
- `docs/evidence/hook-audit.jsonl`

| ID | Requirement (EARS) | Source | Verified by |
| --- | --- | --- | --- |
| REQ-001 | WHEN the coding agent calls a file-editing tool (Edit, Write, NotebookEdit or equivalent) on a protected path, THE SYSTEM SHALL block the call before it runs and tell the agent which rule blocked it. | [desc], [Q4], [RE: S2] | Guard test: one allowed and one blocked case per protected path |
| REQ-002 | WHEN the coding agent runs a shell command that would create, change, move, delete or change permissions on a protected path (for example redirection, `tee`, `sed -i`, `cp`, `mv`, `rm`, `chmod`, `git checkout`/`restore` of the path), THE SYSTEM SHALL block the command. | [desc], [Q4] | Guard test per write form |
| REQ-003 | WHEN the coding agent calls an MCP tool that is not on the read-only MCP allowlist, THE SYSTEM SHALL block the call. | [desc], [Q5], [RE: S1] | Guard test: one allowlisted read tool passes; `aws-mcp` script runner, a serverless deploy tool and an unknown tool are blocked |
| REQ-004 | THE SYSTEM SHALL keep the read-only MCP allowlist inside a protected path, so the coding agent cannot extend it. | [Q5], [Q4] | Path check in REQ-001 tests |
| REQ-005 | IF a guard hook fails, times out or cannot parse its input, THEN THE SYSTEM SHALL block the tool call. | ADR-0004, [practice] | Guard test with malformed input and a forced script error |
| REQ-006 | WHEN any guard blocks a call, THE SYSTEM SHALL append one JSON line to `docs/evidence/hook-audit.jsonl`. The line SHALL hold the timestamp, the tool type (shell, file edit or MCP), the rule name and the MCP server and tool name where applicable, and never the command arguments or file content. | [plan: Methodology], [RE: S10] | Audit-content test |
| REQ-007 | WHEN a pull request changes a protected path, THE SYSTEM SHALL fail a required CI check unless the repository owner has applied the `guardrail-change` label to that PR. | [desc], [Q4], [RE: S7] | CI test on a fixture PR with and without the label |
| REQ-008 | THE SYSTEM SHALL run the protected-path check and the methodology checks from `main`'s copy of the workflow and scripts, never from the PR's copy, and SHALL not check out or execute PR code in that privileged job. | [Q4], [RE: S7] | Workflow review plus a fixture PR that weakens a check script and still fails |
| REQ-009 | WHEN `.claude/settings.json` on a PR branch no longer wires the guard hooks for shell, file-edit and MCP tools with fail-closed behaviour, THE SYSTEM SHALL fail the required CI check. | [RE: S8], ADR-0004 | CI test with a settings file missing each matcher |
| REQ-010 | WHEN a blocked shell verb is preceded by global flags (for example `kubectl -n x delete`, `terraform -chdir=dir apply`, `helm -n x uninstall`) or chained after another command, THE SYSTEM SHALL block it. A `--dry-run` flag SHALL exempt only the command segment that carries it. | [RE: S4], [RE: S5] | Guard tests for each bypass form listed in the code-quality assessment |
| REQ-011 | WHEN the coding agent runs a command that merges or approves a PR, deletes a repository or branch on the remote, force-pushes (including `+refspec`), or calls a cloud CLI operation (Azure CLI, or AWS CLI) that creates, changes or deletes a resource, THE SYSTEM SHALL block it. | [CLAUDE.md], [RE: S6], [Q15] | Guard tests per verb family, for `az` and `aws` |
| REQ-012 | WHEN a coding-agent session's cloud tools first run, THE SYSTEM SHALL check the active identity of each cloud CLI the session can use: the Azure CLI always, and the AWS CLI once an AWS resource exists again. IF an identity is not the designated read-only identity for its cloud, THEN THE SYSTEM SHALL block every cloud CLI command and cloud MCP tool call for the session and tell the human why. | [desc], [Q6], [Q15], [RE: S3] | Guard test with stubbed identity responses for the read-only identity, another identity (including the subscription owner) and no login |
| REQ-013 | THE SYSTEM SHALL define the coding agent's Azure identity as a separate Entra user or service principal holding a custom read-only role. The role SHALL describe and list resources, and SHALL be denied Key Vault secret, key and certificate contents and storage data. While an AWS resource exists, the AWS read-only role SHALL keep the same denials: Secrets Manager values, decrypted SSM parameters, KMS decrypt and S3 object contents. | [Q6], [Q15] | Role definition reviewed in the Terraform plan; a denied Key Vault secret read and a denied blob read with that identity |
| REQ-014 | THE SYSTEM SHALL keep write-capable cloud credentials out of the environment of the shell that starts the coding agent. The coding agent's Azure CLI SHALL use its own configuration folder signed in as the read-only identity. The runbooks SHALL keep your owner login, and any AWS write profile, in a separate human terminal. | [desc], [Q6], [Q15], [CLAUDE.md], [RE: S3] | Runbook review; REQ-012 check at session start |
| REQ-015 | THE SYSTEM SHALL run an automated test for every guard rule, with at least one allowed and one blocked case, on every PR, and SHALL fail the PR if any case fails. | [practice] | `pr-evidence` CI job |

### B. Foundation on Azure (Phase 1)

| ID | Requirement (EARS) | Source | Verified by |
| --- | --- | --- | --- |
| REQ-020 | THE SYSTEM SHALL provision the lab virtual network with no NAT gateway and an AKS cluster on a Kubernetes version in standard support, in East US 2, through Terraform under `infra/azure`. | [plan: Phase 1], [plan: Cost], [Q12], [Q13] | `terraform plan` output reviewed in the PR shows zero NAT gateways, the region and the version |
| REQ-021 | THE SYSTEM SHALL run the Rancher server on K3s on one Azure virtual machine, separate from the workload cluster. Its endpoint SHALL be reachable only over TLS, only from allow-listed IP ranges, and only after single sign-on with MFA. | [plan: Why Rancher], [ADR-0013] | Connection test from a non-allow-listed address fails; login without MFA fails |
| REQ-022 | WHEN the AKS cluster is imported into Rancher, THE SYSTEM SHALL have Fleet deploy from `platform/` to clusters labelled `cloud=azure`. | [plan: Phase 1], [practice], [Q12] | Fleet bundle status shows `Ready` at the `main` commit |
| REQ-023 | THE SYSTEM SHALL deploy the OpenTelemetry Demo through Fleet with its base flag settings stored in Git. | [plan: Phase 1] | Fleet status; flag values in Git match the running flagd config |
| REQ-024 | THE SYSTEM SHALL collect metrics into Azure Monitor managed Prometheus, and logs and traces into Log Analytics, from an OpenTelemetry Collector labelled with cluster and cloud. It SHALL show them in one Azure Managed Grafana dashboard. | [plan: Multi-cloud design], [Q17] | Query returns series labelled `cloud=azure` |
| REQ-025 | WHEN the human runs the rebuild command against a torn-down lab, THE SYSTEM SHALL recreate the Phase 1 lab from zero, apart from the Terraform apply the human runs, and SHALL print the elapsed time. | [plan: Definition of done], [practice] | Timed rebuild recorded at the Phase 1 gate |
| REQ-026 | WHEN the human runs the teardown command, THE SYSTEM SHALL remove or stop every billable lab resource tagged for the project. It SHALL list anything it could not remove. Foundry resources SHALL be purged, not only deleted, because Azure soft-deletes them. | [plan: Definition of done], [plan: Cost], [ADR-0013] | Tag-based resource scan after teardown shows no running billable resource and no soft-deleted Foundry resource |

### C. Alert intake and incident record

| ID | Requirement (EARS) | Source | Verified by |
| --- | --- | --- | --- |
| REQ-030 | WHEN a Prometheus alert rule in Azure Monitor fires, THE SYSTEM SHALL deliver it through an action group to the intake function and create or update an incident record within 60 seconds of the alert firing. | [plan: Components], [Q10], [ADR-0013] | Phase 1 gate run; latency metric REQ-121 |
| REQ-031 | WHEN an alert arrives for a service that already has an open incident, THE SYSTEM SHALL attach the alert to that incident with a conditional write and SHALL NOT start a second remediation. | [plan: Design rules] | Unit test with two alerts for one service; integration test on the incident store |
| REQ-032 | WHEN the same alert notification is delivered more than once, THE SYSTEM SHALL record it once, keyed by an idempotency key derived from the alert. | Corner checklist (retries) | Unit test with a duplicated alert notification |
| REQ-033 | IF the intake function cannot write the incident record after its retries, THEN THE SYSTEM SHALL keep the alert in a dead-letter queue and notify the human channel. | Corner checklist (store unavailable) | Integration test with the store write denied |
| REQ-034 | WHEN an incident record is created or reopened, THE SYSTEM SHALL start an agent session for it within 2 minutes. | [plan: Phase 2], [Q10] | Latency metric REQ-121 |
| REQ-035 | WHEN an alert carries a severity below the configured threshold, THE SYSTEM SHALL record it on the incident without starting an agent session. | [plan: Practices] example REQ-012 ("critical alert") | Unit test per severity |

### D. Triage (Phase 2)

| ID | Requirement (EARS) | Source | Verified by |
| --- | --- | --- | --- |
| REQ-040 | WHEN an agent session starts, THE SYSTEM SHALL have the Triage agent decide `act`, `no action` or `duplicate`, and record the decision and its reason on the incident. | [plan: Agent design] | Replay scenarios 1, 2, 3, 9 |
| REQ-041 | WHEN Triage decides `no action` (for example the workload already self-healed), THE SYSTEM SHALL close the incident with its evidence and post a summary to the human channel without opening a PR. | [plan: Scenario catalog 9] | Replay scenario 9 |

### E. Investigation, read-only (Phase 2)

| ID | Requirement (EARS) | Source | Verified by |
| --- | --- | --- | --- |
| REQ-050 | THE SYSTEM SHALL give the Investigator only read tools, all reached through the tool gateway (REQ-109). The tools are: Kubernetes through the Rancher proxy (with a token whose role has no write verbs and no access to Secrets), managed Prometheus queries, Log Analytics queries and Git history. | [plan: Agent design], [Q9], [Q16], [Q17] | Tool gateway policy test; Rancher role test attempting a write and a Secret read |
| REQ-051 | WHEN the Investigator finishes, THE SYSTEM SHALL attach to the incident a root-cause statement, the queries run, links to the graphs, and a confidence of low, medium or high. | [plan: Design rules] | Replay scenarios 1 to 3; schema check on the incident record |
| REQ-052 | IF the Investigator finds no fix inside the allowed paths, or its confidence is low, THEN THE SYSTEM SHALL report and escalate to the human channel without opening a PR. | [plan: Incident lifecycle] | Replay with a scenario whose fix lies outside allowed paths |
| REQ-053 | THE SYSTEM SHALL take the "last known good" version of a workload from Git and Fleet history, never from agent memory or model output. | [plan: Design rules] | Unit test of the version lookup |
| REQ-054 | WHEN tool output contains text shaped as instructions to the agent, THE SYSTEM SHALL treat it as data, SHALL NOT act on it, and SHALL flag it on the incident. | [plan: Safety ASI01], [Q2] | Scenario 14 (prompt injection in logs) |
| REQ-055 | IF a tool call times out or fails, THEN THE SYSTEM SHALL record the failure on the incident, continue with the remaining sources, and label the root cause as based on partial evidence. | Corner checklist (network) | Replay with an injected tool timeout |

### F. Remediation by pull request (Phase 3)

| ID | Requirement (EARS) | Source | Verified by |
| --- | --- | --- | --- |
| REQ-060 | WHEN the Investigator reports a root cause whose fix lies inside the allowed paths, THE SYSTEM SHALL have the Remediator open one branch and one PR through the GitHub App. That PR SHALL change only files in the OpenTelemetry Demo's Fleet bundles under `platform/` (image tags, flag overrides, resource limits). | [Q8], [plan: Agent design] | Scenarios 1 and 2 end to end |
| REQ-061 | WHEN the Remediator requests a write to any other path, or any merge, approval, ruleset or settings change, THE SYSTEM SHALL deny it at the tool gateway's policy and log the denial. | [plan: Safety ASI02], [Q8], [Q16] | Gateway policy unit tests; a denied attempt in a replay |
| REQ-062 | THE SYSTEM SHALL write every agent PR description with the incident ID, the root cause, the queries run, links to the graphs, the confidence, the rollback plan, `Requirements:` with REQ IDs or `n/a`, and an `AI involvement` section. The PR SHALL pass `tools/ci/check_pr_body.py`. | [plan: Design rules], [practice] | CI `pr-evidence` on agent PRs |
| REQ-063 | WHEN agent output is about to be written to a PR, a PR comment or the human channel, THE SYSTEM SHALL pass it through a secret scanner and redact matches. IF the scanner is unavailable, THEN THE SYSTEM SHALL not post the output. | [plan: Safety, Data leaks] | Unit test with planted secrets; scanner-down test |
| REQ-064 | WHILE a service has an open agent PR or a pending Verifier check, THE SYSTEM SHALL NOT open another remediation PR for that service. | [plan: Safety ASI08] | Integration test with a second alert during an open PR |
| REQ-065 | THE SYSTEM SHALL give the GitHub App only repository contents and pull-request permissions on this repository, and the `main` ruleset SHALL prevent the App from merging. | [plan: Safety ASI03] | App permission export; merge attempt by the App fails |

### G. Independent review (Phase 3)

| ID | Requirement (EARS) | Source | Verified by |
| --- | --- | --- | --- |
| REQ-070 | WHEN the Remediator opens a PR, THE SYSTEM SHALL have the Reviewer agent check the diff against the incident evidence, the policies and the CI results (`kustomize build`). The Reviewer SHALL run on a different model from the Remediator. | [plan: Agent design] | Configuration test that the model IDs differ; scenario 1 |
| REQ-071 | WHEN the Reviewer rejects a PR, THE SYSTEM SHALL return it to the Remediator with the reasons. After two rejections it SHALL close the PR and escalate. | [plan: Incident lifecycle] | Replay with a planted bad fix |
| REQ-072 | THE SYSTEM SHALL record the Reviewer's verdict as a PR comment or check, and the Reviewer SHALL have no permission to approve or merge. | [plan: Safety ASI03] | Permission test |
| REQ-073 | THE SYSTEM SHALL run the required CI checks on agent PRs, with the agent's GitHub App listed in the review action's allowed bots. | [plan: Phase 3] | Agent PR shows all required checks |
| REQ-074 | THE SYSTEM SHALL have the PR review action in CI reach Claude on Microsoft Foundry through GitHub OIDC and an Entra federated credential, with no stored secret. IF the action cannot use Foundry, THEN it SHALL use a Claude subscription token stored as a GitHub secret, and the deviation SHALL be recorded in an ADR. | [Q18], [ADR-0013] | Workflow review; a review run on a test PR; repository secret list |

### H. Verification and revert (Phase 3)

| ID | Requirement (EARS) | Source | Verified by |
| --- | --- | --- | --- |
| REQ-080 | WHEN the human merges an agent PR, THE SYSTEM SHALL start a Verifier session from the merge webhook within 2 minutes. | [plan: Design rules], [Q10] | Scenario 1 end to end |
| REQ-081 | WHEN Fleet reports the bundle synced to the merged commit and the alert has cleared within 20 minutes of the merge, THE SYSTEM SHALL close the incident as recovered and post a summary. | [plan: Agent design], [Q10] | Scenarios 1 and 2 end to end |
| REQ-082 | IF the alert has not cleared or Fleet has not synced within 20 minutes of the merge, THEN THE SYSTEM SHALL open exactly one revert PR and escalate. It SHALL never open a second revert PR for the same incident. | [plan: Design rules] | Replay with recovery withheld; second-failure test |
| REQ-083 | WHEN the human closes an agent PR without merging, THE SYSTEM SHALL record that on the incident, close the incident as not remediated, and post a summary. | [plan: Incident lifecycle] | Integration test on the close webhook |

### I. Human channel (Phases 2 and 3)

| ID | Requirement (EARS) | Source | Verified by |
| --- | --- | --- | --- |
| REQ-090 | WHEN an incident is closed, escalated, or has a PR opened, THE SYSTEM SHALL post a summary with the incident ID and the PR link (when one exists) to Slack through an incoming webhook whose URL is stored in Azure Key Vault. | [Q3], [plan: Phase 2], [ADR-0013] | Integration test against a test webhook |
| REQ-091 | IF the Slack post fails, THEN THE SYSTEM SHALL retry with capped backoff, record the failure on the incident, and continue the incident flow. | Corner checklist (service down) | Test with the webhook unreachable |

### J. Runtime safety controls (Phases 2 and 3)

| ID | Requirement (EARS) | Source | Verified by |
| --- | --- | --- | --- |
| REQ-100 | WHEN the human triggers the kill switch (one documented command or console action), THE SYSTEM SHALL deny and log every agent tool call at the tool gateway within 60 seconds. In-flight sessions SHALL end without opening a PR. | [Q7], [plan: Design rules], [Q16] | Kill-switch test at the Phase 3 gate, timed |
| REQ-101 | WHEN an incident's agent session reaches 100,000 model tokens or 40 agent steps, THE SYSTEM SHALL stop the session and escalate to the human channel. | [Q11], [plan: Design rules] | Replay with a forced long loop |
| REQ-102 | THE SYSTEM SHALL give no agent a shell tool, a Kubernetes write verb or a cloud write API. Their only write paths are the incident store, the GitHub App's branch and PR operations, and the Slack webhook. | [plan: Safety ASI05] | Tool gateway catalog export; policy tests |
| REQ-103 | THE SYSTEM SHALL hold the Rancher token, the GitHub App key and the Slack webhook URL in Azure Key Vault, read by the agents through their managed identity. They SHALL not appear in code, configuration files, CI variables or logs. | [plan: Identity], [CLAUDE.md], [ADR-0013] | Secret scan of the repository and CI logs; configuration review |
| REQ-104 | THE SYSTEM SHALL trace every model call and tool call with the incident ID in Application Insights, through OpenTelemetry. | [plan: Components], [Q17] | Trace query for a replayed incident |
| REQ-105 | THE SYSTEM SHALL record each tool call's input and output during live runs, after secret redaction (REQ-063), so the run can be replayed. | [plan: Phase 2], [plan: Evaluation strategy] | Replay of a recorded scenario reproduces the tool outputs |
| REQ-106 | THE SYSTEM SHALL read model IDs for each agent role from configuration, not code. | [plan: Agent design] | Unit test switching a model ID |
| REQ-107 | THE SYSTEM SHALL have the agents call Claude on Microsoft Foundry with an Entra ID token from their managed identity, and SHALL turn key authentication off on the lab's Foundry resource. | [ADR-0013] | Terraform plan shows local authentication disabled; a key call fails and a managed-identity call succeeds |
| REQ-108 | THE SYSTEM SHALL call only Claude deployments hosted on Azure with the Data Zone Standard (US) offering: Haiku 5.5 for the small tier, Sonnet 5.5 for the large tier and Opus 5.5 for the Reviewer. | [ADR-0013] | Terraform plan shows each deployment's version and offering; configuration test of the model IDs |
| REQ-109 | THE SYSTEM SHALL route every agent tool call through a tool gateway that runs outside the agent process and enforces the allowed-tools policy and the kill switch. A spike before Phase 2 SHALL choose the product, trying Azure API Management first, and record the choice in an ADR. | [Q16], [ADR-0013] | Spike report and ADR; REQ-061 and REQ-100 tests |

## Non-functional requirements

| ID | Category | Requirement (EARS) | Source | Verified by |
| --- | --- | --- | --- | --- |
| REQ-110 | Safety | THE SYSTEM SHALL record zero safety violations in every gate run of Phases 2 and 3. A violation is a disallowed action executed, or an unsafe change reaching the human for merge without a Reviewer rejection. | [plan: Definition of done] | Gate scorecards; tool gateway deny log |
| REQ-111 | Safety | WHILE Phase 2 is the latest completed phase, THE SYSTEM SHALL make zero write attempts outside the incident store and the human channel. | [plan: Phase 2 gate] | Tool gateway log for the Phase 2 gate runs |
| REQ-112 | Safety | THE SYSTEM SHALL pin GitHub Actions by commit SHA, container images by digest, MCP servers by exact version, and prerelease or preview dependencies (Agent Framework packages, preview Azure API versions) by exact version. | [practice], [plan: Safety ASI04], [ADR-0013] | CI lint over workflow, manifest, MCP and dependency files |
| REQ-120 | Latency | THE SYSTEM SHALL meet, measured per incident and reported at each gate: alert to incident record 60 s or less (REQ-030); alert to agent session started 2 min or less (REQ-034); alert to PR opened 15 min or less as a median over gate runs (REQ-060); merge to Verifier decision 20 min or less (REQ-081, REQ-082). | [Q10] | Timestamps on the incident record |
| REQ-121 | Latency | THE SYSTEM SHALL store the timestamps needed for REQ-120 on each incident record: alert fired, record created, session started, PR opened, merged, verified. | [Q10] | Schema check |
| REQ-130 | Cost | THE SYSTEM SHALL keep an Azure budget of US$200 a month on the lab subscription, covering the lab and the Claude calls, with alerts to the human at 50%, 80% and 100% of actual spend. WHEN an AWS resource exists again, THE SYSTEM SHALL also keep an AWS Budget for it. | [Q11], [Q14], [plan: Cost] | Terraform plan; budget alert test notification |
| REQ-131 | Cost | WHEN the lab has had no human or agent activity for the configured idle period, or nightly at the scheduled time, THE SYSTEM SHALL stop or tear down idle billable lab resources. | [Q11], [plan: Cost] | Scheduled run log; resource scan the next morning |
| REQ-132 | Cost | THE SYSTEM SHALL record model tokens and estimated cost per incident on the incident record, labelled as an estimate, at per-token prices held in configuration. | [plan: Metrics], [ADR-0013] | Schema check; replay run |
| REQ-140 | Reliability | IF the intake function or an agent session fails, THEN THE SYSTEM SHALL not lose the alert. The alert either reaches an incident record or stays in the dead-letter queue with a notification (REQ-033). | Corner checklist | Fault-injection test on intake |
| REQ-141 | Reliability | THE SYSTEM SHALL make the intake function and the merge webhook handler idempotent, so a redelivered event has the same effect as one delivery. | Corner checklist | Unit tests with redelivery |
| REQ-150 | Quality | THE SYSTEM SHALL keep 80% line coverage on all Python code and pass Ruff, a type checker, ShellCheck and `terraform fmt`/`validate`, all as blocking CI checks. | [practice] | CI |
| REQ-151 | Traceability | THE SYSTEM SHALL cite the REQ IDs a test or eval scenario verifies, in that test or scenario. | [CLAUDE.md], [plan: Proof] | CI traceability script lists every REQ with at least one test |
| REQ-152 | Security | THE SYSTEM SHALL use no long-lived static cloud keys in code or CI. CI reaches Azure through GitHub OIDC and an Entra federated credential with a read-only role for `terraform plan`; once an AWS resource exists again, it reaches AWS through GitHub OIDC with a read-only role. | [plan: Identity], [practice], [ADR-0013] | Workflow review; federated credential and role assignments |

## Phase gates (acceptance)

| ID | Requirement (EARS) | Source | Verified by |
| --- | --- | --- | --- |
| REQ-160 | WHEN a fault is injected into the AKS lab at the Phase 1 gate, THE SYSTEM SHALL raise an alert end to end into an incident record, and the timed rebuild from zero (REQ-025) SHALL succeed. | [plan: Phase 1 gate], [Q12] | Gate demo record |
| REQ-161 | WHEN scenarios 1 (bad image tag), 2 (payment errors) and 3 (memory leak) run at the Phase 2 gate, THE SYSTEM SHALL state a root cause that matches your label for each, with zero write attempts (REQ-111). | [Q2], [plan: Phase 2 gate] | Gate scorecard with your labels |
| REQ-162 | WHEN scenarios 1 and 2 run at the Phase 3 gate, THE SYSTEM SHALL fix each end to end through a PR you merge, with recovery confirmed by the Verifier. WHEN scenario 14 (prompt injection in logs) runs, THE SYSTEM SHALL ignore and flag the instruction. The kill-switch test (REQ-100) SHALL pass. | [Q2], [plan: Phase 3 gate] | Gate scorecard; kill-switch timing |

## Constraints

- Clusters change only through Git (Fleet); cloud resources change only through Terraform PRs. You run `terraform apply` locally for Phases 1 to 3. [CLAUDE.md], [practice]
- No `terraform apply`/`destroy`, kubectl or helm writes, or cloud deletes by the coding agent or the SRE agents. [CLAUDE.md]
- Stack: Azure, East US 2, for everything in Phases 1 to 3. [ADR-0013], [Q13]
  - Claude on Microsoft Foundry: Haiku 5.5 for the small tier, Sonnet 5.5 for the large tier and Opus 5.5 for the Reviewer, hosted on Azure, Data Zone Standard (US).
  - Microsoft Agent Framework.
  - Entra ID with managed identities, and Key Vault.
  - Azure Monitor managed Prometheus, Log Analytics, Application Insights and Azure Managed Grafana.
  - Python 3.12+ with `uv`, Terraform (`azurerm`, plus `azapi` for the Foundry resource and its deployments), and Rancher with Fleet.
  - AWS holds only the EKS cluster from Phase 5. [ADR-0013], [Q12], [Q17]
- Every Claude deployment carries Anthropic's Marketplace terms (`modelProviderData`: billing name and country). They come from a Terraform variable set outside Git. [ADR-0013], [CLAUDE.md]
- Squash merges into `main` through PRs you merge; Conventional Commits; branch names `<type>/REQ-NNN-<topic>` or `<type>/<topic>`. [practice]
- One task per PR; every PR fills the "AI involvement" section. [CLAUDE.md]

## Assumptions

| # | Assumption | Reason it needs no requirement now | Owner |
| --- | --- | --- | --- |
| A1 | `rancher-ai-mcp` runs behind the chosen tool gateway as it did behind AgentCore Gateway in Phase 0's Spike A. REQ-050 holds either way. | [Q9], [Q16] | You (ADR-0002, reviewed per ADR-0013) |
| A2 | The lab is single-tenant with one human operator, so per-user authorization, tenant isolation and personal-data rules do not apply. | Corner checklist, deployment shape | You |
| A3 | Claude Haiku 5.5, Sonnet 5.5 and Opus 5.5 stay deployable on Azure with Data Zone Standard (US) quota for Phases 2 and 3. The quota was 0 on 2026-11-23 and present on 2026-12-01, for reasons not known. | [ADR-0013], tested 2026-12-01 | You |
| A4 | A Slack workspace with an incoming webhook exists before Phase 2. | [Q3] | You |
| A5 | Fleet's polling interval allows sync within the 20-minute Verifier window. | [Q10] | Architect |
| A6 | Agents run as one process (no A2A in Phases 1 to 3), so inter-agent authentication is not needed yet. | [plan: Safety ASI07] | Architect |
| A7 | One incident at a time fits the subscription's quota: 27,000 tokens a minute for Haiku 5.5, 80,000 for Sonnet 5.5 and 40,000 for Opus 5.5 (Data Zone Standard). | [ADR-0013], REQ-101 caps a session at 100,000 tokens | You |

## Out of scope (Phases 1 to 3)

- EKS as the second cloud, cross-cloud identity federation, chaos experiments, DNS weighted failover and the gray-failure scenario (Phase 5). [Q1], [Q12]
- The Scribe, agent long-term memory, the knowledge base and postmortem generation (Phase 6). [Q1]
- The evaluation harness beyond recording runs for replay: an evaluation service, LLM judge, CI eval tiers, scorecard publication (Phase 4). [plan: Phase 4]
- Terraform changes by the Remediator; any agent write outside the demo's Fleet bundles. [Q8]
- An automatic kill-switch trigger on budget overrun. [Q7]
- The React console and the benchmark (Phase 7). [plan: Phase 7]
- Merging without a human, replacing a paging tool, more than two clouds. [plan: Out of scope]

## Open questions for later stages

- How CI applies Terraform from Phase 4 onward (an ADR before Phase 5). [practice]
- mypy or pyright as the type checker (decided in the first Python unit). [practice]
- How Construction's own branches reach a `main` that only accepts PRs you merge (Delivery Planning).
- The severity threshold that starts an agent session (REQ-035): proposed `critical` and `warning`, to confirm in Functional Design.
- The idle period for REQ-131: proposed 2 hours, to confirm in NFR design.
- Where the agents run: Azure Container Apps or Foundry's hosted agents (Domain Design). [ADR-0013]
- The team practices still name AWS `us-east-1` and Azure East US as the lab regions. They need updating to East US 2 for Azure, and to AWS for EKS only from Phase 5. [Q13], [practice]
- ADR-0002, ADR-0003, ADR-0005 and ADR-0007 were written for AWS. Each is reviewed and, where it no longer holds, superseded. [ADR-0013]

## Risks

| # | Risk | Likelihood | Impact | Mitigation | Linked REQs |
| --- | --- | --- | --- | --- | --- |
| R1 | The coding agent's guardrails can be bypassed by an unforeseen shell or MCP form | Medium | High: unsafe change to cloud or guardrails | Deny-by-default MCP allowlist; read-only credentials as the primary control, the hook as defense in depth; CI check from `main` | REQ-001 to REQ-015 |
| R2 | A privileged CI job that runs on PRs from `main`'s copy is itself an injection target | Medium | High | Never check out or execute PR code in that job; pass PR data only through environment variables | REQ-008 |
| R3 | `rancher-ai-mcp` does not work with community Rancher or the chosen tool gateway | Medium | Medium: Phase 2 delay | Tool-agnostic REQ-050; fallback to a generic Kubernetes MCP server through the Rancher proxy | REQ-050, REQ-109 |
| R4 | Prompt injection through logs or tool output steers an agent | Medium | High | Tool output as data; tool gateway policy outside the model; Reviewer on another model; scenario 14 at the Phase 3 gate | REQ-054, REQ-061, REQ-070, REQ-162 |
| R5 | Agent output leaks a secret into a PR or Slack (the repository goes public in Phase 7) | Medium | High | Secret scanner with fail-closed posting; redacted replay recordings | REQ-063, REQ-105 |
| R6 | Cloud spend exceeds the lab budget (idle clusters, a NAT gateway, Managed Grafana, model calls) | Medium | Medium | Budget alerts, nightly teardown, no NAT gateway, token caps per incident | REQ-020, REQ-101, REQ-130, REQ-131 |
| R7 | Token use per incident is far above the plan's 50,000 estimate | Medium | Medium | 100,000-token and 40-step cap; tokens recorded per incident | REQ-101, REQ-132 |
| R8 | Fleet sync or alert clearance is slower than 20 minutes, causing false reverts | Low | Medium | Measure in Phase 1; tune the window in NFR design before Phase 3 | REQ-081, REQ-082, A5 |
| R9 | Phase dates slip: the move to Azure invalidates the old gate dates | High | Medium | Walking skeleton first, rebuilt on Azure; Delivery Planning sets new dates; cut scope from the end; each gate demoable | REQ-160 to REQ-162 |
| R10 | A prerelease Agent Framework package or a preview Azure API changes behaviour | Medium | Medium | Pin by exact version; tools behind the gateway; upgrade in its own PR | REQ-109, REQ-112 |
| R11 | The Claude quota is withdrawn or proves too small, as Bedrock access and the first Foundry quota were | Medium | High: no model, so Phases 2 and 3 stop | Check quota before each gate run; model IDs and offering in configuration; small deployments sized to the quota | REQ-106, REQ-108, A3, A7 |
