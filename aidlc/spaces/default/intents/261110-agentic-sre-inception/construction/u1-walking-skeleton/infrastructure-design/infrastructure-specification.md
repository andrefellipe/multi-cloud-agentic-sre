# Infrastructure specification: u1-walking-skeleton

Sources:
- the NFR design in `construction/u1-walking-skeleton/nfr-design/`: `performance-design.md`, `security-design.md`, `scalability-design.md`, `reliability-design.md`, `observability-design.md` and `logical-components.md`, whose component IDs (LC1 to LC19) are used here;
- the components in `inception/domain-design/components.md`;
- the workflows in `construction/u1-walking-skeleton/functional-design/functional-spec.md`;
- the contracts in `inception/contract-design/contract-summary.md`;
- your answers in `infrastructure-design-questions.md` (Q1 to Q4).

## Deployment

| Facet | Choice | Rationale |
|---|---|---|
| Region and zones | `us-east-1`, two Availability Zones | Team practice; two zones are the minimum for EKS and the load balancers |
| Compute model | Hybrid. Lambda for the intake, the session starter and the notifier. AgentCore Runtime for the session. EKS for the demo. One EC2 instance with K3s for Rancher | Units Generation Q4; the NFR design PD-1 to PD-3 |
| Network | One VPC, two public subnets, an internet gateway, no NAT gateway | REQ-020; nodes and the Rancher host reach the internet through their own public addresses, and their security groups accept nothing from it (SD-7) |
| Rancher access | An internet-facing Application Load Balancer for you, with a security group open only to your allow-listed addresses. An internal load balancer for clients inside the VPC (the cluster's agents and the Kubernetes read server). Both use the same AWS certificate for `rancher.<your domain>`, and both re-encrypt to Rancher on port 443 | Q1, Q4, REQ-021. Inside the VPC, the internal one is needed because traffic from nodes to the public load balancer would arrive from their changing public addresses, which an allow-list cannot hold |
| Name resolution | The public zone of your new domain holds `rancher.<your domain>`, pointing at the public load balancer. A private zone for `rancher.<your domain>`, tied to the VPC, points the same name at the internal load balancer | Split horizon: one name and one certificate, two paths |
| Sign-in to Rancher | An Amazon Cognito user pool with MFA required (authenticator app), holding only your user, connected to Rancher's Cognito sign-in | Q2, REQ-021 |
| Grafana | Amazon Managed Grafana, signing in through IAM Identity Center, in the permanent layer | Q3 |
| Storage | DynamoDB on demand (LC3); SQS (LC4, LC8); encrypted EBS for nodes and the Rancher host | SC-2, SC-3, SD-6 |
| Environments | One lab environment. No staging or production | Team practice |
| Infrastructure as code | Terraform, AWS provider pinned to an exact version. The provider covers AgentCore Runtime, Gateway and Gateway targets with `aws_bedrockagentcore_*` resources. Four root modules under `infra/aws` (next table) | Team practice; REQ-131.1 |
| Sizing | Two EKS nodes, t4g.large (Graviton, 8 GiB). Rancher host t3.large, matching the spike. Lambda sizes as in PD-3 | Cost estimate below; t3.large nodes if a demo image lacks an arm64 build |

## Root modules and apply order

| Root | Holds | State | Applied by you | Torn down |
|---|---|---|---|---|
| `infra/aws/bootstrap` | The Terraform state bucket and its policy | Created with local state, then moved into the bucket it created (`terraform init -migrate-state`), so it is not left only on your machine | Once | Never |
| `infra/aws/permanent` | LC1 to LC14, plus the certificate, the Cognito pool, Managed Grafana, the agent runtime and the Gateway itself | Remote, in the state bucket | After any change to it | Never |
| `infra/aws/lab` | LC15 to LC17, both load balancers, the private zone, the DNS record, and the Gateway's `k8s_read` target, which must follow LC19 wherever it runs | Remote | Each rebuild | Each teardown |
| `infra/aws/dashboards` | The Grafana dashboard from `platform/dashboards/` | Remote | When the dashboard changes, with a short-lived Grafana token in your shell | Never |
| Rancher configuration script | After `lab` is up: registers EKS in Rancher, points Fleet at `platform/` on `main`, configures Cognito sign-in, creates the `sre-agent` user, role and token, and writes the token to its store | No Terraform state; idempotent | Each rebuild | With the lab |

- **The Rancher configuration is a script, not Terraform.** Otherwise the agent's token would sit in Terraform state, which CI's plan role can read (REQ-103.1).
- **The Gateway's target is in the lab layer.** The Gateway is permanent, but its target is created and destroyed with the lab, so it always points at the read server that exists.
- **Your personal values are read from the account, not from Git.** Your allow-listed addresses, your Cognito email and your Identity Center user ID are private but not secret. They live as plain-text SSM parameters that you create once: `/sre-lab/allowlist-cidrs`, `/sre-lab/cognito-user-email` and `/sre-lab/idc-user-id`. Terraform reads them with data sources, so CI plans with the same values you apply with, and none of them reaches the repository.

## Infrastructure services

| Service | Role | Configuration | Notes |
|---|---|---|---|
| SNS lab topic (LC1) | queue (fan-in) | Standard topic; publish only by the Prometheus workspace; TLS-only | SD-2 |
| Lambda intake (LC2) | compute | Python 3.13, arm64, 512 MB, 60 s; asynchronous retries 2, maximum event age 10 minutes, on-failure destination LC8 | Reserved concurrency of 10 once your quota allows (SC-1) |
| DynamoDB incident table (LC3) | database | On demand; point-in-time recovery 35 days; deletion protection; time-to-live on inbound-event items; AWS-owned key | SC-2, RD-4 |
| SQS session-start queue (LC4) | queue | Visibility 30 s; retention 1 day; redrive to LC8 after 3 receives; SSE-SQS; TLS-only | SC-3 |
| Lambda session starter (LC5) | compute | 256 MB, 25 s; queue mapping with batch size 1 and maximum concurrency 3 | Reserved 5 after the quota increase |
| AgentCore Runtime (LC6) | compute | Public network mode; its own role (SD-1); observability on. Deployed as code if the pinned provider supports a code artifact for the runtime, otherwise as an arm64 image in ECR. Code Generation checks the provider's schema and picks | PD-2 |
| AgentCore Gateway (LC7) | API gateway for tools | Permanent layer. Inbound signed with the runtime's AWS identity, or an OAuth client in the Cognito pool if that is not offered; call log 30 days | SD-3, REQ-110.2 |
| Gateway target `k8s_read` | API gateway for tools | Lab layer, recreated on each rebuild against the current LC19 endpoint | Keeps the permanent Gateway from pointing at a server that was torn down |
| Agent's Rancher token store | secrets | AgentCore Identity API-key credential, or the Secrets Manager secret `sre-lab/rancher-agent-token`, as ADR-0002 decides (SD-4). Written by the Rancher configuration script on each rebuild, so the token is replaced every night, well inside its 30-day expiry. Readable only by the Gateway or LC19, and refused to the coding agent's read-only role | REQ-050.1, REQ-103.1, REQ-013.1 |
| SQS dead-letter queue (LC8) | queue | Retention 14 days; SSE-SQS; TLS-only | RD-4 |
| Lambda notifier (LC9) | compute | 256 MB, 30 s; triggered by LC10 | SD-5 |
| SNS operations alarm topic (LC10) | queue | Publish only by this account's CloudWatch alarms | SD-2 |
| Slack secret (LC11) | secrets | Exists: `sre-lab/slack-webhook-url`, created by you; Terraform reads it by name and never manages its value | REQ-103.1 |
| CloudWatch (LC12) | monitoring | Namespace `SreLab/Skeleton`; alarms in `monitoring-design.md`; log retention 14, 30 and 3 days | OD-2 to OD-4 |
| Managed Prometheus (LC13) | metrics and alerting | One workspace; alert manager routed to LC1 and grouped by `service` and `alertname` (PD-4); rule groups in Terraform | Alert rules here, not in Fleet (`logical-components.md`) |
| IAM CI plan role (LC14) | identity | Trusted through GitHub OIDC for this repository's pull requests and `main`; read-only, plus reading state | `cicd-pipeline.md` |
| VPC and subnets (LC15) | network | `10.40.0.0/16`; two public subnets; no NAT gateway | Lab layer |
| EKS (LC16) | compute | Newest Kubernetes version in standard support at plan time; private API plus public access for your allow-list only; add-ons VPC CNI, CoreDNS, kube-proxy and the Pod Identity agent; managed node group of two t4g.large, IMDSv2 with a hop limit of 1 | SD-7 |
| Rancher host (LC17) | compute | t3.large, Ubuntu 24.04; K3s and Rancher at pinned versions, installed at boot; 30 GiB encrypted volume; no SSH, admin through Session Manager; security group open on 443 only to the two load balancers | Q4 |
| Public and internal load balancers | load balancer | HTTPS 443 with the ACM certificate and a TLS 1.2-or-later policy; target Rancher on 443. Health check on Rancher's `/healthz`, which Code Generation checks against the pinned Rancher version. If that path answers only for its host name, the health check uses a path or port that answers without one | Q4, SD-6 |
| ACM certificate | TLS | `rancher.<your domain>`, validated through DNS, renews itself; in the permanent layer | Q4 |
| Route 53 | dns | Public zone from your domain registration, read by name; private zone `rancher.<your domain>` in the lab layer | Q1 |
| Cognito user pool | identity | MFA required (authenticator app); only your user; one app client for Rancher, whose callback is on `rancher.<your domain>`; permanent layer | Q2 |
| Managed Grafana | dashboards | IAM Identity Center sign-in; data sources Managed Prometheus and CloudWatch through its service role; you as admin | Q3 |
| Kubernetes read server (LC19) | tool server | Placement decided with ADR-0002 (below) | Blocks u1's fourth PR only |
| State bucket | storage | Versioned; SSE-S3; public access blocked; TLS-only; denies object reads to the coding agent's read-only role, because state can hold configuration secrets | Bootstrap root |

### Where the Kubernetes read server runs (LC19), after ADR-0002

The Phase 0 spike decides between `rancher-ai-mcp` and a generic Kubernetes MCP server. It also decides how the Gateway passes credentials (SD-4). Two placements fit the rest of this design:

| Placement | How the Gateway reaches it | Extra cost at lab hours | Trade-off |
|---|---|---|---|
| A second AgentCore Runtime in VPC mode, hosting the MCP server | as a Runtime-hosted MCP target, over OAuth machine-to-machine through the Cognito pool | about US$11 a month for the VPC endpoints it needs without a NAT gateway | Nothing exposed to the internet; it reaches Rancher through the internal load balancer |
| In the EKS cluster, deployed by Fleet, behind its own public TLS endpoint | an HTTPS target with OAuth | about US$3 a month for one more load balancer | The endpoint is public, protected by TLS and OAuth, because the Gateway's addresses cannot be allow-listed |

Code Generation for the fourth PR uses the one ADR-0002 records.

## Shared infrastructure

| Shared resource | Owner unit | Consumer units | Access boundary |
|---|---|---|---|
| Incident table (LC3) | u1 | u5, u6, u7 | Only through the ledger library, with conditional writes (ADR-002) |
| Agent runtime (LC6) | u1 | u5, u6, u7 | One process for all agents (Units Generation Q4); each unit adds its roles to the code |
| Gateway (LC7) | u1 | u5 (more read targets), u6 (GitHub tools, behind `writes_enabled`), u7 (kill switch) | Catalogue and policy changes are safety-relevant (contract C9) |
| Notifier (LC9) and Slack secret (LC11) | u1 | u4 (free-text kinds through the sanitizer) | Contract C7 |
| Dead-letter queue (LC8) | u1 | u7 (webhook failures) | Replay script recognises each shape |
| Managed Prometheus (LC13) and Grafana | u1 | u5 (metric reads), all (dashboards) | Read-only for agents through the Gateway |
| State bucket and CI plan role (LC14) | u1 | every unit's Terraform | Read-only role; you apply |

## Cost estimate

At about 110 lab hours a month (the basis of REQ-130.1), with your answers:

| Item | Estimate |
|---|---|
| Estimate from `nfr-requirements/scalability-requirements.md` | about US$55 |
| Managed Grafana, one active editor (Q3) | US$9 |
| Two load balancers at lab hours (Q4, and the internal path above) | about US$6 |
| Domain registration (Q1), spread monthly, plus two hosted zones | about US$2 |
| **Total** | **about US$72 a month** |

This is above the US$60 that REQ-130.1 first stated, because of these answers. The target change is recorded in two places:
- REQ-130.1 in `nfr-requirements/scalability-requirements.md` now reads about US$75, naming these choices as the reason;
- u1's first PR adds an ADR in `docs/adr/`, recording the lab's cost envelope and the choices behind it.

Left running all month, the lab layer would still cost about US$250.

## What you need to do before the first apply

| Item | Why | When |
|---|---|---|
| Register the domain in Route 53 (Q1) | The certificate and both DNS records hang off it | Before u1's first Terraform PR is applied |
| Request a Lambda concurrency limit of 1,000 through Service Quotas | The account allows 10 today (SC-1) | Before the burst test |
| Create a read-only deploy key for this repository, and store its private half in Secrets Manager | Fleet must read `platform/` from a private repository | Before the Rancher configuration script first runs |
| Create the three SSM parameters `/sre-lab/allowlist-cidrs`, `/sre-lab/cognito-user-email` and `/sre-lab/idc-user-id`, as plain strings, and update the first when your address changes | They must not be committed, because the repository goes public in Phase 7, and CI needs them to plan | Once, before u1's first Terraform PR |
| After the CI jobs in `cicd-pipeline.md` exist, add them to the `main` ruleset's required checks | Only you can change the ruleset | After u1's CI PR merges |
