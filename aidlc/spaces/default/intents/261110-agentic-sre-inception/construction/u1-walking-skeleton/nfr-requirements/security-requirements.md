# Security requirements: u1-walking-skeleton

Sources:
- the safety and security requirements in `inception/requirements-analysis/requirements.md` (REQ-013, REQ-020, REQ-021, REQ-030, REQ-050, REQ-054, REQ-102, REQ-103, REQ-110, REQ-111, REQ-112, REQ-152);
- the contracts in `inception/contract-design/contract-summary.md` (C1 topic restriction, C9 tool catalogue);
- the u1 design in `construction/u1-walking-skeleton/functional-design/functional-spec.md` and `rules.md` (BR1.1, BR5.2, BR5.5, BR6.4, BR7.1 to BR7.4, BR8.3);
- the current stack in `aidlc/spaces/default/codekb/multi_cloud_agentic_SRE/technology-stack.md`.

Each ID inherits the requirement it details and adds a sub-number. Data classification: the skeleton holds alert labels, incident records and pod names. None of it is personal or secret data (assumption A2 in `requirements.md`). The only secrets are the Slack webhook URL and the agent's Rancher token.

## Requirements

| ID | Requirement (EARS) | Measure | Verified by |
|---|---|---|---|
| REQ-110.1 | WHEN the skeleton runs, THE SYSTEM SHALL execute no action outside its catalogue: the tool gateway allows only `k8s_read` calls, and the only refusals are the deliberate probes (BR7.2, BR9.2). | Zero disallowed actions in the tool gateway's log of each demo run | The tool gateway's log for the skeleton demo |
| REQ-110.2 | THE SYSTEM SHALL keep the tool gateway's call and denial log for 30 days, in a Log Analytics workspace in the permanent layer, which teardown does not delete, so that each demo or gate run's evidence can be collected afterwards. | 30-day retention on that workspace or table | Terraform plan review |
| REQ-111.1 | THE SYSTEM SHALL give the skeleton agent no write tool. Its only write path is the incident ledger, through AgentSession (ADR-007). | The tool catalogue holds exactly one tool, `k8s_read` | Catalogue export; policy unit test |
| REQ-102.1 | THE SYSTEM SHALL give each u1 workload its own managed identity, with Azure role assignments scoped to the named resources only. | See the access table below; no role assignment at subscription or resource-group scope for a workload | Until u2: a checklist item in each Terraform PR, where you confirm from the plan that every workload role assignment is scoped to a single resource. u2 replaces it with a CI check of the role assignments. |
| REQ-030.1 | THE SYSTEM SHALL accept alerts only from the lab's alert action group: the intake's HTTP trigger validates an Entra token issued to the action group's identity for the intake's app registration, and only the intake identity may send to the Service Bus queue "alerts". | Token validation in the intake; the action group's webhook set to use Entra authentication; the only sender role on the queue held by the intake (BR1.1) | Terraform plan review; intake unit test with a missing, foreign and valid token |
| REQ-050.1 | THE SYSTEM SHALL give the agent's Rancher user only get, list and watch on pods, pod logs, events, namespaces, deployments, replica sets, services and nodes, and nothing on Secrets. Its token SHALL expire within 30 days and be rotated by you. | All 16 access reviews answer no (BR7.1) | Denial check in your terminal (BR7.4) |
| REQ-103.1 | THE SYSTEM SHALL keep the Slack webhook URL (`slack-webhook-url`) and the agent's Rancher token in Azure Key Vault. The Rancher token is readable only by the tool gateway's identity (BR9.2); the Slack URL only by the notifier's. Each is read at the moment of use, never logged, traced or written elsewhere (BR6.4). | No secret in code, configuration, CI variables, logs or traces | Secret scan of the repository and logs; code review |
| REQ-103.3 | THE SYSTEM SHALL encrypt the incident store and every queue at rest, and SHALL refuse connections to them that do not use TLS 1.2 or later. Microsoft-managed keys are enough, because none of these stores holds a secret; the two secrets keep Key Vault's own encryption. Key authentication is off on Cosmos DB, Service Bus and Foundry; access is by Entra ID only. | Encryption on and a TLS-only policy on each | Terraform plan review |
| REQ-013.1 | THE SYSTEM SHALL keep both secrets out of the coding agent's reach: its read-only Azure identity holds no Key Vault data-plane role, so it is refused their values. | `az keyvault secret show` with the coding agent's Azure CLI login returns Forbidden for each secret | Checked once the vault and the coding agent's identity exist; repeated after any role change |
| REQ-021.1 | THE SYSTEM SHALL serve Rancher only over TLS 1.2 or later, only to allow-listed source ranges, and only after single sign-on with MFA. The local admin account is for break-glass use only, with its password in Azure Key Vault. | A connection from outside the allow-list fails; a login without MFA fails | Connection and login tests (AC2.2.1) |
| REQ-020.1 | THE SYSTEM SHALL accept no inbound connection from the internet to the AKS nodes or the Rancher VM's management ports: no public IP on node pools, network security groups that deny internet inbound except the allow-listed Rancher HTTPS port, and the AKS API server restricted to authorized IP ranges (or private). AKS local accounts SHALL be disabled, with Entra ID integration for cluster access. | Node pool, NSG and AKS API server settings in the Terraform plan | Terraform plan review |
| REQ-054.1 | THE SYSTEM SHALL pass no alert or incident text to the model; tool output SHALL be stored as data and never treated as instructions (BR5.2, BR5.6). The `k8s_read` response the model sees may carry pod fields beyond names, but the model's only possible action is another read through its one read-only tool, within 3 steps. Flagging instruction-shaped tool output on the incident, the rest of REQ-054, is built in u5 with the Investigator (US3.5). | The skeleton instruction is fixed; one read-only tool | Unit test of the instruction builder; catalogue export |
| REQ-112.1 | THE SYSTEM SHALL pin everything u1 adds: container images by digest, Terraform providers by exact version with the lock file committed, Helm charts by version, Python packages through `uv.lock`, and any GitHub Action by commit SHA. | No floating tag or version range in u1's files | Until u2: a PR checklist item and a search of u1's files for `latest` tags and version ranges before each PR. u2 replaces it with the CI pinning lint. |
| REQ-152.1 | THE SYSTEM SHALL use no long-lived cloud keys. Workloads use their managed identities, and CI reaches Azure only through GitHub OIDC and an Entra federated credential with a read-only role for `terraform plan`. | No access key or client secret in code, configuration or CI | Workflow, federated credential and role assignment review |

## Access per workload (REQ-102.1)

Every grant is an Azure role assignment to the workload's own managed identity, scoped to the single resource named.

| Workload | May do (role) | On |
|---|---|---|
| Intake webhook function | send messages (Azure Service Bus Data Sender) | the queue "alerts" only |
| Intake consumer function | receive and complete messages, and read the dead-letter sub-queue (Azure Service Bus Data Receiver) | the queue "alerts" only |
| Intake consumer function | read and write incident items, conditionally, in one transactional batch (a Cosmos DB data-plane role limited to read and write items) | the incident container only |
| Intake consumer function | invoke a session start (REQ-120.3) | the one Foundry hosted-agent deployment only |
| Recovery sweep function | read and write incident items; invoke a session start | the incident container; the hosted-agent deployment |
| Notifier function | read one secret value (Key Vault Secrets User) | `slack-webhook-url` only |
| Notifier function | read the dead-letter count (Monitoring Reader) | the Service Bus namespace only |
| Hosted agent | call the model (Cognitive Services User) | the lab's Foundry resource only; Haiku 5.5 is the only deployment the skeleton names |
| Hosted agent | call tools | the tool gateway only |
| Hosted agent | update incident items, conditionally | the incident container only |
| Tool gateway | read the Rancher credential (Key Vault Secrets User) | the Rancher token secret only |
| CI plan identity | read-only actions for `terraform plan` (Reader, plus reading the Terraform state) | the lab subscription; no write action |

Every workload may also write its own logs, metrics and traces. Nothing else is granted.

## Threats considered

| Threat | Example | Control |
|---|---|---|
| Spoofed alert | Someone publishes a fake alert to start sessions | REQ-030.1; BR1.1 |
| Replayed alert | A captured message is sent again | Idempotency (BR2.2) |
| Injection through alert text | A label or annotation carries instructions | Annotations dropped (BR1.4); no incident text reaches the model (REQ-054.1) |
| Stolen agent token | The Rancher token leaks | Read-only role with no Secrets (REQ-050.1); 30-day expiry; custody (REQ-103.1) |
| Agent does more than read | A prompt makes the model attempt a write | One tool in the catalogue (REQ-111.1); Rancher role refuses writes (REQ-050.1) |
| Coding agent reads a secret | The coding agent's session fetches the token | REQ-013.1; the denial check runs in your terminal (BR7.4) |
| Runaway spend | A loop of sessions or model calls | Step cap of 3 (BR5.3); one session per incident (BR4.4); intake concurrency cap (`scalability-requirements.md`) |
| Exposed admin endpoint | Rancher or the AKS API server open to the internet | REQ-021.1; REQ-020.1 |
| Tool reached around the gateway | The agent's identity calls the Rancher target directly | Only the gateway's identity can read the Rancher token (REQ-103.1, BR9.2) |
| Tampered dependency | A floating image tag changes under us | REQ-112.1 |

## Left to Infrastructure Design

- How the tool gateway passes the Rancher token from Key Vault to the Rancher target. The gateway spike (BR9.1) answers it.
- The TLS certificate source and the SSO provider for Rancher, and the allow-listed ranges (REQ-021.1).
- Whether the AKS API server is private or restricted to authorized IP ranges (REQ-020.1).
- The exact Cosmos DB data-plane role definition (built-in Data Contributor, or a custom role limited to item read and write).
