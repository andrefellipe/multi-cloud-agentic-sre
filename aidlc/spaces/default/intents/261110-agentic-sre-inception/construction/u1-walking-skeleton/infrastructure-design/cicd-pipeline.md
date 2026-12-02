# Delivery pipeline: u1-walking-skeleton

This file describes how u1's code, Terraform, agent image and Fleet bundles get from a pull request into the Azure lab. It follows:
- the team practice: squash merges you make, Terraform you apply, Fleet from `main`;
- the security design in `construction/u1-walking-skeleton/nfr-design/security-design.md`, SD-1, SD-9 and SD-10;
- the root modules and the bootstrap in `infrastructure-specification.md`;
- the quality bars in `nfr-requirements/tech-stack-decisions.md` (REQ-150.1, REQ-151.1);
- the components in `nfr-design/logical-components.md`, the u1 workflows in `construction/u1-walking-skeleton/functional-design/functional-spec.md`, and the contracts in `inception/contract-design/contract-summary.md`.

## Principles

1. **CI never writes to Azure or the cluster.** It reaches Azure only through GitHub OIDC and an Entra federated credential on the plan identity (LC14), which is read-only. No client secret or key is stored in GitHub (REQ-152.1).
2. **You apply.** Terraform, function code, the agent image and the hosted-agent version are all deployed from your admin terminal, from the merged `main`. Fleet syncs the cluster from `main` on its own.
3. **One task per PR.** CI arrives first, in its own PR.
4. **Everything pinned.** This covers:
   - Actions by commit SHA;
   - images by digest;
   - charts by version;
   - `azurerm`, `azapi` and `azuread` by exact version, with `.terraform.lock.hcl` committed;
   - preview API versions named exactly;
   - Python packages through `uv.lock` (SD-9).

## The plan identity (LC14)

| Part | Setting |
|---|---|
| Entra app | `sre-lab-ci-plan`, no client secret and no certificate |
| Federated credential | issuer `https://token.actions.githubusercontent.com`; one subject, this repository's GitHub environment `terraform-plan` (`environment:terraform-plan`); audience `api://AzureADTokenExchange`. No subject for `pull_request` or a branch, so no job outside that environment can get a token |
| GitHub environment `terraform-plan` | you as the required reviewer, with self-review allowed and no bypass; the same pattern as u2's `guardrail-gate`. A job that names it waits until you approve that run, and only then gets an OIDC token. Required reviewers on environments are free for public repositories. While the repository is private, they need a paid GitHub plan; without one, the plan job does not run in CI at all, and you plan only from your terminal |
| Azure role | a custom role `sre-lab-plan-reader` at the lab subscription: Reader, plus the `listKeys` actions that `terraform plan` calls on Cosmos DB, Service Bus, Storage, Foundry and App Configuration. Those keys are inert, because local authentication is off on every one of those resources; the plan checks that it stays off. Code Generation narrows the list to the actions the first real plan needs. |
| Data roles | Storage Blob Data Reader on the state container. Nothing on the App Configuration store |
| Directory | Microsoft Graph `Application.Read.All` (application permission, admin-consented by you), so the plan can read the app registrations that the `azuread` provider manages |
| Refused | any Key Vault data-plane role, any write role, any role on the state container beyond read |

CI plans with `-lock=false`. The plan then needs no write at all, not even the state lease. A plan that overlaps your apply can show stale drift, which is harmless because the plan is only read.

The client, tenant and subscription IDs reach the workflow as GitHub Actions variables, which you set once. They are never written into a file in the repository.

## Workflows

| Workflow | Trigger | Jobs | Runs PR code? | Azure access |
|---|---|---|---|---|
| `pr-evidence` (exists) | every PR | PR description check; guard tests | no | none |
| `python-quality` (new) | PRs touching Python, `pyproject.toml` or `uv.lock` | `uv sync --locked`; Ruff lint and format check; mypy strict; pytest with an 80% coverage floor; build the three function packages and the hosted-agent image (no push), and print each package's file hashes and the image digest | yes | none |
| `terraform` (new) | PRs touching `infra/azure/**` | Job 1, no Azure access: `terraform fmt -check -recursive` and `terraform validate` for `permanent` and `lab`. Job 2, in the `terraform-plan` environment, so it waits for your approval: `terraform plan -lock=false` for both roots with placeholder values; the plan's JSON checked for no `azurerm_nat_gateway` and no workload role assignment at subscription or resource-group scope (BR8.1, REQ-102.1). The plan is uploaded as a workflow artifact kept for 1 day, not posted as a comment; the job log shows only the change counts and the checks' results | yes | job 2 only, through OIDC, after your approval |
| `platform-render` (new) | PRs touching `platform/**` | `kustomize build` of the `cloud=azure` overlay; `helm template` for chart bundles; a search for `latest` tags and unpinned versions | yes | none |

### Values that are private but not secret

The plan needs a few values that must not be in Git:
- your allow-listed address ranges;
- your email for `ag-ops`;
- your Entra object ID;
- the billing name and country for `modelProviderData`;
- the domain name.

They live as keys in the App Configuration store that the bootstrap creates. Terraform takes them as `sensitive` input variables. On your terminal, the wrapper `tools/tf.sh` reads them from the store and passes them in. CI never reads the store. It plans with fixed placeholders written in the workflow:
- documentation address ranges (`192.0.2.0/24`) for the allow-list;
- `example.invalid` for the domain;
- `ci-placeholder` and `US` for the Claude billing name and country.

Because of the placeholders, the CI plan shows changes to those fields against state. That is expected. The CI plan checks shape, permissions and the guard rules; your own plan, with the real values, is the one you apply.

### Stage to gate

| Stage | Blocks the merge when |
|---|---|
| Lint and types | Ruff or mypy reports anything |
| Tests | any test fails, or line coverage is under 80% (REQ-150.1) |
| Requirement citations | until u2's report exists: the search lists a u1 REQ ID that no test cites (REQ-151.1) |
| Packaging | a function package or the agent image fails to build |
| Terraform | `fmt` or `validate` fails, `plan` errors, or the NAT-gateway and role-scope checks fail |
| Platform render | a bundle fails to render, or an unpinned image or tag is found |
| Evidence | the PR description lacks `Requirements:` or `AI involvement` |

The new checks become required only when you add them to the `main` ruleset after the CI PR merges. Only you can change the ruleset.

### The plan job, which runs PR code with an Azure identity

`terraform plan` executes the PR's Terraform, so it is the one job where PR code meets a cloud credential. The coding agent opens PRs from this same repository, so "same repository" is not a trust boundary on its own. These limits hold the job in:
- **Nothing runs before you look.** The job sits in the `terraform-plan` environment. It gets no OIDC token until you approve that run. Approve only after reading the PR's Terraform and workflow changes. A rejected or unapproved run never touches Azure.
- **Narrow trust.** The federated credential trusts only that environment. A forked PR, a branch job, or a job without the environment cannot get a token.
- **Read-only.** The identity cannot write and has no Key Vault data role. It also cannot change state (`-lock=false`, Blob Data Reader).
- **No private values from CI's own inputs.** CI plans with placeholders and cannot read the App Configuration store.
- **No usable keys.** The keys `listKeys` returns cannot authenticate, because local authentication is off on each resource.
- **No secret in state.** The Rancher tokens, the Entra client secret for Rancher and the Grafana dashboard never go through Terraform (see `infrastructure-specification.md`).
- **Output not published.** The plan is a workflow artifact kept for 1 day, not a PR comment that stays visible after the repository goes public.

**Residual risk, plainly.** Once you approve a run, the PR's own Terraform runs with this identity, and code in a provider or a data source can make network calls. A malicious change you approve could read and send out:
- anything the Reader role can see in the subscription, which is the configuration of every resource;
- the Terraform state, which holds your private values (allow-list, email, object ID, domain, billing name and country), because Terraform stores the values you applied;
- the `listKeys` results, which are inert while local authentication stays off.

It could not write to Azure, read a Key Vault secret, or change state. The protection against that is your review before approval. For a PR that changes `.github/`, provider versions or any `external` or `http` data source, also read the lock file and workflow diff before approving.

## The CI PR comes first, as a guardrail change

The three new workflows live under `.github/`, which REQ-001 and REQ-007 make a protected path. So:
- they arrive in their own PR, before u1's feature PRs;
- you review that PR as a guardrail change, and once u2 exists, label it `guardrail-change`;
- the coding agent writes the workflow files only in that PR, and never edits them inside a feature PR.

## Deployment

### Order of PRs

Delivery planning sets the final order. This is the order the infrastructure needs:

| PR | Contents | After you merge it |
|---|---|---|
| CI | the three workflows | create the plan identity (bootstrap step 3), then add the required checks to the ruleset |
| 0. Gateway spike | the tool gateway candidate and LC19, against contract C9's go/no-go criteria; the ADR that records the result (BR9.1) | apply `permanent`, then `lab`; run the spike's checks |
| 1. Lab platform | `permanent` base (Key Vault, DNS child zone, Log Analytics, Application Insights, the Rancher identity and app registration, App Configuration reads); `lab` (network, AKS, Rancher VM, Grafana); the Rancher configuration script | apply `permanent`, then `lab`; run the configuration script |
| 2. Telemetry and alerts | Fleet bundles for the demo, its flags and the Collector; the Azure Monitor workspace, its data collection rule, the Prometheus rule groups and `ag-lab-alerts`; the dashboard JSON | apply `permanent`, then `lab` (the add-on's rule association); load the dashboard; Fleet deploys the bundles by itself |
| 3. Intake and ledger | the three function apps, the ledger library, Cosmos DB, Service Bus, `ag-ops` and the operations alerts | apply `permanent`; deploy the three packages |
| 4. Session and read | Foundry resource, project and Claude deployments; the registry; the hosted agent; the gateway's catalogue and the `k8s_read` target | apply `permanent`; build and push the image; create the hosted-agent version; apply `permanent` again for the agent identity's role assignments; then `lab` |

### Bootstrap, once

`infra/azure/bootstrap.sh` is a script you run once from your admin terminal. It is idempotent. It does three things:
1. Creates the resource group `rg-sre-lab-state` and a storage account for Terraform state. Shared-key access is off, blob versioning and soft delete are on, and only Entra identities can read or write.
2. Creates the App Configuration store, on the Free tier with local authentication off. It then prompts you, one value at a time, for the private values above, and writes them as keys. Nothing is echoed or saved to disk.
3. Creates the `sre-lab-ci-plan` app registration, its one federated credential for the `terraform-plan` environment, and its role assignments. It prints the three IDs to paste into that environment's variables. You create the environment and set yourself as its required reviewer in the repository settings.

### What you run for each apply

All of these run in your admin terminal, signed in with `az login` as the admin identity, on `main` after `git switch main && git pull`.

1. **Packages.** `make package` builds the three function packages reproducibly:
   - `uv` targets Linux x86-64 for Python 3.12;
   - entries are sorted;
   - timestamps are fixed from the commit time.

   It prints a manifest of each file's SHA-256 hash. Compare it with the manifest from the CI run of the merged commit. File hashes are compared, not the zip's.
2. **Terraform.** Run `tools/tf.sh <root> plan -out=plan.tfplan`, read the plan, then run `tools/tf.sh <root> apply plan.tfplan`. The wrapper reads the private values from the App Configuration store and passes them in for that command only. It runs `terraform -chdir=infra/azure/<root>` and does nothing else.
3. **Function code.** `az functionapp deployment source config-zip` for each app, with the package from step 1.
4. **Agent image.** `make agent-image` builds the image with a pinned base digest and fixed timestamps. You push it to the registry, then compare the pushed digest with the one CI printed. If they differ, compare the file manifests the build prints, as in step 1.
5. **Hosted agent.** `tools/deploy/hosted-agent.sh` creates a new hosted-agent version that names the image by digest, with its environment settings (project endpoint, deployment name `claude-haiku-5-5`, gateway URL). It prints the agent identity's object ID once. You add that ID to the App Configuration store the first time, so `permanent` can give the agent identity its roles.
6. **Rancher.** After `lab` is up, run `tools/rancher/configure.sh`. It is safe to run again (see `infrastructure-specification.md`).
7. **Dashboard.** `az grafana dashboard update --name <grafana-name> --resource-group rg-sre-lab --definition platform/dashboards/skeleton.json --overwrite true`, signed in as yourself.

There is no automatic deployment in u1. Merging is the release; applying is yours.

## Rollback

| What changed | How to roll it back |
|---|---|
| Python code, Terraform, alert rules | revert PR, merge it, then apply or deploy the same root or package again |
| Agent image or settings | create a hosted-agent version from the previous digest; versions are immutable, so the previous one is still valid |
| Fleet bundles | revert PR; Fleet syncs the reverted `main` |
| Incident data | restore LC3 from continuous backup into a new account, then point `permanent` at it (RD-7) |
| A broken lab | destroy and rebuild the lab layer; the permanent layer, its history and Rancher's certificate are untouched |

Every deploy-affecting PR states its rollback in "Risk and rollback" (team practice).

## Secrets in delivery

| Where | What is used | What is never used |
|---|---|---|
| CI | OIDC to the plan identity, after your approval; `GITHUB_TOKEN` with read contents only | any secret, key or client secret; the private values |
| Your terminal | your own Entra sign-in, with MFA | stored passwords or keys; the private values come from App Configuration |
| Runtime | managed identities and the agent identity; the Slack URL and the Rancher tokens in Key Vault, read at the moment of use (SD-5) | Foundry keys (local auth off), Service Bus and Cosmos DB keys (local auth off) |

## Skeleton verification

The command you approve for the skeleton checkpoint is chosen in Code Generation. Its expected shape is `tools/skeleton/verify.sh`, which you run after you inject the fault. It:
1. polls the incident store and the metrics, read-only;
2. checks steps 3 to 6 of the skeleton acceptance scenario;
3. runs the 16 access reviews with the agent's Rancher token, and the gateway checks (an unlisted tool refused and logged, and a direct call to LC19 from the agent identity refused). Only your terminal can read that token (BR7.4, BR9.2, BR9.3);
4. prints a pass or fail per step.
