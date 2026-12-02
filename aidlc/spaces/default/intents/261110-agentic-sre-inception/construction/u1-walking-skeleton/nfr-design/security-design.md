# Security design: u1-walking-skeleton

Sources:
- the requirements in `construction/u1-walking-skeleton/nfr-requirements/security-requirements.md`: REQ-110.1, REQ-110.2, REQ-111.1, REQ-102.1, REQ-030.1, REQ-050.1, REQ-103.1, REQ-103.3, REQ-013.1, REQ-021.1, REQ-020.1, REQ-054.1, REQ-112.1, REQ-152.1;
- the stack in `nfr-requirements/tech-stack-decisions.md`;
- the u1 rules in `construction/u1-walking-skeleton/functional-design/functional-spec.md` and `rules.md`, including BR9 (tool gateway) and BR10 (keyless model access);
- the tool catalogue and gateway go/no-go criteria of contract C9 in `inception/contract-design/contract-summary.md`.

Components are named by their IDs in `logical-components.md`. This version follows repository ADR-0013 (move to Azure); the SD numbering is kept.

## SD-1. One managed identity per workload, roles scoped to single resources (REQ-102.1)

Each function app (webhook LC2a, pipeline LC2b, notifier LC9), the hosted agent, the tool gateway and LC19 has its own user-assigned managed identity. The pipeline app's functions (LC2b, LC5, LC20) share its identity, so the rows below for those three are one identity with the union of their roles. Every role assignment is scoped to the one resource named; none is at subscription or resource-group scope. Infrastructure Design confirms that the hosted agent can run under its own identity and that its invoke role can be scoped to LC6 alone.

| Identity | Role | Scope | Notes |
|---|---|---|---|
| Intake webhook (LC2a) | Azure Service Bus Data Sender | LC1 queue only | Sends only after the Entra token check (SD-2) |
| Intake consumer (LC2b) | Azure Service Bus Data Receiver | LC1 queue only | Receives, completes and dead-letters |
| Intake consumer (LC2b) | Cosmos DB data-plane role limited to reading and writing items | the LC3 container only | ETag-checked transactional batches; no delete of the container, no query across partitions needed for writes |
| Intake consumer (LC2b) | Azure Service Bus Data Sender | LC4 queue only | |
| Session starter (LC5) | Azure Service Bus Data Receiver | LC4 queue only | |
| Session starter (LC5) | Cosmos DB item read | the LC3 container only | Checks the incident before a start (BR4.4, BR6.6) |
| Session starter (LC5) | the role that invokes a Foundry hosted agent | LC6 only | Infrastructure Design names the exact role |
| Recovery sweep (LC20) | Cosmos DB item read, query and write; Azure Service Bus Data Sender | the LC3 container; LC4 only | It queries open and investigating incidents across partitions |
| Hosted agent (LC6) | Cognitive Services User | LC21 only | Calls only the deployment named in configuration (BR10.2) |
| Hosted agent (LC6) | the tool gateway's caller role or subscription | LC7 only | SD-3 |
| Hosted agent (LC6) | Cosmos DB item read and write | the LC3 container only | The ledger library's writes (ADR-007) |
| Notifier (LC9) | Key Vault Secrets User | LC11 secret only | |
| Notifier (LC9) | Monitoring Reader | the Service Bus namespace only | For the dead-letter count and age in the notice |
| Tool gateway (LC7) | Key Vault Secrets User | the Rancher token secret only | SD-4 |
| Kubernetes read server (LC19) | none in Azure | n/a | It accepts calls only from the tool gateway (SD-3), by network rule or by a credential the gateway presents; the spike settles which |
| CI plan identity (LC14) | Reader, plus read access to the Terraform state | the lab subscription; the state storage | No write action outside the state lock |

Every identity may also write its own logs, metrics and traces. Until u2 adds a CI check, each Terraform PR carries a checklist line where you confirm from the plan that every workload role assignment is scoped to a single resource.

## SD-2. Who may send what (REQ-030.1)

- **Alerts into LC2a.** The LC13 action group calls the webhook as a secure webhook with Entra authentication, for the intake's app registration. That registration requires app-role assignment and grants its role only to the Azure Monitor service principal, so a token without that role is refused. LC2a validates the token's issuer, audience and role, returns 401 for anything else, and logs it. Because the Azure Monitor service principal is shared, LC2a also accepts only notifications whose alert rule ID belongs to this subscription's LC13 rule groups. It enqueues to LC1 and returns success only after the enqueue; a failed enqueue returns 503 (contract C1).
- **Alerts into LC9.** LC10 calls the notifier the same way, with its own app registration and the same checks.
- **LC1 and LC4 queues.** Only the identities in SD-1 hold sender roles. Shared access keys are disabled on the namespace (local authentication off), so only Entra identities can send or receive.
- **LC10 operations action group.** Fired only by this subscription's alert rules.

## SD-3. Agent to tool gateway (REQ-111.1, REQ-110.1, BR9)

- **Product.** Chosen by the gateway spike against contract C9's go/no-go criteria (BR9.1). Azure API Management is tried first; if it fails, the fallback in C9 applies.
- **Inbound to the gateway.** The gateway accepts calls only with an Entra token issued to the hosted agent's identity (LC6), validated by the gateway; no client secret exists. Infrastructure Design confirms how the chosen product validates it.
- **Catalogue.** The catalogue holds exactly one tool, `k8s_read`, with get, list and watch only and no Secrets (C9). Anything else is refused with `not_in_catalogue` and logged (BR7.2, BR9.3).
- **No path around it.** Only the gateway's identity can read the Rancher token (SD-4), and LC19 accepts calls only from the gateway. A direct call from the agent's identity fails, and the verification records it (BR9.2, S16).
- **Denial and call log.** Kept 30 days in the permanent Log Analytics workspace (REQ-110.2), so each demo's evidence can be collected afterwards.

## SD-4. Gateway to the cluster, and the Rancher token (REQ-050.1, REQ-103.1)

The agent's Rancher user is `sre-agent`, with the `agent-readonly` role:
- get, list and watch on pods, pod logs, events, namespaces, deployments, replica sets, services and nodes;
- nothing on Secrets;
- no write verb.

Its API token expires within 30 days, and you rotate it. It lives in Key Vault, readable only by the tool gateway's identity, which reads it at call time (or LC19 reads it at start-up with its own identity, if the spike shows the gateway cannot pass it). Either way, no workload other than its reader, and not the coding agent (REQ-013.1), can read the token.

## SD-5. Secrets (REQ-103.1, REQ-013.1)

- **Read at the moment of use.** The Slack URL (LC11) is read by the notifier at send time. It is kept in memory only for that send, and never logged, traced or returned (BR6.4).
- **Never logged.** Logging uses an allow-list of fields (`observability-design.md`), so a secret cannot reach a log by accident.
- **Out of the coding agent's reach.** The coding agent's read-only Azure identity holds no Key Vault data-plane role, so `az keyvault secret show` is refused for both secrets. This is checked once the vault exists, and again after any role change.
- **No model key.** Key authentication is off on LC21; the hosted agent uses its managed identity's Entra token (BR10.1).

## SD-6. Encryption and transport (REQ-103.3)

| Store or path | At rest | In transit |
|---|---|---|
| LC3 incident store | Microsoft-managed key | TLS 1.2 or later; Entra auth only (local auth off) |
| LC1, LC4 queues | Microsoft-managed key | TLS 1.2 or later; Entra auth only |
| LC11 secret, Rancher token | Key Vault encryption | TLS |
| LC21 Foundry | Microsoft-managed key | TLS; Entra auth only |
| Rancher (LC17) | disk encryption on | TLS 1.2 or later (REQ-021.1) |
| Tool gateway to LC19 | n/a | TLS; certificate checked |

## SD-7. Network (REQ-020.1, REQ-021.1)

- **Nodes (LC16).** The node pool has no public IPs, and the NSGs accept nothing from the internet; there is no SSH. Outbound uses the AKS load balancer, not a NAT gateway. Pods reach Azure through workload identity, not through the node's identity.
- **AKS API.** Restricted to authorized IP ranges (your allow-listed address), or private; AKS local accounts are disabled and cluster access uses Entra ID.
- **Rancher (LC17).** It answers on 443 only, to the allow-list, after single sign-on with MFA. The local admin password sits in Key Vault for break-glass use. Infrastructure Design chooses:
  - where the TLS certificate comes from;
  - the sign-in provider;
  - the allow-listed ranges.
- **LC19.** If LC19 sits in the lab layer, its address is reachable only over TLS, and only from the tool gateway.

## SD-8. Inputs and model safety (REQ-054.1)

- **Alert input.** Validated and trimmed at the boundary (BR1.1 to BR1.4). Annotations and unknown labels are dropped.
- **Model instruction.** Fixed, with no incident text (BR5.2). The model has one read-only tool and 3 steps.
- **Tool output.** Stored as data. Only the pod count and names are kept (BR5.6).
- **Flagging.** Flagging instruction-shaped output arrives in u5 (US3.5).

## SD-9. Supply chain (REQ-112.1)

- **Images.** By digest, both in the Fleet bundles and in the hosted agent's image.
- **Terraform.** `azurerm` and `azapi` providers by exact version, with `.terraform.lock.hcl` committed; preview API versions named exactly.
- **Helm.** Charts by version.
- **Python.** `uv.lock` with hashes; `agent-framework-anthropic` (prerelease) by exact version.
- **GitHub Actions.** Any new step is pinned by commit SHA.

Until u2's CI lint exists, each PR is checked with a search of u1's files for `latest` tags and version ranges.

## SD-10. Keys and CI (REQ-152.1)

- **No keys or client secrets anywhere.** Workloads use their managed identities.
- **CI.** CI signs in as LC14 through GitHub OIDC and an Entra federated credential. The federated credential's subject is limited to this repository's pull-request and `main` workflows, and the role is read-only (SD-1).
- **Applying.** You apply Terraform from your own terminal (team practice). No identity in this design can apply.
