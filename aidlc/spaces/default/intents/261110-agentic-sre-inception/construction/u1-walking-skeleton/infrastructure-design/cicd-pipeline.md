# Delivery pipeline: u1-walking-skeleton

How u1's code, Terraform and Fleet bundles get from a pull request into the lab. It follows:
- the team practice: squash merges you make, human-applied Terraform, Fleet from `main`;
- the security design in `construction/u1-walking-skeleton/nfr-design/security-design.md`: SD-1, SD-9 and SD-10;
- the root modules in `infrastructure-specification.md`;
- the quality bars in `nfr-requirements/tech-stack-decisions.md` (REQ-150.1, REQ-151.1);
- the components in `nfr-design/logical-components.md`, `inception/domain-design/components.md`, the u1 workflows in `construction/u1-walking-skeleton/functional-design/functional-spec.md`, and the contracts in `inception/contract-design/contract-summary.md`.

## Principles

1. **CI never writes to the cloud or the cluster.** It reaches AWS only through GitHub OIDC with the read-only plan role (LC14). No cloud key is stored in GitHub (REQ-152.1).
2. **You apply.** Terraform runs from your admin terminal, from the merged `main`. Fleet syncs the cluster from `main` on its own.
3. **One task per PR.** u1 ships as the four PRs of the Bolt plan, plus one CI PR (below).
4. **Everything pinned.** Actions by commit SHA, images by digest, charts by version, providers by exact version, Python packages through `uv.lock` (SD-9).

## Workflows

| Workflow | Trigger | Jobs | Runs PR code? | Cloud access |
|---|---|---|---|---|
| `pr-evidence` (exists) | every PR | PR description check; guard tests | no | none |
| `python-quality` (new) | PRs touching Python, `pyproject.toml` or `uv.lock` | `uv sync --locked`; Ruff lint and format check; mypy strict; pytest with an 80% coverage floor; build the function and runtime packages and print their SHA-256 hashes (nothing is uploaded) | yes | none |
| `terraform` (new) | PRs touching `infra/aws/**` | `terraform fmt -check` and `validate` for every root; `terraform plan` for `permanent` and `lab`, posted as a PR comment. Those two roots read your personal values from SSM parameters, so CI plans with the real values and needs no variables. `bootstrap` and `dashboards` are formatted and validated only | yes | read-only plan role, OIDC |
| `platform-render` (new) | PRs touching `platform/**` | `kustomize build` of the `cloud=aws` overlay; `helm template` for chart bundles; a search for `latest` tags and unpinned versions | yes | none |

### Stage to gate

| Stage | Blocks the merge when |
|---|---|
| Lint and types | Ruff or mypy reports anything |
| Tests | any test fails, or line coverage is under 80% (REQ-150.1) |
| Requirement citations | until u2's report exists: the search lists a u1 REQ ID that no test cites (REQ-151.1) |
| Packaging | a package fails to build |
| Terraform | `fmt` or `validate` fails, or `plan` errors |
| Platform render | a bundle fails to render, or an unpinned image or tag is found |
| Evidence | the PR description lacks `Requirements:` or `AI involvement` |

The new checks become required only when you add them to the `main` ruleset after the CI PR merges. Only you can change the ruleset.

### The plan job, which runs PR code with a cloud role

`terraform plan` executes the PR's Terraform, so it is the one job where PR code meets a cloud credential. It is held in by four limits:
- It runs only for PRs from this repository. Forks get no role.
- The plan role's trust is limited to this repository's `pull_request` and `main` workflows.
- The role is read-only. It is refused secret values (REQ-013.1), and its only write is the state lock.
- The state is kept free of secrets that matter: the agent's Rancher token is written by the configuration script, never by Terraform; the Grafana token is supplied at apply time and never stored.

One secret does reach state: the Cognito app client's secret, which Terraform marks sensitive and redacts from plan output. A PR that tried to print it would show in review. This is accepted for Phase 1. u2's guardrails, which run privileged checks from `main` (REQ-008), revisit it.

## The CI PR comes first, as a guardrail change

The three new workflows live under `.github/`, which REQ-001 and REQ-007 make a protected path. So:
- they arrive in their own PR, before u1's feature PRs;
- you review that PR as a guardrail change, and once u2 exists, label it `guardrail-change`;
- the coding agent writes the workflow files only in that PR, and never edits them inside a feature PR.

## Deployment

### Per PR, in the Bolt plan's order

| PR | Contents | After you merge it |
|---|---|---|
| CI | the three workflows | add the required checks to the ruleset |
| 1. `feat/REQ-020-lab-vpc-eks-rancher` | bootstrap, the permanent layer's base (state, certificate, Cognito, Grafana, CI plan role), the lab layer (VPC, EKS, Rancher host, load balancers, DNS), the Rancher configuration script | apply bootstrap (once), then `permanent`, then `lab`; run the configuration script |
| 2. `feat/REQ-023-demo-telemetry-alerts` | Fleet bundles for the demo, its flags and the Collector; Prometheus rule groups and alert manager routing; the dashboard | apply `permanent` for the rules and the dashboard; Fleet deploys the bundles by itself |
| 3. `feat/REQ-030-intake-ledger` | intake, ledger library, incident table, both queues, notifier, alarms | build the packages, then apply `permanent` |
| 4. `feat/REQ-034-session-rancher-read` | session starter, agent runtime and Gateway (permanent); the `k8s_read` target and LC19 (lab), placed as ADR-0002 records | build the packages, then apply `permanent`, then `lab` |

### What you run

1. `git switch main && git pull`, in your admin terminal, with the admin profile.
2. `make package`, which builds the function and runtime packages reproducibly:
   - `uv` targets arm64 Linux;
   - entries are sorted;
   - timestamps are fixed from the commit time.

   It prints a manifest of each file's SHA-256 hash, which you compare with the manifest from the CI run of the merged commit. File hashes are compared, not the zip's, so a difference in archive metadata alone does not count as a mismatch.
3. `terraform -chdir=infra/aws/<root> plan -out=plan.tfplan`, read it, then `terraform -chdir=infra/aws/<root> apply plan.tfplan`. Your personal values come from the SSM parameters, not your shell. The one apply-time value is the short-lived Grafana token, and only for `infra/aws/dashboards`. Nothing personal goes into Git.
4. For the lab layer, run the Rancher configuration script. It is safe to run again.

There is no automatic deployment in u1. Merging is the release; applying is yours.

## Rollback

| What changed | How to roll back |
|---|---|
| Python code, Terraform, alert rules | revert PR, merge it, apply the same root again |
| Fleet bundles | revert PR; Fleet syncs the reverted `main` |
| Incident data | point-in-time recovery into a new table, swapped in through `permanent` (RD-7) |
| A broken lab | destroy and rebuild the lab layer; the permanent layer and its history are untouched |

Every deploy-affecting PR states its rollback in "Risk and rollback" (team practice).

## Secrets in delivery

- **CI:** no secrets. OIDC only, and `GITHUB_TOKEN` with the least permissions each job needs: read contents, and write PR comments for the plan job.
- **Apply:** your admin profile. Your personal values come from SSM parameters in the account; the Grafana token, for the dashboards root only, lives only in your shell.
- **Runtime:** the Slack URL and the agent's Rancher token stay in their stores and are read at use (SD-5).

## Skeleton verification

The command you approve for the skeleton checkpoint is chosen in Code Generation. Its expected shape is `tools/skeleton/verify.sh`, run by you after you inject the fault. It:
1. polls the incident table and the metrics, read-only;
2. checks steps 3 to 6 of the skeleton acceptance scenario;
3. runs the access reviews and the Gateway refusal check with the agent's token, which only your terminal can read (BR7.4);
4. prints a pass or fail per step.
