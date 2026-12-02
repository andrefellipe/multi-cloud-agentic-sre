# Unit Dependencies

This file records topology only: which unit's code or tests need which other unit. It sets no build order and no critical path; Delivery Planning chooses the path. Units are defined in `unit-of-work.md`, and the components they group are listed in `inception/domain-design/components.md`.

## Dependency DAG

```yaml
units:
  - name: u1-walking-skeleton
    kind: service
    depends_on: []
  - name: u2-coding-agent-guardrails
    kind: library
    depends_on: []
  - name: u3-lab-operations
    kind: service
    depends_on: [u1-walking-skeleton]
  - name: u4-output-safety
    kind: library
    depends_on: [u1-walking-skeleton]
  - name: u5-read-only-agents
    kind: service
    depends_on: [u1-walking-skeleton, u4-output-safety]
  - name: u6-remediation
    kind: service
    depends_on: [u4-output-safety, u5-read-only-agents]
  - name: u7-verification-and-control
    kind: service
    depends_on: [u6-remediation]
```

```mermaid
flowchart LR
  u3["u3-lab-operations"] --> u1["u1-walking-skeleton"]
  u4["u4-output-safety"] --> u1
  u5["u5-read-only-agents"] --> u1
  u5 --> u4
  u6["u6-remediation"] --> u4
  u6 --> u5
  u7["u7-verification-and-control"] --> u6
  u2["u2-coding-agent-guardrails"]
```

<!-- Text fallback: arrows read "depends on". u3 depends on u1. u4 depends on u1. u5 depends on u1 and u4. u6 depends on u4 and u5. u7 depends on u6. u2 has no dependencies and nothing depends on it. -->

## Why each edge exists

| Unit | Depends on | Reason (its code or tests need) |
|---|---|---|
| u3-lab-operations | u1-walking-skeleton | The Terraform resources it rebuilds, tears down and budgets |
| u4-output-safety | u1-walking-skeleton | The Notifier, the incident ID and the AgentSession hooks it attaches to |
| u5-read-only-agents | u1-walking-skeleton | The session, the ledger, the tool gateway, keyless model access and the Rancher target |
| u5-read-only-agents | u4-output-safety | Slack summaries, redacted replay recording and the shared model configuration |
| u6-remediation | u5-read-only-agents | The Investigator's root cause and evidence as input; the session graph |
| u6-remediation | u4-output-safety | Sanitizing PR text and Reviewer comments |
| u7-verification-and-control | u6-remediation | Agent PRs to verify, revert or close; the per-service lock it releases |

u2 has no edges. Its guard and CI checks need nothing from the lab or the agents. The other units' PRs pass through its CI gate once it is merged, but none of their code or tests depends on its code. The CI review action (US4.10) uses a federated credential and Foundry role assignment that u1's Terraform declares; that is a deployment prerequisite for running the action live, not a code or test dependency, so it adds no edge.

## Integration points

| Between | Mechanism | Shape (pinned in Contract Design) |
|---|---|---|
| u1 EventIntake to IncidentLedger | Synchronous call inside the intake Azure Functions; Cosmos DB conditional (ETag) writes | Incident create, update and attach |
| u1 EventIntake to AgentSession | Asynchronous: invocation of the Foundry hosted-agent deployment | Session start event carrying the incident ID |
| u1 AgentSession to Claude | Claude on Microsoft Foundry, Entra ID token from the managed identity | Messages API requests per agent role |
| u4 sanitizer to all outbound callers | In-process library call | Sanitize request and result (fail closed) |
| u5 and u6 agents to AgentSession | In-process calls within one hosted-agent deployment | Structured agent result per role (ADR-007) |
| u5, u6 and u7 agents to ToolGovernance | The tool gateway (MCP), product chosen by the u1 spike | Tool calls and denials |
| u7 EventIntake to AgentSession | Asynchronous: Verifier session start from the merge webhook | Verifier start event carrying the incident ID and the merge commit |
| u2 GuardrailCiGate to every PR | GitHub required checks | Check results on the PR |

## Units that can be built at the same time

These sets have no dependency path between their members:
- {u1, u2}
- {u2, u3, u4}
- {u3, u4}
- {u2, u5}, also with u3
- {u2, u3, u6}
- {u2, u3, u7}

Several orderings of the whole DAG are valid; Delivery Planning picks one.

## Walking skeleton

u1-walking-skeleton is the integrated slice that runs end to end on its own: alert, intake, incident record, session start, one Rancher read. It depends on no other unit, so it can run before every later unit. u2 is also independent and can be built alongside it.
