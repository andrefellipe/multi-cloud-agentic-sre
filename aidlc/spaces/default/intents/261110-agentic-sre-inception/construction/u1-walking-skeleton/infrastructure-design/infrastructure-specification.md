# Infrastructure specification: u1-walking-skeleton

This version is for Azure. It follows repository ADR-0013 (move to Azure, with Claude on Microsoft Foundry) and replaces the AWS version. Sources:
- the NFR design in `construction/u1-walking-skeleton/nfr-design/`: `performance-design.md`, `security-design.md`, `scalability-design.md`, `reliability-design.md`, `observability-design.md` and `logical-components.md`, whose component IDs (LC1 to LC21) are used here;
- the requirements in `construction/u1-walking-skeleton/nfr-requirements/`, including `tech-stack-decisions.md`;
- the workflows in `construction/u1-walking-skeleton/functional-design/functional-spec.md` and the rules in `rules.md` (BR8 to BR10);
- the contracts in `inception/contract-design/contract-summary.md` (C1, C3, C4, C9);
- `docs/adr/0013-move-to-azure-with-claude-on-foundry.md`, `docs/evidence/azure-model-test/result.md` and `tools/spikes/azure-model-test/README.md`;
- your answers in `infrastructure-design-questions.md`: Q1 (a domain you own), Q3 (a managed Grafana), Q5 (delegate `lab.<your domain>` to Azure DNS) and Q6 (Entra ID with MFA).

Prices and product facts that came from outside the repository are marked as estimates and listed under "Sources" at the end.

## Deployment

| Facet | Choice | Rationale |
|---|---|---|
| Region | East US 2, no availability zones | ADR-0013: the Claude deployments are in East US 2. Placing resources without zones avoids the zone restrictions Phase 0 hit in East US; a lab needs no zone redundancy |
| Compute model | Hybrid: Azure Functions on Flex Consumption for the intake, starter, sweep and notifier; a Foundry hosted agent for the session; AKS for the demo; one Linux VM with K3s for Rancher | Units Q5; PD-1 to PD-3 |
| Network | One virtual network `vnet-sre-lab`, `10.40.0.0/16`, in the lab layer. Subnets: `snet-aks` `10.40.0.0/22` and `snet-rancher` `10.40.8.0/24`. No NAT gateway. AKS reaches out through its own Standard load balancer; the Rancher VM through its public IP | BR8.1, REQ-020.1 |
| Serverless network | The function apps and the hosted agent run outside the virtual network. They reach Cosmos DB, Service Bus, Key Vault and Foundry on public endpoints, with Entra-only authentication and TLS 1.2 or later | PD-3. Private endpoints would need DNS zones and a VNet-integrated plan, adding cost and moving parts the lab does not need. The control is identity, not network |
| Rancher access | The Rancher VM has one Standard static public IP. Its NSG allows 443 only from your allow-listed ranges and from AKS's outbound IP; everything else inbound is denied. The one exception depends on the gateway spike: LC19's port may be opened to the `AzureCloud.EastUS2` service tag (see "The read server"). No SSH: admin is through `az vm run-command` | REQ-021.1, REQ-020.1. Rancher's in-cluster agents dial out to Rancher, so AKS's outbound IP is the only other source |
| Name and certificate | `rancher.lab.<your domain>` in the Azure DNS zone `lab.<your domain>`, delegated from Route 53 (Q5). A Let's Encrypt certificate is issued through a DNS-01 check and kept in Key Vault across rebuilds (see "Rancher" below) | Q1, Q5; REQ-021.1 |
| Sign-in | Microsoft Entra ID with MFA, for Rancher and Grafana (Q6). Details under "Rancher" | REQ-021.1 |
| Grafana | Azure Managed Grafana, Standard X1, **in the lab layer** | Q3. The Essential tier no longer accepts new workspaces, and Standard bills by the hour, so REQ-131.1 puts it with the other hourly resources. See "Cost estimate" for the alternative |
| Storage | Cosmos DB serverless (LC3); Service Bus (LC1, LC4, LC8); managed disks for nodes and the Rancher VM, encrypted at rest with platform keys; one storage account for Terraform state, one per function app for host storage | SC-2, SC-3, SD-6 |
| Environments | One lab environment. No staging or production | Team practice |
| Infrastructure as code | Terraform, two root modules under `infra/azure` (next section). Providers: `azurerm`, `azapi` and `azuread`, each pinned to an exact version with `.terraform.lock.hcl` committed. As of 2026-12-01 the newest releases are `azurerm` 5.15.0, `azapi` 2.14.0 and `azuread` 3.10.0; Code Generation pins exact versions and checks each resource's schema against them | Team practice; ADR-0013; SD-9. `azuread` is needed for the app registrations that SD-2's secure webhooks and the Rancher sign-in require |
| Sizing | AKS: two nodes, `Standard_D2as_v5` (2 vCPUs, 8 GiB, AMD, x86-64), 64 GiB managed OS disks. Rancher VM: `Standard_D2as_v5` with a 64 GiB Standard SSD. Function apps: 512 MB instances. Hosted agent: 0.5 vCPU, 1 GiB | See the reasoning below and the cost estimate |

### Why `Standard_D2as_v5`, and the quota check

- **Size.** Two nodes of 8 GiB match the AWS design (two `t4g.large`), which ran the OpenTelemetry Demo at its lowest load. Rancher on K3s for one small cluster fits in 8 GiB.
- **Family.** `D2as_v5` is the cheapest x86-64 size here with 8 GiB, at about US$0.086 an hour (estimate). It needs no arm64 images.
- **Phase 0 findings.** This subscription had a B-series quota of 0, and some Dsv3 sizes had zone restrictions in East US. So B-series is not used, the lab places VMs without zones, and the quota is checked before the first apply. The commands are under "Before the first apply". The lab needs 6 vCPUs in the DASv5 family.
- **Fallbacks, in order:**
  1. `Standard_D2as_v6`, about US$0.091 an hour (estimate);
  2. `Standard_D2s_v5`, about US$0.096 an hour (estimate);
  3. `Standard_D2ps_v5` (Arm), about US$0.077 an hour (estimate), only if every demo image has an arm64 build.

## Root modules and layers

| Root or step | Holds | State | Applied by you | Torn down |
|---|---|---|---|---|
| `infra/azure/bootstrap.sh` (a script, not a root) | Resource group `rg-sre-lab-state`; the state storage account (shared keys off, versioning and soft delete on); the App Configuration store (Free tier, local auth off) with your private values; the CI plan identity and its federated credentials | none; idempotent | Once | Never |
| `infra/azure/permanent` | LC1 to LC14, LC20, LC21 and everything else with no hourly charge: Key Vault, the DNS child zone and its challenge record, Log Analytics, both Application Insights, the Azure Monitor workspace and its data collection rule, both action groups, all alert rules, the container registry, the Foundry resource, project and Claude deployments, the tool gateway if it has no hourly charge, the user-assigned identities, and the app registrations | Remote, in the state account | After any change to it | Never |
| `infra/azure/lab` | LC15 to LC17: the virtual network, NSGs, AKS and its node pool, the Rancher VM and its public IP, AKS's outbound IP, the `rancher` A record, the data collection rule association for AKS, Azure Managed Grafana and its role assignments; LC19 and the tool gateway if they bill by the hour | Remote | Each rebuild | Each teardown |
| Rancher configuration script `tools/rancher/configure.sh` | After `lab` is up: registers AKS in Rancher, points Fleet at `platform/` on `main`, configures Entra sign-in, creates the `sre-agent` user, role and token, and writes the token to Key Vault | No Terraform state; idempotent | Each rebuild | With the lab |

- **The lab reads the permanent layer, never the reverse.** `lab` reads `permanent`'s outputs with a `terraform_remote_state` data source. `permanent` never refers to anything in `lab` (SC-5).
- **The Rancher configuration is a script, not Terraform,** so that the agent's token and the Entra client secret never sit in Terraform state, which CI's plan identity can read (REQ-103.1).
- **Two resource groups:** `rg-sre-lab` (permanent) and `rg-sre-lab-env` (lab). AKS's own node resource group is named `rg-sre-lab-aks-nodes`, and the tag scan covers it too.

### Tags

Every resource carries these tags, from one shared map in each root (REQ-131.1, SC-5):

| Tag | Permanent layer | Lab layer |
|---|---|---|
| `project` | `sre-lab` | `sre-lab` |
| `layer` | `permanent` | `lab` |
| `teardown-policy` | `keep` | `destroy` |
| `unit` | `u1` | `u1` |

Code Generation checks that AKS carries the tags onto the resources in its node resource group. Where it does not, Code Generation adds them another way, and the tag scan reports any resource still without them.

### Values kept outside Git

Some values are private but not secret. They are Terraform input variables, marked `sensitive`. Terraform does not read them itself. When you plan or apply, the wrapper `tools/tf.sh` reads them from the App Configuration store and passes them in as `TF_VAR_` environment variables. CI never reads them: it plans with fixed placeholder values (`cicd-pipeline.md`). The values are:

| Key | Used for |
|---|---|
| `allowlist-cidrs` | the Rancher NSG and AKS's authorized API ranges |
| `operator-email` | the email action in `ag-ops` |
| `operator-object-id` | your Grafana Admin role and your Key Vault officer role |
| `domain-name` | the DNS child zone `lab.<your domain>` |
| `claude-org-name`, `claude-country-code` | `modelProviderData` on each Claude deployment (ADR-0013) |
| `hosted-agent-principal-id` | the agent identity's role assignments, added after the first hosted-agent deployment |

You set them once with `az appconfig kv set`, and again when your address changes. Secrets never go here: they go to Key Vault. Once applied, these values are also in Terraform state; `cicd-pipeline.md` covers what that means for CI.

## Infrastructure services

| Service | Role | Configuration | Notes |
|---|---|---|---|
| Service Bus namespace `sbns-sre-lab` | queue | Basic tier; local authentication off; minimum TLS 1.2 | Basic has queues and dead-letter sub-queues, at US$0.05 per million operations (estimate). If a feature the triggers need turns out to be missing on Basic, the namespace moves to Standard, about US$10 a month (estimate) |
| Queue `alerts` (LC1) | queue | lock 30 s; maximum delivery count 3; time to live 1 day, with dead-lettering on expiry; dead-letter sub-queue is LC8 | SC-3. Dead-lettering on expiry means even an expired alert is kept (REQ-140.1) |
| Queue `session-starts` (LC4) | queue | lock 30 s; maximum delivery count 3; time to live 1 day, with dead-lettering on expiry | Contract C4's three attempts |
| Dead-letter sub-queues (LC8) | queue | built into LC1 and LC4; messages there do not expire | REQ-140.2; replay by hand (RD-7) |
| Function app `func-sre-intake` (LC2a) | compute | Flex Consumption, Python 3.12, 512 MB; maximum instance count 1; HTTP per-instance concurrency 10; HTTP trigger with `authLevel` anonymous, behind Entra validation (SD-2); own user-assigned identity | SC-1; PD-3 timeout 10 s |
| Function app `func-sre-pipeline` (LC2b, LC20) | compute | Flex Consumption, Python 3.12, 512 MB; maximum instance count 1; Service Bus trigger on `alerts` with `maxConcurrentCalls` 10 and automatic lock renewal up to 5 minutes; timer trigger every 5 minutes; own identity | Flex scales each non-HTTP function on its own instances, and the maximum instance count applies to each, so the consumer and the sweep are each capped at one instance |
| Function app `func-sre-starter` (LC5) | compute | Flex Consumption, Python 3.12, 512 MB; maximum instance count 1; Service Bus trigger on `session-starts` with `maxConcurrentCalls` 5; own identity | A deviation from NFR Design (see "Deviations from NFR Design") |
| Function app `func-sre-notifier` (LC9) | compute | Flex Consumption, Python 3.12, 512 MB; maximum instance count 1; HTTP per-instance concurrency 2; own identity | SD-5. The dead-letter count in the notice comes from the alert payload (see "Deviations from NFR Design") |
| Function host storage | storage | one storage account per function app, Standard LRS, shared keys off; each app reaches its own account with its identity | Flex needs a deployment container and host storage |
| Cosmos DB account `cosmos-sre-lab` (LC3) | database | NoSQL API, serverless, one region; local authentication off; minimum TLS 1.2; continuous backup, 30-day tier; a CanNotDelete management lock; database `sre`, container `incidents`, partition key `/service`, time to live on with no default (per-item, BR2.3) | RD-4, SC-2 |
| Cosmos DB data roles | identity | Two custom data-plane roles, scoped to the `incidents` container. `ledger-writer`: read metadata, all item operations, run queries. `ledger-reader`: read metadata, read items, run queries | Answers the open point in `security-requirements.md`. The built-in Data Contributor would also allow container-level changes, which no workload needs |
| Key Vault `kv-sre-lab-<suffix>` | secrets | Standard tier; Azure RBAC authorization; soft delete 7 days; purge protection on; public network access on, Entra-only | Holds the workload secrets in the next table. The coding agent's read-only identity holds no data-plane role (REQ-013.1) |
| Key Vault `kv-sre-rancher-<suffix>` | secrets | Same settings; holds only the Rancher host's objects: the certificate `rancher-tls`, the secret `acme-account-key` and the secret `rancher-bootstrap-password` | A separate vault, so that `id-rancher-host` can hold officer roles at vault scope without reaching any workload secret. Terraform creates the vault and the role assignments, and no object in it |
| Application Insights `appi-sre-lab` and `appi-sre-demo`; Log Analytics `log-sre-lab` (LC12) | monitoring | Workspace-based; `appi-sre-lab` has local authentication off; workspace retention 30 days; the gateway log table set to 30 days explicitly (REQ-110.2) | `monitoring-design.md` |
| Azure Monitor workspace `amw-sre-lab` (LC13) | metrics and alerting | Managed Prometheus; a data collection endpoint and rule in `permanent`, associated with AKS in `lab`; Prometheus rule groups evaluated every minute, routed to `ag-lab-alerts` | Alert rules sit here, not in Fleet (`logical-components.md`) |
| Action groups `ag-lab-alerts` (LC13) and `ag-ops` (LC10) | alerting | Secure webhooks with Entra, common alert schema; `ag-ops` also emails you | `monitoring-design.md` |
| App registrations `sre-lab-intake` and `sre-lab-notifier` | identity | Each exposes one app role, assigned only to the Azure Monitor service principal; assignment required | SD-2. The functions check issuer, audience and role, and LC2a also checks the alert rule ID |
| Azure Managed Grafana `amg-sre-lab` | dashboards | Standard X1; Entra sign-in; system-assigned identity with Monitoring Reader on `amw-sre-lab`, `appi-sre-lab`, `log-sre-lab` and the Service Bus namespace; you as Grafana Admin; API keys and service accounts off | Lab layer; the dashboard is loaded after each rebuild (`cicd-pipeline.md`) |
| Container registry `acrsrelab<suffix>` | registry | Basic; admin user off; anonymous pull off; Entra tokens scoped to Azure Resource Manager enabled (Foundry needs this) | Holds the hosted-agent image, pulled by digest |
| Foundry resource (LC21) | model platform | `azapi`: `Microsoft.CognitiveServices/accounts`, kind `AIServices`, SKU `S0`, custom subdomain, project management on, local (key) authentication off (`disableLocalAuth`) | BR10.1 |
| Foundry project `sre-lab-proj` | model platform | `azapi` child resource with a system-assigned identity. Connections to the registry and to `appi-sre-lab`. The project identity holds Foundry User on the account and Container Registry Repository Reader on the registry | Required for hosted agents (Microsoft's hosted-agent permissions page) |
| Claude deployments (LC21) | model | `azapi`: `Microsoft.CognitiveServices/accounts/deployments@2025-10-01-preview`. Names `claude-haiku-5-5`, `claude-sonnet-5-5`, `claude-opus-5-5`; format `Anthropic`; version `2`; SKU `DataZoneStandard`; capacity 10 each (10,000 tokens a minute). `modelProviderData` carries the billing name and country from App Configuration | ADR-0013; the stable API drops `modelProviderData`. The three are chained with `depends_on`, because deployments on one resource run one after another (spike finding) |
| Foundry hosted agent (LC6) | compute | 0.5 vCPU, 1 GiB; idle timeout 2 minutes; Responses protocol, called with `background: true`; image by digest from the registry; settings for the deployment name, the gateway URL and the Cosmos DB endpoint | See "The hosted agent" below |
| Tool gateway (LC7) | API gateway for tools | Placeholder until the spike (BR9.1). First candidate: Azure API Management, Consumption tier | See "The tool gateway and the read server" below |
| Kubernetes read server (LC19) | tool server | Placed by the spike | Same section |
| Virtual network and NSGs (LC15) | network | As in "Deployment"; NSGs on both subnets deny inbound from the internet, except 443 to the Rancher VM from the allow-list and AKS's outbound IP | Lab layer |
| AKS `aks-sre-lab` (LC16) | compute | Free tier; the newest Kubernetes version in standard support at plan time (BR8.1); Azure CNI Overlay; outbound type load balancer, with one static outbound IP created in `lab`. API server restricted to authorized IP ranges (the allow-list). Local accounts off; Entra integration with Azure RBAC; OIDC issuer and workload identity on; managed Prometheus add-on. One system node pool of two `Standard_D2as_v5`, no public node IPs, fixed count, 64 GiB managed OS disks | REQ-020.1. Authorized ranges, not a private API: a private API would need a VPN or jump host to reach it from your terminal. Rancher imports the cluster, and its agents dial out, so Rancher needs no API access |
| Rancher VM `vm-sre-rancher` (LC17) | compute | `Standard_D2as_v5`, Ubuntu 24.04, Trusted Launch, 64 GiB Standard SSD; K3s, Helm and Rancher at pinned versions, installed by cloud-init at boot; the user-assigned identity `id-rancher-host` from `permanent` | See "Rancher" below |
| Azure DNS zone `lab.<your domain>` | dns | Public zone in `permanent`; a TXT record set `_acme-challenge.rancher` created empty, with its records ignored by Terraform; the A record `rancher` in `lab`, TTL 60 s, pointing at the Rancher VM's IP | Q5 |
| Route 53 delegation | dns | One NS record for `lab` in your Route 53 zone, pointing at the four Azure DNS name servers | A small change in `infra/aws`, in its own PR, applied by you |
| State storage | storage | Created by the bootstrap; versioned; soft delete; shared keys off; Terraform uses Entra (`use_azuread_auth`) | The CI plan identity can read but not lock or write |
| App Configuration store | configuration | Free tier, local authentication off | "Values kept outside Git" |

### Secrets in Key Vault

| Secret | Written by | Read by (Key Vault Secrets User, scoped to that one secret) |
|---|---|---|
| `slack-webhook-url` (LC11) | you, once (the AWS copy was deleted in the November teardown; take the URL from your Slack app, or create a new incoming webhook) | `func-sre-notifier` |
| `rancher-agent-token` | the Rancher configuration script, each rebuild | the tool gateway, or LC19 if the spike shows the gateway cannot pass it (SD-4) |
| `rancher-entra-client-secret` | you, when you create or rotate the Rancher app registration's secret | the Rancher configuration script, as you |
| `rancher-bootstrap-password`, in `kv-sre-rancher` | you, once | `id-rancher-host` (break-glass admin, REQ-021.1) |
| certificate `rancher-tls` and secret `acme-account-key`, in `kv-sre-rancher` | `id-rancher-host`, on the first issue and on each renewal | `id-rancher-host`. The certificate's private key is read through the secret of the same name, which Key Vault creates when the certificate is imported |
| `fleet-deploy-key` | you, once, if the repository is private | the Rancher configuration script, as you |

## Identities and role assignments

Every role assignment is scoped to the single resource named (SD-1, REQ-102.1). The `terraform` CI job checks that no workload assignment sits at subscription or resource-group scope.

| Identity | Kind | Role | Scope |
|---|---|---|---|
| `id-func-intake` (LC2a) | user-assigned | Azure Service Bus Data Sender | queue `alerts` |
| `id-func-pipeline` (LC2b, LC20) | user-assigned | Azure Service Bus Data Receiver | queue `alerts` |
| | | Azure Service Bus Data Sender | queue `session-starts` |
| | | `ledger-writer` | container `incidents` |
| `id-func-starter` (LC5) | user-assigned | Azure Service Bus Data Receiver | queue `session-starts` |
| | | `ledger-reader` | container `incidents` |
| | | Foundry Agent Consumer | the hosted agent (agent scope); see the note below |
| `id-func-notifier` (LC9) | user-assigned | Key Vault Secrets User | secret `slack-webhook-url` |
| Hosted agent (LC6) | agent identity, created by Foundry when the agent is deployed | `ledger-writer` | container `incidents` |
| | | Cognitive Services User | the Foundry resource (for the Claude endpoint, BR10.1) |
| | | the gateway's inbound check (validated token, no Azure role) | LC7 |
| Tool gateway (LC7) | system-assigned | Key Vault Secrets User | secret `rancher-agent-token` |
| `id-rancher-host` (LC17) | user-assigned, in `permanent` so it survives rebuilds | Key Vault Certificates Officer (import the certificate); Key Vault Secrets Officer (read the certificate's private key through its secret, read the bootstrap password, write the ACME account key) | vault `kv-sre-rancher`, which holds nothing else |
| | | custom role `dns-txt-writer` (read the zone; write TXT records only) | zone `lab.<your domain>` |
| Foundry project | system-assigned | Foundry User; Container Registry Repository Reader | Foundry resource; registry |
| Grafana | system-assigned | Monitoring Reader | `amw-sre-lab`, `appi-sre-lab`, `log-sre-lab`, Service Bus namespace |
| Each function app | its identity | Storage Blob Data Owner | its own host storage account |
| CI plan identity (LC14) | Entra app with one federated credential, for the GitHub environment `terraform-plan` | `sre-lab-plan-reader`; Storage Blob Data Reader | lab subscription; state container (`cicd-pipeline.md`). No role on the App Configuration store |
| You | user | Key Vault Secrets Officer; Grafana Admin; Container Registry Repository Writer; Foundry User | the vault; Grafana; registry; project |

Notes on the confirmations that SD-1 and PD-2 asked for:
- **The hosted agent runs under its own identity.** Foundry gives each hosted agent a dedicated Entra agent identity when it is deployed. The project's managed identity is used only by the platform, for example to pull the image. Because that identity does not exist until the first deployment, its role assignments are applied in a second `permanent` apply, using its object ID from App Configuration.
- **The invoke role can be scoped to LC6 alone.** Foundry Agent Consumer is the least-privilege role for calling an agent endpoint, and it can be assigned at the scope of one agent. Code Generation confirms the exact scope path. If an agent-scope assignment cannot be written in Terraform, the fallback is the project scope; the project holds only this agent in u1.
- **The session can keep working after the start call returns (PD-2).** With the Responses protocol and `background: true`, the call returns at once, and a running background response keeps the session's compute alive past the idle timeout. That is the hosted agent's documented behaviour. The Container Apps fallback is not needed for this.
- **Claude calls go to the account endpoint.** `AnthropicFoundry` calls the Foundry resource's endpoint, not the project's, so the agent identity needs Cognitive Services User on the resource (as SD-1 lists). Code Generation checks whether the agent's implicit project access already covers Claude. If it does, the role is removed.

## The hosted agent

- **Declared outside Terraform.** A hosted agent and its versions are Foundry data-plane objects, not Azure Resource Manager resources, so neither `azurerm` nor `azapi` can declare them. Terraform declares everything around the agent:
  - the registry;
  - the project, its connections and its roles;
  - the agent identity's role assignments.

  The agent itself is created by `tools/deploy/hosted-agent.sh`, which you run. It uses the pinned `azure-ai-projects` SDK, or the `azd` agent extension at a pinned version; Code Generation picks one. It creates a new agent version that names the image by digest. Each version is immutable, so a rollback is a new version from the previous digest.
- **To be confirmed in Code Generation.** Older Foundry agent setups needed a capability host on the account and project. The current hosted-agent documentation does not list one. If the first deployment asks for one, it is added as an `azapi` resource in `permanent`.
- **Cost control.** The idle timeout is the minimum, 2 minutes, and the agent stops its session when the read ends. Billing is for allocated CPU and memory while a session's compute runs.

## The tool gateway and the read server

This part waits for the gateway spike (BR9.1, contract C9). It runs as PR 0, before other agent work, and records its result in an ADR. Until then, this is the plan the spike tests.

### Candidates, in order

| Candidate | Fits C9 how | Cost (estimate) | Layer | Gaps found |
|---|---|---|---|---|
| A. API Management, Consumption tier (first, as planned) | Proxies the read server's MCP endpoint as a plain HTTPS API. Policies validate the agent identity's Entra token, read the JSON-RPC body, allow only `tools/call` for `k8s_read` (and the `initialize` and `tools/list` calls), deny the rest with C9's deny response, and write the decision record. The kill switch is a named value the policies check | first 1 million calls a month free, then US$0.035 per 10,000 | permanent | **1.** Microsoft lists API Management's MCP server features only for the Developer, Basic, Standard and Premium tiers and the v2 tiers, not Consumption. So the catalogue must be enforced by hand-written policies on the request body, and `tools/list` must be filtered in the response. **2.** Consumption has no fixed outbound address, so the read server cannot be protected by an IP allow-list; it must authenticate the gateway instead (below) |
| B. API Management, Developer tier | Native MCP server features (expose an existing MCP server, per-tool policies). It has a fixed public IP, which the read server's NSG can allow-list. No SLA, which a lab does not need | about US$0.066 an hour: about US$7 a month in the lab layer at 110 hours, or about US$48 a month if permanent | lab | Creating it takes a long time (often 30 minutes or more), which slows every rebuild |
| C. API Management, Basic v2 | Native MCP features | about US$0.205 an hour: about US$23 a month in the lab layer, or about US$150 a month if permanent | lab | Too costly to keep running all month |
| D. C9's fallback | As contract C9 says: try Azure Container Apps for the agents, then the next gateway product; if none passes, stop agent work and write an ADR | — | — | — |

### The read server (LC19)

ADR-0007 put the read server on the Rancher host. The spike reviews that for Azure. The working assumption is:
- **Where it runs.** LC19 runs on the Rancher VM, in K3s, and talks to Rancher locally.
- **How it is reached.** A second TLS endpoint, `mcp.lab.<your domain>`, on a separate port, uses the same certificate process as Rancher.
- **How the gateway gets in.** The gateway presents an Entra token for an `sre-lab-mcp` app registration, obtained with its own managed identity. LC19 accepts only that token, so the agent identity cannot call it directly (BR9.2).
- **Network: an explicit exception, only if the spike picks candidate A.** Consumption has no fixed outbound address. So the NSG would open LC19's port, and only that port, to the `AzureCloud.EastUS2` service tag. That is every Azure address in the region, not an allow-list. The only control on that port is LC19's token check, over TLS. This is the one exception to "everything else inbound is denied", and the spike's ADR records it. If the spike picks a fixed-IP tier (candidate B), the rule allows the gateway's single IP instead, and the exception goes away.
- **The Rancher token.** It reaches LC19 either from the gateway, which reads it from Key Vault with its own identity, or from LC19 itself, if the gateway cannot pass it (SD-4).

### If the gateway is in the lab layer

With candidate B or C, the gateway is destroyed and recreated with the lab. The hosted agent is permanent, and the gateway URL is fixed in each immutable agent version. So the URL must not change across rebuilds:
- **A fixed service name.** The gateway keeps the same name, for example `apim-sre-lab-<suffix>`, with the suffix held in `permanent`. Its default host name, `<name>.azure-api.net`, is therefore the same after every rebuild, and that is the URL the agent version carries.
- **Soft delete.** A deleted API Management service is soft-deleted and keeps its name reserved for a while. The `lab` root sets the provider to purge it on destroy, so the next rebuild can reuse the name. That purge happens inside your `terraform destroy`; nothing else deletes.
- **A friendly name later.** A name in the child zone, such as `tools.lab.<your domain>`, would need its own certificate on the gateway. It is not needed for u1.
- **Rebuild time.** Creating a Developer-tier service often takes 30 minutes or more, so each lab rebuild takes that much longer. Basic v2 is faster, but costs more.

The spike's checks are C9's four: one tool denied while others work, the kill switch within 60 s, no path around the gateway, and Rancher's read-only tools working through it.

## Rancher

### The certificate across nightly rebuilds

Let's Encrypt allows 5 certificates for the same name in 7 days, and the lab is rebuilt every night. So the certificate is kept, not reissued:

1. **Permanent layer.** Terraform creates three things, and nothing inside the vault:
   - the vault `kv-sre-rancher`, which holds only the Rancher host's objects;
   - the empty TXT record set `_acme-challenge.rancher` in `lab.<your domain>`;
   - the identity `id-rancher-host`, with Key Vault Certificates Officer and Key Vault Secrets Officer on that vault, and the `dns-txt-writer` role on the zone.
2. **On each boot.** Cloud-init on the Rancher VM signs in as `id-rancher-host` through the instance metadata service. It reads the secret `rancher-tls`, which holds the certificate and its private key. Key Vault creates that secret when a certificate is imported.
3. **First issue, or renewal when needed.** If `rancher-tls` does not exist yet (the very first boot), or the certificate has less than a third of its lifetime left, the VM runs `lego` (pinned version, checksum verified) with the Azure DNS provider and its managed identity. `lego` answers the DNS-01 challenge with a TXT record. The VM then imports the certificate and key into the vault as `rancher-tls` (`az keyvault certificate import`), and stores the ACME account key as `acme-account-key` so the same Let's Encrypt account is reused.
4. **Hand it to Rancher.** The VM writes the certificate into K3s as the `tls-rancher-ingress` secret, and installs Rancher with `ingress.tls.source=secret`.

Every other boot finds a valid certificate in step 2 and skips step 3.

The result is one issue about every 60 days, whatever the rebuild rate. The "one third" rule keeps working when Let's Encrypt shortens lifetimes to 64 days (February 2027) and 45 days (February 2028). The challenge never opens Rancher to the internet, because the DNS check needs no inbound connection.

### Sign-in with Entra ID and MFA (Q6)

- **Rancher.**
  - **The app registration.** Rancher uses its Microsoft Entra ID auth provider through an app registration, `sre-lab-rancher`, declared in `permanent` with `azuread`. Its redirect URI is on `rancher.lab.<your domain>`, and it allows only users assigned to it, which means only you.
  - **The client secret.** Rancher's Entra provider needs a client secret; Microsoft and SUSE document no certificate or federated option for it. You create the secret with `az ad app credential reset`, with an expiry of 180 days, and store it in Key Vault. The configuration script reads it from there and gives it to Rancher.
  - **Why it is not in Terraform.** If Terraform created the secret, it would sit in state, which CI's plan identity can read.
  - **Risk to accept.** This is the one client secret in the design, so it departs from SD-10's "no client secrets anywhere". It is accepted here as Rancher's own limitation, and recorded in the ADR that u1's first PR adds.
- **Grafana.** Azure Managed Grafana uses Entra natively, with no secret.
- **MFA for every sign-in.** In a free Entra tenant, security defaults ask a non-admin user for MFA only "when needed", which would not make REQ-021.1's test ("a login without MFA fails") repeatable. Two ways make MFA happen at every sign-in:
  - **per-user MFA** set to enforced for your user, which is free, though Microsoft calls it legacy;
  - **a Conditional Access policy** requiring MFA for the Rancher and Grafana apps, which needs Entra ID P1, about US$6 a user a month (estimate).

  The design uses per-user MFA. You switch it on once, as a step under "Before the first apply", and the login test proves it. If your tenant already has P1, the Conditional Access policy is the better choice.
- **Break-glass.** Rancher's local `admin` keeps a random password stored in Key Vault. It is used only if Entra sign-in fails.

### Configuration script

`tools/rancher/configure.sh`, run by you after each lab apply, is idempotent. It:
1. configures the Entra auth provider;
2. imports AKS. Rancher gives an agent manifest, which the script applies to AKS with your Entra sign-in;
3. points Fleet at `platform/` on `main`, with `fleet-deploy-key` if the repository is private;
4. creates the `sre-agent` user with the `agent-readonly` role, issues a token that expires in 30 days, and writes it to `rancher-agent-token`.

The token is replaced every night, well inside its expiry (REQ-050.1).

## Deviations from NFR Design

| Approved in NFR Design | This design | Reason |
|---|---|---|
| `logical-components.md` and SD-1: one pipeline app hosts LC2b, LC5 and LC20, with one shared identity | LC5 runs in its own app, `func-sre-starter`, with its own identity | The Service Bus `maxConcurrentCalls` setting is in `host.json`, which applies to the whole function app. One app cannot cap the consumer at 10 and the starter at 5 (SC-1, REQ-130.3). The split also narrows each identity's roles. There is no cost difference |
| SD-1: the notifier holds Monitoring Reader on the Service Bus namespace, for the dead-letter count and age in the notice | No Monitoring Reader role. The count comes from the alert payload: the common alert schema carries the metric value that fired the rule. The age is left out | No step needs to call Azure Monitor. The Service Bus metric gives no message age, so the role would not have provided it anyway; the age would need a peek at the dead-letter sub-queue, which is a receive permission the notifier should not have. The replay tool shows ages when you handle the items (RD-7) |

## Shared infrastructure

| Shared resource | Owner unit | Consumer units | Access boundary |
|---|---|---|---|
| Incident store (LC3) | u1 | u5, u6, u7 | Only through the ledger library, with ETag-checked batches (ADR-002) |
| Hosted agent (LC6) and its registry | u1 | u5, u6, u7 | One agent deployment for all roles (Units Q5); each unit adds its role to the code |
| Foundry resource and Claude deployments (LC21) | u1 | u5 (Sonnet), u6, u7 (Opus for the Reviewer) | Agent identity only; no keys |
| Tool gateway (LC7) | u1 | u5 (more read targets), u6 (GitHub tools behind `writes_enabled`), u7 (kill switch) | Catalogue and policy changes are safety-relevant (contract C9) |
| Notifier (LC9) and Slack secret (LC11) | u1 | u4 (free-text kinds through the sanitizer) | Contract C7 |
| Dead-letter sub-queues (LC8) | u1 | u7 (webhook failures) | The replay script recognises each shape |
| Azure Monitor workspace, Log Analytics, Application Insights, Grafana | u1 | u5 (metric and log reads through the gateway), all (dashboards) | Read-only for agents |
| State storage, App Configuration, CI plan identity (LC14) | u1 | every unit's Terraform | Read-only for CI; you apply |

## Cost estimate

All figures are **estimates** at East US 2 list prices in US dollars, pay-as-you-go, from the Azure Retail Prices API on 2026-12-01, unless the source column says otherwise. "Lab" rows assume 110 lab hours a month (REQ-130.1); "permanent" rows run all month.

| Item | Layer | Basis | Estimate a month | Source |
|---|---|---|---|---|
| AKS nodes, 2 × `Standard_D2as_v5` | lab | US$0.086 an hour each | US$18.92 | Retail Prices API, Virtual Machines |
| AKS node OS disks, 2 × 64 GiB Premium SSD (P6) | lab | US$9.28 a month each, prorated by the hour | US$2.80 | Retail Prices API, Storage |
| AKS free-tier infrastructure meter | lab | US$0.05 an hour | US$5.50 | Retail Prices API, Azure Kubernetes Service. The price list carries this meter; whether it bills a free-tier cluster is not confirmed, so it is counted to be safe |
| AKS Standard load balancer (outbound rules) | lab | US$0.025 an hour | US$2.75 | Retail Prices API, Load Balancer |
| Public IPs, 2 static Standard (AKS outbound, Rancher) | lab | US$0.005 an hour each | US$1.10 | Retail Prices API, Virtual Network |
| Rancher VM, `Standard_D2as_v5` | lab | US$0.086 an hour | US$9.46 | Retail Prices API |
| Rancher OS disk, 64 GiB Standard SSD (E6) | lab | US$4.80 a month, prorated | US$0.72 | Retail Prices API |
| Azure Managed Grafana, Standard X1 (2 nodes) | lab | US$0.0342 an hour per node | US$7.53 | Retail Prices API, Azure Managed Grafana |
| Grafana active user (you) | permanent | US$6 per active user a month | US$6.00 | Retail Prices API |
| Container registry, Basic | permanent | US$0.1666 a day | US$5.07 | Retail Prices API, Container Registry |
| Log Analytics and Application Insights ingestion | permanent | about 3 GB a month; the first 5 GB a month are free, then US$2.76 per GB | US$0 to US$3 (counted as US$2) | Retail Prices API, Log Analytics |
| Managed Prometheus ingestion and queries | permanent | at most 2,000 series at 60 s for 110 hours: about 13 million samples at US$0.16 per 10 million | US$0.25 | Retail Prices API, Azure Monitor |
| Alert rules | permanent | metric alerts: first 10 monitored series free, then US$0.10 each; one log search alert at low frequency, US$0.50 | US$0.60 | Retail Prices API, Azure Monitor |
| Functions, Flex Consumption, 4 apps | permanent | the sweep's 8,640 runs a month plus the pipeline's own: well inside the monthly free grant of 100,000 GB-seconds and 250,000 executions | US$0 | Retail Prices API, Functions |
| Function host storage and state storage | permanent | a few GB, few operations | US$0.50 | Retail Prices API, Storage |
| Service Bus, Basic | permanent | well under 1 million operations | US$0.05 | Retail Prices API, Service Bus |
| Cosmos DB serverless, with 30-day continuous backup | permanent | about 1 million request units at US$0.25 per million; under 1 GB stored; backup at US$0.20 per GB | US$0.70 | Retail Prices API, Azure Cosmos DB |
| Key Vault | permanent | US$0.03 per 10,000 operations | US$0.05 | Retail Prices API, Key Vault |
| Azure DNS zone `lab.<your domain>` | permanent | US$0.50 per zone | US$0.50 | Retail Prices API, Azure DNS |
| App Configuration, Free | permanent | no charge | US$0 | Retail Prices API |
| Tool gateway, API Management Consumption (candidate A) | permanent | first 1 million calls free | US$0 | Retail Prices API, API Management |
| Hosted agent sessions | per use | 0.5 vCPU at US$0.0994 and 1 GiB at US$0.0118 an hour; about 200 sessions of 5 minutes, plus burst tests | US$1.50 | Retail Prices API, Foundry Agents "Hosted" meters |
| Claude Haiku 5.5 tokens | per use | about 200 sessions × 3 steps × about 3,000 input and 300 output tokens, at US$0.10 and US$0.50 per million | US$0.50 | Anthropic's list price, which Foundry bills at through the Marketplace (Claude API reference, cached 2026-11-03) |
| Data out of Azure | — | under the free 100 GB a month | US$0 | Azure bandwidth pricing |
| **Lab layer subtotal** | | | **about US$48.80** | |
| **Permanent and per-use subtotal** | | | **about US$17.70** | |
| **Total for u1 on Azure** | | | **about US$66 a month** | |

Outside the Azure budget, on AWS: the Route 53 hosted zone (US$0.50 a month) and the domain registration (about US$14 a year), as before.

**It fits.** About US$66 a month is under REQ-130.1's target of about US$100 for u1, and leaves about US$134 of the US$200 Azure budget for later units. Six things would change that:

| Change | Effect on the monthly estimate |
|---|---|
| Grafana kept running all month in `permanent` (as the AWS design had it) | about +US$43 (US$50 for the instance instead of US$7.53), total about US$109: just over REQ-130.1's target, still inside the budget |
| Grafana replaced by Azure Monitor dashboards with Grafana in the Azure portal, which Microsoft offers at no charge | about −US$13.50, total about US$53. It would no longer be Azure Managed Grafana, which you chose (Q3, requirements Q17), so it needs your decision |
| Tool gateway on API Management Developer instead of Consumption (candidate B) | +US$7 in the lab layer, or +US$48 if permanent |
| Entra ID P1 for Conditional Access instead of per-user MFA | about +US$6 |
| AKS free-tier meter not billed | −US$5.50 |
| The lab left running for a whole month (730 hours) | the lab layer rises to about US$320: far over budget. Until u3 builds the teardown, you destroy the lab layer by hand after each session |

**Worst case within the design.** Assume three things at once:
- Service Bus has to move to Standard: +US$10;
- the AKS free-tier meter is billed, which the US$66 already counts;
- Grafana is kept running all month: +US$43.

The total is then **about US$119 a month**. That is about US$19 over REQ-130.1's target of about US$100, but still inside the US$200 budget with about US$81 to spare. If the gateway spike also picks API Management Developer in the lab layer, add US$7, for about US$126. So the margin under REQ-130.1 depends mainly on one choice: where Grafana runs.

## Before the first apply

Commands are for you to run in your own terminal, signed in with `az login` as your admin identity. Each is read-only unless it says otherwise.

| Item | Why | When |
|---|---|---|
| Check the VM quota for the DASv5 family in East US 2 (command A) | The lab needs 6 vCPUs in that family; Phase 0 found B-series at 0 | Before u1's first Terraform PR is applied |
| Check that `Standard_D2as_v5` has no restriction in East US 2 (command B) | Phase 0 found Dsv3 zone restrictions in East US | Same time |
| Check the Claude quota is still there (command C) | ADR-0013: the quota appeared without explanation | Before PR 4, and before each gate |
| Run `infra/azure/bootstrap.sh` | State storage, App Configuration, CI plan identity (`cicd-pipeline.md`) | Once, before the first Terraform PR is applied |
| Add the NS delegation for `lab.<your domain>` in Route 53, through a small `infra/aws` PR | Q5 | After `permanent` creates the Azure DNS zone and prints its name servers |
| Switch per-user MFA to enforced for your user | REQ-021.1's "no MFA, no login" test | Before Rancher's sign-in is configured |
| Put the Slack webhook URL into Key Vault as `slack-webhook-url` | The AWS copy was deleted in the November teardown; take it from your Slack app, or create a new incoming webhook | After `permanent` creates the vault |
| Create the Rancher app registration's client secret and store it in Key Vault | Rancher's Entra provider needs it | After `permanent` creates the registration |
| Create a read-only deploy key for Fleet, if the repository is private, and store it in Key Vault | Fleet reads `platform/` | Before the configuration script first runs |
| After the CI PR merges, add its jobs to the `main` ruleset's required checks | Only you can change the ruleset | After the CI PR |

Command A:

```
az vm list-usage --location eastus2 --query "[?name.value=='standardDASv5Family'].[name.value,currentValue,limit]" --output tsv
```

Send back the one line it prints: the family, the vCPUs in use and the limit. The limit minus the use must be 6 or more.

Command B:

```
az vm list-skus --location eastus2 --size Standard_D2as_v5 --resource-type virtualMachines --query "[0].restrictions[].reasonCode" --output tsv
```

Send back what it prints. An empty result means no restriction.

Command C:

```
az cognitiveservices usage list --location eastus2 --query "[?contains(name.value,'claude-haiku-5-5')].[name.value,currentValue,limit]" --output tsv
```

Send back the line whose name ends in `.Azure` for `DataZoneStandard`. Its limit was 27 on 2026-12-01.

## Open points, to be confirmed

| Point | Where it is settled |
|---|---|
| Whether the tool gateway is API Management Consumption, Developer or a fallback, and where LC19 runs | The gateway spike, PR 0, and its ADR (BR9.1) |
| Whether a capability host is needed for the hosted agent | The first hosted-agent deployment, PR 4 |
| The scope path for Foundry Agent Consumer on one agent; whether the agent's implicit access covers Claude | Code Generation, PR 4 |
| Whether Service Bus Basic is enough for the Functions triggers | Code Generation, PR 3; fallback Standard, about +US$10 a month |
| Whether a serverless Cosmos DB account accepts the 30-day continuous backup tier. The price list has the meter, but no Microsoft page found says so outright | Code Generation, PR 3, from the plan and the first apply. Fallback: the free 7-day tier, which would mean revisiting RD-4 and REQ-140.3 with you |
| Whether Flex Consumption accepts a maximum instance count of 1 for each of these apps, and the per-trigger concurrency settings (`maxConcurrentCalls`, HTTP per-instance concurrency) for Python. Microsoft's page gives 1 as the lowest maximum, but that is not yet tested here | Code Generation, PR 3, and the burst test of REQ-120.5. SC-1's fallback: a plan where one instance can be fixed |
| Whether the Collector can send logs and traces to Application Insights with workload identity | Code Generation, PR 2 (`monitoring-design.md`) |
| Whether metric alerts work on the OpenTelemetry custom metrics with their dimensions | Code Generation, PR 3 (`monitoring-design.md`) |
| The `listKeys` actions the CI plan identity needs | The first CI plan |
| Action-group delivery time against PD-4's 25 s | The first demo run, PR 2 |
| Whether the AKS free-tier infrastructure meter is billed | The first month's bill, by tag |

## Sources

These are the external sources behind the prices and product facts above, checked on 2026-12-01:
- Azure Retail Prices API, `https://prices.azure.com/api/retail/prices`, filtered to `eastus2`: Virtual Machines, Storage (managed disks, blob), Virtual Network (IP addresses), Load Balancer, Azure Kubernetes Service, Azure Managed Grafana, Container Registry, Log Analytics, Azure Monitor (metrics, alerts), Functions (Flex Consumption), Service Bus, Azure Cosmos DB, Key Vault, Azure DNS, App Configuration, API Management, Foundry Agents.
- Claude Haiku 5.5 price, US$0.10 and US$0.50 per million input and output tokens, and that Foundry bills at Anthropic's standard API rates: Anthropic's Claude API reference (pricing table cached 2026-11-03).
- Hosted agents (agent identity, Responses background mode, idle timeout, sandbox sizes, billing, East US 2 availability): `https://learn.microsoft.com/en-us/azure/foundry/agents/concepts/hosted-agents`.
- Hosted-agent roles (Foundry Agent Consumer at agent scope, project identity roles, registry setting): `https://learn.microsoft.com/en-us/azure/foundry/agents/concepts/hosted-agent-permissions`.
- API Management MCP tiers (Consumption not listed): `https://learn.microsoft.com/en-us/azure/api-management/mcp-server-overview`.
- Flex Consumption (lowest maximum instance count 1, per-function scaling, 512 MB instances): `https://learn.microsoft.com/en-us/azure/azure-functions/flex-consumption-plan`.
- Azure Managed Grafana Essential deprecated, no new workspaces, retiring 2027-03-31: `https://learn.microsoft.com/en-us/azure/managed-grafana/overview`.
- Entra security defaults and per-user MFA: `https://learn.microsoft.com/entra/fundamentals/security-defaults`.
- Rancher's Microsoft Entra ID provider (client secret): `https://documentation.suse.com/cloudnative/rancher-manager/v2.16/en/rancher-admin/users/authn-and-authz/configure-azure-ad.html`.
- Let's Encrypt lifetimes, 64 days from 2027-02-10 and 45 days from 2028-02-16: `https://letsencrypt.org/2025/12/02/from-90-to-45.html`.
- Terraform provider versions: the Terraform Registry API for `hashicorp/azurerm`, `azure/azapi` and `hashicorp/azuread`.
