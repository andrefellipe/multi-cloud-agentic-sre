# Security design: u1-walking-skeleton

Sources:
- the requirements in `construction/u1-walking-skeleton/nfr-requirements/security-requirements.md`: REQ-110.1, REQ-110.2, REQ-111.1, REQ-102.1, REQ-030.1, REQ-050.1, REQ-103.1, REQ-103.3, REQ-013.1, REQ-021.1, REQ-020.1, REQ-054.1, REQ-112.1, REQ-152.1;
- the stack in `nfr-requirements/tech-stack-decisions.md`;
- the u1 rules in `construction/u1-walking-skeleton/functional-design/functional-spec.md` and `rules.md`;
- the tool catalogue of contract C9 in `inception/contract-design/contract-summary.md`.

Components are named by their IDs in `logical-components.md`.

## SD-1. One role per workload, scoped to named resources (REQ-102.1)

| Role | Allowed actions | On | Notes |
|---|---|---|---|
| Intake (LC2) | DynamoDB `TransactWriteItems`, `GetItem`, `UpdateItem`, `ConditionCheckItem` | LC3 only | No scan, no delete |
| Intake (LC2) | SQS `SendMessage` | LC4 and LC8 only | |
| Session starter (LC5) | SQS receive, delete, change-visibility and `GetQueueAttributes` | LC4 only, through its event source mapping | The event source mapping needs all four |
| Session starter (LC5) | DynamoDB `GetItem` | LC3 only | Checks the incident before a start (BR4.4, BR6.6) |
| Session starter (LC5) | AgentCore `InvokeAgentRuntime` | LC6 only | |
| Agent runtime (LC6) | Bedrock `InvokeModel` and its streaming form | The Haiku 4.5 inference profile and the model ARNs it routes to | No other model |
| Agent runtime (LC6) | invoke the Gateway | LC7 only | |
| Agent runtime (LC6) | DynamoDB `GetItem`, `UpdateItem`, `TransactWriteItems` | LC3 only | The ledger library's writes (ADR-007) |
| Notifier (LC9) | Secrets Manager `GetSecretValue` | LC11 only | |
| Notifier (LC9) | SQS `GetQueueAttributes` | LC8 only | For the count and age in the notice |
| Gateway (LC7) | read its own outbound credential | its own entry only | See SD-4 |
| CI plan role (LC14) | read-only actions for `terraform plan`, plus the state bucket and lock | the lab account | No write action outside the state and lock |

Every role may also write its own logs, metrics and traces. No policy uses a wildcard resource on a write action. Until u2 adds policy simulation in CI, each Terraform PR carries a checklist line where you confirm that from the plan.

## SD-2. Who may send what (REQ-030.1)

- **LC1 lab topic.** Its policy allows `Publish` only to the Managed Prometheus service principal, with a source-ARN condition naming the LC13 workspace (confused-deputy protection). It denies any request without TLS.
- **LC2 intake.** The function permission allows only LC1 to invoke it. The intake also checks the topic on every message (BR1.1).
- **LC4 and LC8 queues.** Their policies allow sends only from the roles in SD-1 and deny any request without TLS.
- **LC10 operations alarm topic.** Its policy allows `Publish` only to CloudWatch alarms of this account.

## SD-3. Agent to Gateway (REQ-111.1, REQ-110.1)

- **Inbound to the Gateway.** The Gateway accepts calls signed with the agent runtime's own AWS identity, so no extra client secret exists. If AWS identity is not offered as a Gateway authorizer in `us-east-1`, the fallback is an OAuth client-credentials client whose secret lives in AgentCore Identity. Infrastructure Design confirms which.
- **Catalogue.** The catalogue holds exactly one tool, `k8s_read`, with get, list and watch only and no Secrets (C9). Anything else is refused with `not_in_catalogue` and logged (BR7.2).
- **Denial and call log.** It is kept 30 days in a permanent log group (REQ-110.2), so each demo's evidence can be collected afterwards.

## SD-4. Gateway to the cluster, and the Rancher token (REQ-050.1, REQ-103.1)

The agent's Rancher user is `sre-agent`, with the `agent-readonly` role:
- get, list and watch on pods, pod logs, events, namespaces, deployments, replica sets, services and nodes;
- nothing on Secrets;
- no write verb.

Its API token expires within 30 days, and you rotate it. Where the token lives depends on how the Gateway reaches LC19, which the Phase 0 spike settles (ADR-0002):

| If the spike shows | The token lives in | Read by |
|---|---|---|
| The Gateway can send an API key to LC19 | AgentCore Identity, as an API-key credential | the Gateway only, at call time |
| LC19 must hold the token itself | Secrets Manager, read by LC19's own role at start-up | LC19 only |

Either way, no workload other than its reader, and not the coding agent (REQ-013.1), can read the token.

## SD-5. Secrets (REQ-103.1, REQ-013.1)

- **Read at the moment of use.** The Slack URL (LC11) is read by the notifier at send time. It is kept in memory only for that send, and never logged, traced or returned (BR6.4).
- **Never logged.** Logging uses an allow-list of fields (`observability-design.md`), so a secret cannot reach a log by accident.
- **Out of the coding agent's reach.** The coding agent's read-only permission set is refused secret values. This was checked for LC11 on 2026-11-11 and is checked again for the Rancher token once it exists.

## SD-6. Encryption and transport (REQ-103.3)

| Store or path | At rest | In transit |
|---|---|---|
| LC3 incident table | AWS-owned key | TLS; AWS APIs only |
| LC4, LC8 queues | SSE-SQS | TLS-only queue policy |
| LC1, LC10 topics | not encrypted at rest; alert labels are not secret, and encrypting LC1 would need a customer key that the alert manager can use | TLS-only topic policy |
| LC11 secret, Rancher token | Secrets Manager or AgentCore Identity encryption | TLS |
| Rancher (LC17) | volume encryption on | TLS 1.2 or later (REQ-021.1) |
| Gateway to LC19 | n/a | TLS; certificate checked |

## SD-7. Network (REQ-020.1, REQ-021.1)

- **Nodes (LC16).** The nodes run in public subnets, because there is no NAT gateway. Their security group accepts nothing from the internet, there is no SSH, and IMDSv2 is required with a hop limit of 1. Pods get AWS access through EKS Pod Identity, not through the node's metadata.
- **EKS API.** Private, plus a public endpoint limited to your allow-listed address, for break-glass reads.
- **Rancher (LC17).** It answers on 443 only, to the allow-list, after single sign-on with MFA. The local admin password sits in Secrets Manager for break-glass use. Infrastructure Design chooses:
  - where the TLS certificate comes from;
  - the sign-in provider;
  - the allow-listed ranges.
- **LC19.** If LC19 sits in the lab layer, its address is reachable only over TLS with authentication, because the Gateway's source addresses cannot be allow-listed.

## SD-8. Inputs and model safety (REQ-054.1)

- **Alert input.** Validated and trimmed at the boundary (BR1.1 to BR1.4). Annotations and unknown labels are dropped.
- **Model instruction.** Fixed, with no incident text (BR5.2). The model has one read-only tool and 3 steps.
- **Tool output.** Stored as data. Only the pod count and names are kept (BR5.6).
- **Flagging.** Flagging instruction-shaped output arrives in u5 (US3.5).

## SD-9. Supply chain (REQ-112.1)

- **Images.** By digest, both in the Fleet bundles and in the runtime image's base.
- **Terraform.** Providers by exact version, with `.terraform.lock.hcl` committed.
- **Helm.** Charts by version.
- **Python.** `uv.lock` with hashes.
- **GitHub Actions.** Any new step is pinned by commit SHA.

Until u2's CI lint exists, each PR is checked with a search of u1's files for `latest` tags and version ranges.

## SD-10. Keys and CI (REQ-152.1)

- **No access keys anywhere.** Workloads use their roles.
- **CI.** CI assumes LC14 through GitHub OIDC. The trust policy is limited to this repository's pull-request and `main` workflows, and the role is read-only (SD-1).
- **Applying.** You apply Terraform from your admin terminal (team practice). No role in this design can apply.
