# Logical components: u1-walking-skeleton

The component-level view that Infrastructure Design builds from. It maps the domain components of `inception/domain-design/components.md` and the u1 workflows in `construction/u1-walking-skeleton/functional-design/functional-spec.md` onto deployable pieces. It applies the two-layer split of REQ-131.1 in `nfr-requirements/scalability-requirements.md` and the decisions in this folder's design files.

This version follows repository ADR-0013 (move to Azure, 2026-12-01) and the revised u1 NFR requirements. The LC IDs are kept; each now names its Azure form. LC20 and LC21 are new.

## Layers

- **Permanent layer.** Things with no hourly cost, and everything that holds history or must work while the lab is down. Teardown never touches it (Q2 of NFR Requirements).
- **Lab layer.** Things billed by the hour. Teardown removes it; it is destroyed by hand until u3 exists.

## Inventory

| ID | Component | Domain component | Layer | Runs as |
|---|---|---|---|---|
| LC1 | Lab topic | EventIntake (entry) | Permanent | Service Bus queue "alerts", fed by the intake webhook (LC2a) |
| LC2 | Intake functions | EventIntake, IncidentLedger (as a library) | Permanent | Two Azure Functions apps (Python v2, Flex Consumption), each with its own managed identity: LC2a, the webhook app, an HTTP trigger that validates the Entra token and enqueues to LC1; LC2b, the pipeline app, whose Service Bus trigger consumes LC1 (at most 1 instance, 10 concurrent calls) and which also hosts LC5 and LC20 |
| LC3 | Incident store | IncidentLedger | Permanent | Cosmos DB for NoSQL, serverless; one container partitioned by `service`, item TTL on; CanNotDelete lock; 30-day continuous backup |
| LC4 | Session-start queue | EventIntake to AgentSession (contract C4) | Permanent | Service Bus queue "session-starts" |
| LC5 | Session starter | EventIntake (start path) | Permanent | Service Bus trigger function in the pipeline app (LC2b), invoking LC6 |
| LC6 | Agent runtime | AgentSession, InvestigatorAgent, IncidentLedger (as a library) | Permanent | Foundry hosted agent built with Microsoft Agent Framework (Azure Container Apps is the fallback, units Q5) |
| LC7 | Tool gateway and its policy | ToolGovernance | Permanent if the chosen product has no hourly charge (for example API Management's Consumption tier); otherwise the lab layer. Infrastructure Design decides, and reconciles its egress address with the Rancher allow-list (SD-7) | The product chosen by the spike (BR9.1); Azure API Management tried first; one target |
| LC8 | Dead-letter queue | EventIntake | Permanent | The dead-letter sub-queues of LC1 and LC4 |
| LC9 | Notifier function | Notifier | Permanent | Its own Azure Functions app and managed identity (so it does not share fate with the intake it reports on), HTTP-triggered by LC10 with an Entra token, reading LC11 |
| LC10 | Operations action group | Notifier (trigger) | Permanent | Azure Monitor action group calling LC9 and emailing you |
| LC11 | Slack webhook secret | Notifier | Permanent, created by you | Key Vault secret `slack-webhook-url` |
| LC12 | Metrics, alert rules and logs | all | Permanent | Application Insights, a Log Analytics workspace (30-day retention for the tool gateway's log, REQ-110.2), and Azure Monitor alert rules |
| LC13 | Prometheus workspace, alert rules and the alert action group | PlatformBundles (rules), LabInfrastructure | Permanent | Azure Monitor workspace (managed Prometheus), Prometheus rule groups, and the action group that calls LC2a with an Entra token |
| LC14 | CI plan identity | LabInfrastructure | Permanent | Entra app with a GitHub OIDC federated credential and a read-only role |
| LC15 | Lab network | LabInfrastructure | Lab | Virtual network in East US 2 with subnets and NSGs, no NAT gateway |
| LC16 | AKS cluster and nodes | LabInfrastructure | Lab | AKS, free tier, one node pool without public IPs |
| LC17 | Rancher host | LabInfrastructure | Lab | Azure VM with K3s, Rancher and Fleet |
| LC18 | In-cluster workloads | PlatformBundles | Lab | Fleet bundles: the demo, its flags, the Collector |
| LC19 | Kubernetes read server | ToolGovernance (`k8s_read`) | Decided by the gateway spike | `rancher-ai-mcp`, or the generic Kubernetes MCP server through the Rancher proxy |
| LC20 | Recovery sweep | EventIntake, IncidentLedger (as a library) | Permanent | Timer-triggered function in the pipeline app (LC2b), every 5 minutes (BR2.5) |
| LC21 | Foundry resource and Claude deployments | AgentSession (model) | Permanent | Foundry (AIServices) resource with key authentication off, its project, and the Haiku 5.5, Sonnet 5.5 and Opus 5.5 deployments (version 2, Data Zone Standard), declared with `azapi` |

## Flows

```mermaid
flowchart LR
    LC13["LC13 Alert rules and action group"] --> LC2["LC2 Intake functions"]
    LC2 --> LC1["LC1 Lab topic (alerts queue)"]
    LC1 --> LC2
    LC2 --> LC3["LC3 Incident store"]
    LC2 --> LC4["LC4 Session-start queue"]
    LC1 --> LC8["LC8 Dead-letter sub-queues"]
    LC4 --> LC5["LC5 Session starter"]
    LC4 --> LC8
    LC20["LC20 Recovery sweep"] --> LC3
    LC20 --> LC4
    LC5 --> LC6["LC6 Hosted agent"]
    LC6 --> LC21["LC21 Foundry and Claude"]
    LC6 --> LC3
    LC6 --> LC7["LC7 Tool gateway"]
    LC7 --> LC19["LC19 Kubernetes read server"]
    LC19 --> LC17["LC17 Rancher host"]
    LC17 --> LC16["LC16 AKS cluster"]
    LC8 --> LC12["LC12 Alert rules"]
    LC12 --> LC10["LC10 Operations action group"]
    LC10 --> LC9["LC9 Notifier"]
    LC9 --> LC11["LC11 Slack secret"]
```

<!-- Text fallback: The alert rules in LC13 fire the action group, which calls the intake webhook LC2a with an Entra token. LC2a enqueues to the lab topic LC1, which the consumer LC2b reads. The consumer writes the incident store LC3 and puts session starts on LC4; messages that fail repeatedly move to the dead-letter sub-queues LC8. LC4 feeds the session starter LC5, which starts the hosted agent LC6. The recovery sweep LC20 reads LC3 and re-requests starts on LC4. LC6 calls Claude through LC21, writes LC3 and calls the tool gateway LC7, which calls the Kubernetes read server LC19, which reads through the Rancher host LC17 to the AKS cluster LC16. A non-zero dead-letter count raises an alert rule in LC12, which fires the action group LC10, which runs the notifier LC9, which reads the Slack secret LC11. -->

## Failure domains and blast radius

| If this fails | What stops | What keeps working | Limit on the damage |
|---|---|---|---|
| LC3 incident store | new incidents and session results | alerts wait in LC1, then move to LC8 with a notice | no alert lost (REQ-140.1) |
| LC2a intake webhook | alert acceptance | LC2a returns 503 on a failed enqueue, and the action group retries a few times over a short window | an outage longer than that window loses the alert (accepted for the lab); the failed-delivery alert rule emails you through LC10 (OD-4) |
| LC2b intake consumer | alert processing | messages wait in LC1 and are redelivered | after the maximum delivery count (3), LC8 |
| LC5 starter or LC6 hosted agent | sessions | incidents are still recorded | 3 attempts, then LC8; the recovery sweep LC20 retries (BR2.5) |
| LC21 Foundry or the Claude quota | model calls | sessions end `model_unavailable` and escalate | one incident per failure; the quota is rechecked before each gate |
| LC7 tool gateway or LC19 read server | the read | the session ends `read_failed` and escalates | one incident per failure |
| LC17 Rancher host | the read; Fleet syncs | the cluster keeps running what it has | sessions escalate `read_failed` |
| LC16 cluster | the demo and its alerts | the permanent layer, idle | nothing to lose: the lab layer holds no history |
| LC9 notifier or Slack | the notice | the alert stays visible in Azure Monitor and the action group's email | dead-lettered items wait in LC8 until handled |
| The lab layer is torn down | everything that reads the cluster | history, the dead-letter sub-queues and notices | by design (REQ-131.1) |

## Shared resources

- **LC3, the incident store.** Written by LC2b, LC20 and LC6 through the same ledger library, which is the only code that writes it (ADR-002). Every write is ETag-checked (BR3.8), and the Incident, its marker and its InboundEvent share the partition `service`, so one transactional batch changes them together.
- **LC8, the dead-letter sub-queues.** They receive:
  - the consumer's own dead-letter items (handled failures);
  - messages Service Bus moved after the maximum delivery count;
  - session starts that failed on LC4.

  The replay tool recognises all three (BR6.6).
- **LC12, the alert rules.** One Application Insights resource and one custom-metric namespace for all pipeline metrics (`observability-design.md`).

## Isolation

- Each function app (webhook, pipeline, notifier), the hosted agent and the tool gateway has its own managed identity, with role assignments scoped to single resources (`security-design.md`). The functions inside the pipeline app (LC2b, LC5, LC20) share its identity, so its roles are the union of theirs.
- The consumer's concurrency is capped in total (one instance, 10 calls; `scalability-design.md`), and the webhook and notifier run in their own apps, so an alert storm cannot starve them.

## One change from Inception

Contract C1 and `components.md` give the alert rules to PlatformBundles, which deploys through Fleet. Azure Monitor evaluates Prometheus rule groups in the workspace, not in the cluster, so the rule groups are declared in Terraform with LC13, in the permanent layer. They stay in Git and change only through a reviewed PR you apply, which keeps the intent of REQ-022. Fleet still deploys everything that runs in the cluster.
