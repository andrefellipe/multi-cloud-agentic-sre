# Logical components: u1-walking-skeleton

The component-level view that Infrastructure Design builds from. It maps the domain components of `inception/domain-design/components.md` and the u1 workflows in `construction/u1-walking-skeleton/functional-design/functional-spec.md` onto deployable pieces. It applies the two-layer split of REQ-131.1 in `nfr-requirements/scalability-requirements.md` and the decisions in this folder's design files.

## Layers

- **Permanent layer.** Things with no hourly cost, and everything that holds history or must work while the lab is down. Teardown never touches it (Q2 of NFR Requirements).
- **Lab layer.** Things billed by the hour. Teardown removes it; it is destroyed by hand until u3 exists.

## Inventory

| ID | Component | Domain component | Layer | Runs as |
|---|---|---|---|---|
| LC1 | Lab topic | EventIntake (entry) | Permanent | SNS topic |
| LC2 | Intake function | EventIntake, IncidentLedger (as a library) | Permanent | Lambda |
| LC3 | Incident table | IncidentLedger | Permanent | DynamoDB table |
| LC4 | Session-start queue | EventIntake to AgentSession (contract C4) | Permanent | SQS queue |
| LC5 | Session starter | EventIntake (start path) | Permanent | Lambda |
| LC6 | Agent runtime | AgentSession, InvestigatorAgent, IncidentLedger (as a library) | Permanent | AgentCore Runtime |
| LC7 | Gateway and its policy | ToolGovernance | Permanent | AgentCore Gateway, one target |
| LC8 | Dead-letter queue | EventIntake | Permanent | SQS queue |
| LC9 | Notifier function | Notifier | Permanent | Lambda |
| LC10 | Operations alarm topic | Notifier (trigger) | Permanent | SNS topic |
| LC11 | Slack webhook secret | Notifier | Permanent, created by you | Secrets Manager, `sre-lab/slack-webhook-url` |
| LC12 | Metrics, alarms and log groups | all | Permanent | CloudWatch |
| LC13 | Managed Prometheus workspace, alert manager and alert rules | PlatformBundles (rules), LabInfrastructure | Permanent | Amazon Managed Service for Prometheus |
| LC14 | CI plan role | LabInfrastructure | Permanent | IAM role trusted through GitHub OIDC |
| LC15 | Lab network | LabInfrastructure | Lab | VPC with public subnets, no NAT gateway |
| LC16 | EKS cluster and nodes | LabInfrastructure | Lab | EKS and a managed node group |
| LC17 | Rancher host | LabInfrastructure | Lab | EC2 with K3s, Rancher and Fleet |
| LC18 | In-cluster workloads | PlatformBundles | Lab | Fleet bundles: the demo, its flags, the Collector |
| LC19 | Kubernetes read server | ToolGovernance (`k8s_read`) | Decided in Infrastructure Design | `rancher-ai-mcp`, or the generic Kubernetes MCP server through the Rancher proxy (ADR-0002) |

## Flows

```mermaid
flowchart LR
    LC13["LC13 Prometheus alert manager"] --> LC1["LC1 Lab topic"]
    LC1 --> LC2["LC2 Intake"]
    LC2 --> LC3["LC3 Incident table"]
    LC2 --> LC4["LC4 Session-start queue"]
    LC2 --> LC8["LC8 Dead-letter queue"]
    LC4 --> LC5["LC5 Session starter"]
    LC4 --> LC8
    LC5 --> LC6["LC6 Agent runtime"]
    LC6 --> LC3
    LC6 --> LC7["LC7 Gateway"]
    LC7 --> LC19["LC19 Kubernetes read server"]
    LC19 --> LC17["LC17 Rancher host"]
    LC17 --> LC16["LC16 EKS cluster"]
    LC8 --> LC12["LC12 Alarms"]
    LC12 --> LC10["LC10 Operations alarm topic"]
    LC10 --> LC9["LC9 Notifier"]
    LC9 --> LC11["LC11 Slack secret"]
```

<!-- Text fallback: The alert manager in LC13 publishes to the lab topic LC1, which triggers the intake LC2. The intake writes the incident table LC3, puts session starts on LC4, and dead-letters to LC8. LC4 feeds the session starter LC5 and redrives failures to LC8. The starter starts the agent runtime LC6, which writes LC3 and calls the Gateway LC7. The Gateway calls the Kubernetes read server LC19, which reads through the Rancher host LC17 to the EKS cluster LC16. The dead-letter queue LC8 raises an alarm in LC12, which publishes to LC10, which runs the notifier LC9, which reads the Slack secret LC11. -->

## Failure domains and blast radius

| If this fails | What stops | What keeps working | Limit on the damage |
|---|---|---|---|
| LC3 incident table | new incidents and session results | alerts go to LC8, with a notice | no alert lost (REQ-140.1) |
| LC2 intake | alert intake | the topic and Lambda's retry queue hold deliveries; then LC8 | 10-minute maximum event age, then LC8 |
| LC5 starter or LC6 runtime | sessions | incidents are still recorded | 3 attempts, then LC8; the next alert retries (BR2.5) |
| LC7 Gateway or LC19 read server | the read | the session ends `read_failed` and escalates | one incident per failure |
| LC17 Rancher host | the read; Fleet syncs | the cluster keeps running what it has | sessions escalate `read_failed` |
| LC16 cluster | the demo and its alerts | the permanent layer, idle | nothing to lose: the lab layer holds no history |
| LC9 notifier or Slack | the notice | the alarm stays visible in CloudWatch | items wait 14 days in LC8 |
| The lab layer is torn down | everything that reads the cluster | history, the dead-letter queue and notices | by design (REQ-131.1) |

## Shared resources

- **LC3, the incident table.** Written by LC2 and LC6 through the same ledger library, which is the only code that writes it (ADR-002). Every write is conditional (BR3.8), so the two writers cannot overwrite each other.
- **LC8, the dead-letter queue.** It receives three shapes:
  - the intake's own dead-letter items;
  - the intake's on-failure records;
  - session starts redriven from LC4.

  The replay tool recognises all three (BR6.6).
- **LC12, the alarms.** One namespace for all pipeline metrics (`observability-design.md`).

## Isolation

- Each function, the runtime and the Gateway has its own role (`security-design.md`).
- Each function has its own concurrency cap (`scalability-design.md`), so a storm in one cannot starve another.

## One change from Inception

Contract C1 and `components.md` give the alert rules to PlatformBundles, which deploys through Fleet. Managed Prometheus evaluates rules in the workspace, not in the cluster, so the rule groups are declared in Terraform with LC13, in the permanent layer. They stay in Git and change only through a reviewed PR you apply, which keeps the intent of REQ-022. Fleet still deploys everything that runs in the cluster.
