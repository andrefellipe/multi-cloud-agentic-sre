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
| REQ-110.1 | WHEN the skeleton runs, THE SYSTEM SHALL execute no action outside its catalogue: the Gateway allows only `k8s_read` calls, and the only refusal is the deliberate probe (BR7.2). | Zero disallowed actions in the Gateway log of each demo run | Gateway log for the skeleton demo |
| REQ-110.2 | THE SYSTEM SHALL keep the Gateway's call and denial log for 30 days, in a log group that teardown does not delete, so that each demo or gate run's evidence can be collected afterwards. | 30-day retention | Terraform plan review |
| REQ-111.1 | THE SYSTEM SHALL give the skeleton agent no write tool. Its only write path is the incident ledger, through AgentSession (ADR-007). | The tool catalogue holds exactly one tool, `k8s_read` | Catalogue export; policy unit test |
| REQ-102.1 | THE SYSTEM SHALL give each u1 workload its own role, limited to the named resources. | See the access table below; no wildcard resource on any write action | Until u2: a checklist item in each Terraform PR, where you confirm from the plan that no write action has a `*` resource. u2 replaces it with policy simulation in CI. |
| REQ-030.1 | THE SYSTEM SHALL let only the Managed Prometheus alert manager publish to the lab topic, and only the lab topic invoke the intake. | Topic policy on the workspace's source ARN; function permission on the topic's ARN; the intake also checks the topic (BR1.1) | Terraform plan review; intake unit test |
| REQ-050.1 | THE SYSTEM SHALL give the agent's Rancher user only get, list and watch on pods, pod logs, events, namespaces, deployments, replica sets, services and nodes, and nothing on Secrets. Its token SHALL expire within 30 days and be rotated by you. | All 16 access reviews answer no (BR7.1) | Denial check in your terminal (BR7.4) |
| REQ-103.1 | THE SYSTEM SHALL keep the Slack webhook URL in Secrets Manager (`sre-lab/slack-webhook-url`) and the agent's Rancher token in AgentCore Identity or Secrets Manager. Each is read at the moment of use, never logged, traced or written elsewhere (BR6.4). | No secret in code, configuration, CI variables, logs or traces | Secret scan of the repository and logs; code review |
| REQ-103.3 | THE SYSTEM SHALL encrypt the incident table and every queue at rest, and SHALL refuse connections to the topic and the queues that do not use TLS. AWS-owned or AWS-managed keys are enough, because none of these stores holds a secret; the two secrets keep Secrets Manager's own encryption. | Encryption on and a TLS-only policy on each | Terraform plan review |
| REQ-013.1 | THE SYSTEM SHALL keep both secrets out of the coding agent's reach: its read-only role is refused their values. | `GetSecretValue` with the coding agent's profile returns access denied | Checked on 2026-11-11 for the Slack secret; repeated for the Rancher token |
| REQ-021.1 | THE SYSTEM SHALL serve Rancher only over TLS 1.2 or later, only to allow-listed source ranges, and only after single sign-on with MFA. The local admin account is for break-glass use only, with its password in Secrets Manager. | A connection from outside the allow-list fails; a login without MFA fails | Connection and login tests (AC2.2.1) |
| REQ-020.1 | THE SYSTEM SHALL accept no inbound connection from the internet to the cluster nodes. The nodes SHALL require IMDSv2, and the EKS API SHALL not be open to the whole internet. | Security groups and endpoint settings in the Terraform plan | Terraform plan review |
| REQ-054.1 | THE SYSTEM SHALL pass no alert or incident text to the model; tool output SHALL be stored as data and never treated as instructions (BR5.2, BR5.6). The `k8s_read` response the model sees may carry pod fields beyond names, but the model's only possible action is another read through its one read-only tool, within 3 steps. Flagging instruction-shaped tool output on the incident, the rest of REQ-054, is built in u5 with the Investigator (US3.5). | The skeleton instruction is fixed; one read-only tool | Unit test of the instruction builder; catalogue export |
| REQ-112.1 | THE SYSTEM SHALL pin everything u1 adds: container images by digest, Terraform providers by exact version with the lock file committed, Helm charts by version, Python packages through `uv.lock`, and any GitHub Action by commit SHA. | No floating tag or version range in u1's files | Until u2: a PR checklist item and a search of u1's files for `latest` tags and version ranges before each PR. u2 replaces it with the CI pinning lint. |
| REQ-152.1 | THE SYSTEM SHALL use no long-lived cloud keys. Workloads use their IAM roles, and CI reaches AWS only through GitHub OIDC with a read-only role for `terraform plan`. | No access key in code, configuration or CI | Workflow and role trust-policy review |

## Access per workload (REQ-102.1)

| Workload | May do | On |
|---|---|---|
| Intake function | write and read incident items, conditionally, in one transaction | the incident table only |
| Intake function | send messages | the dead-letter queue only |
| Intake function | hand off a session start (REQ-120.3) | the session-start hand-off only |
| Session starter, whatever NFR Design makes of the hand-off | start a session | the one agent runtime |
| Notifier function | read one secret value | `sre-lab/slack-webhook-url` only |
| Notifier function | read queue attributes | the dead-letter queue only |
| Agent runtime | invoke the model | the Haiku 4.5 inference profile and its underlying models only |
| Agent runtime | call tools | the one Gateway |
| Agent runtime | update incident items, conditionally | the incident table only |
| Gateway | use the Rancher credential | its own credential entry only |
| CI plan role | read-only actions for `terraform plan` | the lab account; no write action |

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
| Exposed admin endpoint | Rancher or the EKS API open to the internet | REQ-021.1; REQ-020.1 |
| Tampered dependency | A floating image tag changes under us | REQ-112.1 |

## Left to Infrastructure Design

- Whether the agent's Rancher token sits in AgentCore Identity or Secrets Manager. This depends on how the Gateway passes credentials, which the Phase 0 spike (ADR-0002) answers.
- The TLS certificate source and the SSO provider for Rancher, and the allow-listed ranges (REQ-021.1).
- Whether the EKS API is private only or allow-listed (REQ-020.1).
