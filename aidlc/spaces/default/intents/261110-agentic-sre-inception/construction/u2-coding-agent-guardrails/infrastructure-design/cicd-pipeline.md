# CI/CD pipeline: u2-coding-agent-guardrails

Sources:
- `construction/u2-coding-agent-guardrails/nfr-design/security-design.md` (SD-1 to SD-17) and `construction/u2-coding-agent-guardrails/nfr-design/logical-components.md` (GC1 to GC17), reworked for Azure on 2026-12-10 (ADR-0013);
- the CodingAgentGuard and GuardrailCiGate entries in `inception/domain-design/components.md`;
- workflows W7 to W12 and open question 2 in `construction/u2-coding-agent-guardrails/functional-design/functional-spec.md`;
- contract C11 in `inception/contract-design/contract-summary.md`;
- the repository and its settings on 2026-12-10:
  - four workflows: `methodology-checks.yml`, `platform-render.yml`, `python-quality.yml` and `terraform.yml`;
  - a `main` ruleset with five required checks (`pr-evidence`, `python-quality`, `terraform-fmt-validate`, `terraform-plan` and `platform-render`), no approvals and no bypass;
  - `guard-bash.sh` wired to the Bash tool only;
  - `tools/ci/check_plan.py`, whose `role-scope` rule (REQ-102.1) refuses any role assignment wider than one resource;
  - the lab's Key Vaults in role-based access mode (`rbac_authorization_enabled = true` in `infra/azure/permanent/key_vault.tf`), as REQ-013.2 requires.

u2 is a library unit. It deploys no service and builds no lab resource. So this file is its whole infrastructure design:
- the checks every PR passes, and the review action;
- the Azure role, Entra identities and GitHub settings behind them;
- the order in which u2's pieces go live;
- how to undo each piece.

## 1. Required checks after u2

GitHub matches a required check by its name and by the app that reports it; it does not look at the workflow or the event. Every check below is pinned to the GitHub Actions app, so a status posted by anything else does not count. Two rules follow:
- **Every check runs on every PR, with no path filter.** A check skipped by a path filter stays pending and blocks the PR. One exception stays from u1: the plan inside `terraform-plan` runs only for branches in this repository, so a PR from a fork waits until you push its branch here. Every PR the agent opens comes from a branch in this repository.
- **A PR's own workflow must never report a gate check's name.** The agent's token cannot add or change workflows, and `.github/` needs your label.

| Check | Workflow | Event | Runs | Credentials | Requirements | Change with u2 |
|---|---|---|---|---|---|---|
| `pr-evidence` | `guardrail-gate.yml` | `pull_request_target` | `main`'s copy | read-only token | C10, REQ-008.1 | moved from `methodology-checks.yml` |
| `guardrail-paths` | `guardrail-gate.yml` | `pull_request_target` | `main`'s copy | read-only token | REQ-007.1, REQ-007.4 | new |
| `settings-wiring` | `guardrail-gate.yml` | `pull_request_target` | `main`'s copy | read-only token | REQ-009.1 | new |
| `read-only-role` | `guardrail-gate.yml` | `pull_request_target`, a daily `schedule`, `workflow_dispatch` | `main`'s copy | OIDC as the role-check identity, in `guardrail-checks` | REQ-013.1, REQ-013.3 | new |
| `guard-tests` | `methodology-checks.yml` | `pull_request` | the PR's code | `contents: read` | REQ-015.1, REQ-005.3 | new; absorbs today's `test-guard.sh` step |
| `oidc-only` | `methodology-checks.yml` | `pull_request` | the PR's code | `contents: read` | REQ-152.1 | new |
| `python-quality` | `python-quality.yml` | `pull_request` | the PR's code | `contents: read` | REQ-150.1, REQ-151.1 | unchanged name; covers the guard's and the CI scripts' Python |
| `platform-render` | `platform-render.yml` | `pull_request` | the PR's code | `contents: read` | REQ-150.1, REQ-112.1 | unchanged name; ShellCheck and the pin check extended |
| `terraform-fmt-validate` | `terraform.yml` | `pull_request` | the PR's code | `contents: read` | REQ-150.1 | unchanged |
| `terraform-plan` | `terraform.yml` | `pull_request` | the PR's code; its plan job `terraform-plan-azure` waits for your approval | OIDC as the plan identity, in `terraform-plan` | REQ-152.1, REQ-013.2 | `check_plan.py` gains one reviewed exception (section 5) |

These run too, but are not required:
- `report-drift`, in `guardrail-gate.yml`, on the schedule and on a manual run only;
- the review action, `claude-review`, which is advisory (REQ-074.1);
- `terraform-plan-azure`, whose result `terraform-plan` carries.

SD-12's `quality`, `pinning` and `traceability` keep running as steps of `python-quality`, `platform-render` and `terraform-fmt-validate`. u2 extends those steps rather than renaming checks the ruleset already requires:
- **ShellCheck** also covers `tools/claude-hooks/*.sh`. Rollout step 10 adds the launch script and `land-staged.sh` there, and removes the shell guard. Both scripts sit under a protected path, so the label gate covers them too.
- **The pin check** covers the two new workflows, the review action's SHA and `.mcp.json`.
- **The REQ citation step** gains u2's list, `tests/u2/req-ids.txt`, beside `tests/u1/req-ids.txt`.

GitHub evaluates required checks from `pull_request_target` runs as it does from `pull_request` runs. Rollout step 6 (section 6) confirms that on a real PR before any gate check becomes required.

## 2. The privileged gate workflow

`.github/workflows/guardrail-gate.yml` (GC9):

| Setting | Value | Why |
|---|---|---|
| Triggers | `pull_request_target` (opened, reopened, edited, synchronize, labeled, unlabeled, ready_for_review); a daily `schedule`; `workflow_dispatch` | Label changes and body edits run the gate again. The daily run catches drift between PRs (BR6.8). A manual run checks a repair at once (SD-11) |
| Checkout | The base branch only, with `persist-credentials: false`; never a PR ref | REQ-008.1 |
| Permissions | `{}` at the top. Each PR job asks for `contents: read` and `pull-requests: read`. `read-only-role` adds `id-token: write`. `report-drift` asks for `issues: write` alone | Least privilege |
| PR data | Through the API and environment variables only, never inside a `run` script's text | No script injection from PR text |
| Concurrency | One group per PR, and one for the scheduled and manual runs; a newer PR run cancels an older one | The latest label state decides |
| On `schedule` and `workflow_dispatch` | Only `read-only-role` and `report-drift` run; the PR jobs skip | There is no PR to read |
| Pins | Actions by commit SHA; runner `ubuntu-24.04` | REQ-112.1 |
| Schedule limit | In a public repository, GitHub disables a scheduled workflow after 60 days without activity, PR triggers included. The next PR's gate checks then wait. You run `gh workflow enable guardrail-gate.yml` from your own terminal (SD-11) | A long idle spell shows up at the next PR, where the live role is checked anyway |

The jobs:
- **`guardrail-paths`.**
  - Reads the protected paths from `main`'s copy of `tools/claude-hooks/guard-policy.toml`, which is what the checkout holds.
  - Pages through the PR's changed files and matches both names of each (SD-11).
  - Passes only when no protected path changed, or the `guardrail-change` label is on the PR and its latest `labeled` event is yours.
  - Fails while the PR still holds `guardrail-staging/` (SD-13).
- **`settings-wiring`.**
  - Fetches the PR's `.claude/settings.json` and `tools/claude-hooks/settings.hooks.json` at the head commit, as text.
  - Holds the fixed properties in its own code, from `main`:
    - one catch-all PreToolUse entry for the guard, with `onFailure: block` and a timeout of 30;
    - a guard command that starts uv by absolute path, names CPython 3.12, and runs `tools/claude-hooks/guard.py` with `-I -S`;
    - no `disableAllHooks`.
  - Compares the rest of the guard command with `main`'s `settings.hooks.json`. When the PR carries your label, it compares with the PR's own copy instead, so a change to the wiring, such as a new uv path, lands in one labelled PR.
- **`pr-evidence`.** Runs `main`'s `tools/ci/check_pr_body.py` with the body from an environment variable.
- **`read-only-role`.**
  - Runs in the `guardrail-checks` environment. It fetches the role's Terraform file as text: the PR head's on a PR, `main`'s otherwise.
  - Signs in with `azure/login`, pinned by SHA, with the environment's `AZURE_CLIENT_ID`, `AZURE_TENANT_ID` and `AZURE_SUBSCRIPTION_ID`.
  - Runs `tools/ci/check_read_only_role.py`, standard-library Python started through uv as in `python-quality`. It makes the checks of SD-11 steps 1 to 3 through `az rest` GET calls to Azure Resource Manager and Microsoft Graph.
  - Reads the agent user's eligible directory roles as well as its active ones, which `RoleManagement.Read.Directory` already covers. Eligible roles exist only where the tenant has Privileged Identity Management, which needs an Entra ID P2 licence. Whether the lab tenant has it is read, not assumed. Without the licence, Graph refuses the request with a licence error. The script treats exactly that error as "no eligible roles can exist" and says so in its output; any other error fails the check. Code Generation takes the error's code from the live answer, and step 6 of section 6 records which answer the lab tenant gives.
  - Prints pass, or findings from SD-11's fixed vocabulary, and hands the same words to `report-drift` as a job output. The script rejects any word outside the vocabulary.
  - Fails when the environment's secrets are missing or the sign-in fails, so it never passes without checking. It becomes required only after it has passed and has failed on each planted violation (section 6, step 6).
- **`report-drift`.**
  - Needs `read-only-role` and runs whatever its result, on the schedule and on a manual run only. No checkout, no OIDC token.
  - With the `gh` CLI and the job's token, it finds the open issue labelled `guardrail-drift`. On a failure, or when `read-only-role` was cancelled or skipped, it comments on that issue or opens one titled "Daily read-only role check failed". On a pass, it closes the issue.
  - Its text is the date, the findings from the vocabulary and a link to the run (SD-11, decision Q1).

## 3. The unprivileged checks

`methodology-checks.yml` (GC10):
- **`guard-tests`.**
  - Installs uv with the same SHA-pinned action, version and checksum as `python-quality.yml`, and CPython 3.12.
  - Runs the guard's pytest suite through uv:
    - blocked and allowed cases for every rule, the dormant AWS rules under a test policy with the switch on;
    - the meta-test that each rule has both kinds;
    - the benchmark, with its CI margin (REQ-005.3).
  - Until the shell guard is retired (section 6, step 10), it also runs `test-guard.sh`.
- **`oidc-only`.** Scans `.github/workflows/` and fails on any of these (SD-12):
  - a client secret, an `AZURE_CREDENTIALS` value, the `creds` input of `azure/login`, `ARM_CLIENT_SECRET`, `ARM_ACCESS_KEY`, a storage key, a SAS token or a static AWS key;
  - an `azure/login` step in a job without one of the three environments;
  - a job whose environment does not match its purpose: `terraform-plan` only for the plan job, `guardrail-checks` only for `read-only-role`, and `claude-review` only for the review job.
- **Both jobs** pin their actions by SHA and run on `ubuntu-24.04`, with `contents: read` and no cloud access.

## 4. The review workflow

`.github/workflows/claude-review.yml` (GC17, SD-16):

| Setting | Value | Why |
|---|---|---|
| Trigger | `pull_request`: opened, ready_for_review, labeled | Decision Q10 (BR6.11) |
| Condition | The PR's head repository is this one; for `labeled`, the label is `claude-review` | No review of forks; other labels do not start one |
| Concurrency | `claude-review-<PR number>`, cancelling a run in progress | A newer run replaces an older one (REQ-130.1) |
| Limits | `timeout-minutes: 10`; the action's `--max-turns 10` | Decision Q3 of NFR Requirements |
| Environment | `claude-review`, with no reviewers and no branch limit | PR branches must reach it; only you change workflows (SD-16) |
| Permissions | `contents: read`, `pull-requests: write`, `id-token: write` | Comments only; OIDC for the review identity |
| Workspace | `main`'s copy: the checkout takes the PR's base commit, with `persist-credentials: false`. Everything Claude Code reads as configuration or instructions (`.claude/`, `CLAUDE.md`, `.mcp.json`), and the review prompt, therefore comes from `main`, never from the PR | A PR cannot run its own hooks or MCP servers, or rewrite the reviewer's instructions, inside a job that holds an Azure token and a token that can comment. The label gate cannot stop that, because it is a merge check and the review starts first |
| PR content | Reaches the reviewer only as data. A step before the action writes the PR's diff and its list of changed files with `gh pr diff` to the runner's temporary folder, and the prompt tells the reviewer to read them there | The reviewer sees the whole change without any of it running |
| Project settings | Not loaded by the action. `main`'s settings start the guard through a uv path on your Mac, which does not exist on the runner, so the guard's hook would refuse every call. Code Generation turns project settings off through the action's CLI arguments, if its pinned version has that option; otherwise a step deletes the runner's copy of `.claude/settings.json` before the action starts | Inside the job, the limits are the action's tool list and its caps |
| Steps | Check out `main`'s copy; write the diff; `azure/login`, pinned by SHA; `anthropics/claude-code-action`, pinned by SHA; a last step, run whatever the result, that writes the turns and the input, output and cache tokens to the job summary | REQ-074.1, REQ-130.1 |
| Action settings | `use_foundry` on; the Foundry resource from the environment's `ANTHROPIC_FOUNDRY_RESOURCE`; model `claude-sonnet-5-5`; `github_token` set to the job's token; tools limited to reading files and the action's comment tools; no allowed bots until u6 (BR6.10) | Exact input and tool names come from the action's `action.yml` at the pinned commit, in Code Generation |
| Instructions | A fixed review prompt in `.github/claude-review/prompt.md`, under the protected `.github/`, read from `main`'s copy | A change to the prompt takes effect only once it has merged with your label |

Because the prompt is read from `main`, the PR that adds this workflow finds no prompt yet, and its run stops with that message. The first real review is on the next PR (section 6, step 8).

## 5. Azure, Entra and GitHub resources

| Resource | Where | Settings | Created by |
|---|---|---|---|
| The agent's read-only role, `sre-lab-coding-agent-read-only` (GC11) | `infra/azure/permanent/coding_agent_role.tf`, a protected path | `actions = ["*/read"]`; `not_actions` from the table below; no data actions; assignable at the lab subscription only | Terraform PR; you apply from `infra/azure/permanent` |
| Its one assignment | The same file | Scope: the lab subscription. Principal type `User`. Principal ID `var.coding_agent_object_id`, set on your machine as `TF_VAR_coding_agent_object_id` and never committed. CI plans with the zero GUID, beside the other placeholders in `terraform.yml` | The same PR and apply |
| The plan-check exception | `tools/ci/check_plan.py`, protected | Below | The same PR, with your label once the label gate is live |
| The coding agent's Entra user (GC13) | Your tenant | A member user, MFA registered, in no group and holding no directory role. Its first password goes into your Keychain, never into a file, and it must change it at first sign-in | You, with commands from your own terminal |
| The agent's Azure CLI folder and the local identity file (GC14) | `~/.config/sre-lab-agent/azure/` (0700); `~/.config/sre-lab-guard/identity.toml` (0600) | The user signed in by device code with `AZURE_CONFIG_DIR` set to the folder for that one command. The file names the folder, the user's object ID and tenant, and the machine user's login | You |
| Role-check identity, `sre-lab-ci-role-check` (GC16) | Entra | An app and service principal with no secret and no certificate. One federated credential for `<repository>:environment:guardrail-checks`. A custom role, `sre-lab-ci-role-check-reader`, with `Microsoft.Authorization/roleDefinitions/read` and `Microsoft.Authorization/roleAssignments/read`, at the management group above the subscription. Graph's `GroupMember.Read.All` and `RoleManagement.Read.Directory`, with your admin consent | `infra/azure/bootstrap.sh`, run by you |
| Review identity, `sre-lab-ci-claude-review` (GC16) | Entra | An app and service principal with no secret and no certificate. One federated credential for `<repository>:environment:claude-review`. Cognitive Services User on the Foundry resource | `infra/azure/bootstrap.sh`, run by you |
| `guardrail-checks` environment (GC15) | GitHub repository settings | Deployment branches: `main` only. No reviewers, so runs never wait. Secrets: `AZURE_CLIENT_ID`, `AZURE_TENANT_ID`, `AZURE_SUBSCRIPTION_ID` | You, with `gh api`; the bootstrap script checks it, then sets the secrets |
| `claude-review` environment (GC15) | GitHub repository settings | No branch limit, no reviewers. Secrets: the same three IDs, and `ANTHROPIC_FOUNDRY_RESOURCE` | The same |
| Labels (GC15) | GitHub repository | `guardrail-change` (you approve a protected-path change), `claude-review` (ask for a review), `guardrail-drift` (the drift issue) | You, with `gh label create` |
| Agent machine user and token (GC13) | GitHub; your Keychain | A collaborator with write access. Fine-grained token for this repository only: contents and pull requests read and write, metadata read; no workflows, administration or environments; expires within a year. Stored under the launch script's fixed Keychain service name | You (W9) |
| Code owners file | `.github/CODEOWNERS`, protected | Names you for every path | The machine user's first PR (section 6, step 11), through the staging flow |
| `main` ruleset (GC12) | GitHub repository settings | The ten required checks of section 1, each pinned to GitHub Actions. One approval, which must come from a code owner; stale approvals dismissed; no last-push rule. No bypass list; force pushes and deletions blocked | You, with `gh api`, after the machine user's first PR merges |
| Actions approval setting | GitHub repository settings | "Allow GitHub Actions to create and approve pull requests" stays off, so no workflow can supply the approval | You; read back with `gh api` |

**Why code owners.** The machine user has write access, and on GitHub that is enough for its approval to count. The guard keeps the agent from approving (BR3.5), but that is a check on your Mac. With your name in the code owners file and the ruleset asking for a code owner's approval, only your approval meets the ruleset, so an approval given with the agent's token never counts. A PR you open yourself could not be approved by anyone else either, which already held: the agent opens every PR (decision Q7).

**Running cost.** None of these resources costs money. The review action's model calls are the one running cost. Microsoft bills Claude on Foundry at Anthropic's standard API prices, which for Claude Sonnet 5.5 are:
- $2 per million input tokens and $10 per million output tokens;
- $0.10 per million tokens read from the prompt cache, and $2.50 per million written to it.

An estimate, to be replaced by measured numbers:
- **Per run.** Assume at most 10 turns, and about 40,000 tokens of context a turn: Claude Code's own instructions and tools, the prompt, the diff and the files read. Assume nine tenths of that is read from the cache, and about 1,000 output tokens a turn. That is 400,000 input tokens and 10,000 output tokens, about $0.25: $0.04 of cache reads, $0.10 of cache writes and $0.10 of output. With no cache hits at all, it is about $0.90.
- **Per month.** 76 PRs merged between 2026-11-09 and 2026-12-09. At one or two runs a PR, counting `claude-review` labels added later, that is about 80 to 160 runs: about $20 to $40 a month, and at most about $145 with no cache hits.

Its caps bound each run (REQ-130.1), each run's job summary shows its real tokens, and the lab budget's alerts cover the month. Two weeks after step 8, the measured cost replaces this estimate in the u2 runbook.

**The plan-check exception.** `check_plan.py`'s `role-scope` rule (REQ-102.1) refuses every role assignment wider than one resource, and the agent's assignment sits at the subscription by design (REQ-013.2). The rule gains one exception, written in its own code. It accepts that one assignment only when all of these hold in the plan:
- its address is `azurerm_role_assignment.coding_agent_read_only`, in the `infra/azure/permanent` root;
- its scope is the subscription;
- its role definition is `azurerm_role_definition.coding_agent_read_only`, whose actions all end in `/read`, with no data actions and the subscription as its only assignable scope;
- its principal type is `User`.

Any other wide assignment is refused as before. The tests cover each condition failing on its own. REQ-102.1 keeps the agents' write identities narrow. This assignment is the coding agent's read identity, whose breadth REQ-013 asks for and `read-only-role` checks.

**The role's `not_actions`.** The role excludes every Azure operation behind the `secretReads` list (SD-5). Most of them are POST actions that `*/read` does not grant anyway. They are listed all the same, so the role says in one place what it must never hold, and a later widening of `actions` cannot bring them back:

| `secretReads` entry (BR3.8) | Azure operation | Granted by `*/read`? |
|---|---|---|
| `account get-access-token` | None: Entra issues the token to the CLI | Not applicable; the CLI list blocks it |
| Key Vault secret, key and certificate commands | Data actions such as `Microsoft.KeyVault/vaults/secrets/getSecret/action` | No: the role has no data actions |
| `storage account keys list`, `show-connection-string` | `Microsoft.Storage/storageAccounts/listKeys/action` | No |
| `storage blob`, `file` and `queue download` | Storage data actions | No: the role has no data actions |
| `aks get-credentials` | `Microsoft.ContainerService/managedClusters/listClusterUserCredential/action`, `listClusterAdminCredential/action` and `listClusterMonitoringUserCredential/action` | No |
| `acr login`, `acr credential show` | `Microsoft.ContainerRegistry/registries/listCredentials/action`, and pull data actions | No |
| `appsettings`, `connection-string` and publishing credentials | `Microsoft.Web/sites/config/list/action`, `Microsoft.Web/sites/publishxml/action`, `Microsoft.Web/sites/host/listkeys/action` | No |
| Keys of the lab's other services | `Microsoft.DocumentDB/databaseAccounts/listKeys/action` and `listConnectionStrings/action`, `Microsoft.ServiceBus/namespaces/authorizationRules/listKeys/action`, `Microsoft.OperationalInsights/workspaces/sharedKeys/action`, `Microsoft.CognitiveServices/accounts/listKeys/action` | No |

Code Generation confirms each operation's name with `az provider operation show`, signed in as the agent's user, and drops any that does not exist. One read under `*/read` returns something close to a secret: the Application Insights component returns its connection string. That string is an ingestion address. For `appi-sre-demo`, where local authentication is on, it lets the holder send telemetry, not read it. It stays readable.

## 6. Rollout order

The order keeps every PR mergeable. A `pull_request_target` check runs only once its workflow is on `main`, and a check becomes required only after it has passed on a real PR. Steps 1 to 10 change workflows, CI scripts or the guard, so they land before the agent switches to its own identities in step 10. Until step 12, the new checks are not required, so you merge each step's PR only with every check green, `guardrail-paths` included once it exists.

| Step | What | Who | Done when |
|---|---|---|---|
| 1 | The guard package, its policy and its tests in `tools/claude-hooks/`, with `test-guard.sh`'s cases ported; the `guard-tests` job added beside today's checks | PR | `guard-tests` passes. Nothing is wired yet |
| 2 | The coding agent's Entra user, with MFA | You, with commands | A read-back shows a member user in no group and with no directory role |
| 3 | The agent's read-only role and its assignment, with `check_plan.py`'s exception and its tests | Terraform PR; you approve its plan run and apply with `TF_VAR_coding_agent_object_id` set | The plan shows one role definition and one assignment, and `role-scope` passes; the apply is done |
| 4 | The agent's Azure CLI folder, its device-code sign-in, and the local identity file | You | From your own terminal, with `AZURE_CONFIG_DIR` set to the agent's folder: a lab list works; a Key Vault secret read and a blob read with `--auth-mode login` are refused by Azure (AC1.4.3) |
| 5 | The environments, the labels, and the bootstrap script's two identities | You create the environments and labels; a PR extends `bootstrap.sh`; you run it | The script ends without error. A read-back with `gh api` shows both environments and their secret names. If the management group above the subscription is the tenant's root, the script stops and names the one-time elevation you run first. Once the script has run, you remove that elevation, and a read-back at the root scope shows no User Access Administrator assignment for you |
| 6 | The gate workflow and its scripts in `tools/ci/` | PR | On the next PR, all four gate checks appear on its head commit and pass. A throwaway `pull_request` job on a test PR cannot get a `guardrail-checks` token. You plant, one at a time, an assignment at the management group, one at a resource group, and a group membership. A manual run fails on each with the right finding and opens, then comments on, the drift issue. After you remove them, the next manual run passes and closes it. The first run's output says which answer the lab tenant gave on eligible roles |
| 7 | `methodology-checks.yml`: the old `pr-evidence` job goes, `oidc-only` is added | PR with your label | Each check reports once, and `guardrail-paths` passes with your label |
| 8 | The review workflow and its prompt | PR with your label | On that PR the run stops, naming the missing prompt. After it merges, the next PR gets a review comment, and its job summary shows the run's tokens. A throwaway PR that adds a hook to `.claude/settings.json` and a line to `CLAUDE.md` shows neither in its review job's log or comment; you close it unmerged |
| 9 | The machine user, its token, the Keychain entry and git's credential helper (W9) | You | `gh api user`, with the token in the environment, shows the agent's login |
| 10 | The settings wiring (catch-all matcher, uv), the launch script and `land-staged.sh`; `guard-bash.sh` and `test-guard.sh` removed | PR with your label. Then you clean the selectors out of your shell startup files, install the settings from your own terminal, and restart Claude Code with the launch script | `guardrail-paths` and `settings-wiring` pass. In the new session, the guard refuses and logs a command it must block, `az group list` runs as the agent's user, and `az keyvault secret show` is refused by the guard |
| 11 | The first PR from the machine user: `.github/CODEOWNERS`, written under `guardrail-staging/` | Agent; you land it with `land-staged.sh`, label and merge | It merges under today's ruleset, and the staging flow of section 9 has worked end to end |
| 12 | The ruleset change and the Actions approval setting | You, with `gh api`; save the old ruleset JSON first | A read-back matches section 5 |

Records that go with this rollout:
- **An ADR** for the agent's two identities and the one-approval ruleset with its code-owner rule (decisions Q1, Q6, Q7 and Q8), with C11's new check set (functional design, open question 2). C11 is a safety-relevant contract, so its change is recorded this way.
- **The team practice on approvals.** It changes after step 12 through AI-DLC's learning step, not by editing `team.md`.

## 7. Rollback

After step 12, a revert PR follows section 9: the agent opens it, you push any protected file, and you approve it. The break-glass of W10 and SD-11 is only for when a PR cannot fix the problem: the agent's identity is unavailable, or `main`'s copy of a check is wrong. Then you lower the ruleset for one merge.

| Piece | Sign it has gone wrong | Undo |
|---|---|---|
| The guard (steps 1 and 10) | Claude Code blocks calls it should allow, or every call | From your own terminal, install `main`'s previous `settings.hooks.json` and restart Claude Code; then a revert PR with your label |
| The gate workflow (step 6) | Gate checks fail on PRs that are fine | A revert PR with your label. If the broken check also blocks the revert, take it out of the ruleset with `gh api`, merge, and put it back |
| The agent's role (step 3) | Reads the agent needs are refused, or `read-only-role` fails | A revert or fix PR, which you apply. If the live role drifted instead, `terraform apply` from `main` restores it (SD-11) |
| The bootstrap identities (step 5) | `read-only-role` or the review cannot sign in | Re-run `bootstrap.sh`, which repairs a missing credential or role. To retire an identity, you delete its app from your own terminal |
| The one-time elevation (step 5) | A read-back at the root scope still shows your User Access Administrator assignment | Remove that assignment from your own terminal, then read back again |
| The review workflow (step 8) | Reviews fail or cost more than expected | `gh workflow disable claude-review.yml` from your own terminal at once; then a revert or fix PR with your label |
| The ruleset (step 12) | Merges are blocked unexpectedly | Re-apply the JSON you saved before the change, with `gh api` |
| The machine user (step 9) | Its token is lost or leaked | Revoke it and make a new one (W10) |
| The agent's Entra user (steps 2 and 4) | Its sign-in is lost or exposed | Revoke its sign-in sessions and sign it in again from your own terminal; or disable the account |

## 8. Secrets in CI/CD

- **No cloud secret anywhere.** All three CI identities sign in through GitHub OIDC (REQ-152.1), and `oidc-only` fails any workflow that names a secret credential.
- **IDs are environment secrets only so GitHub masks them.** Each environment holds its identity's client ID, the tenant and the subscription, and `claude-review` also holds the Foundry resource's name. A step's `env:` block is printed before masking can apply, and this repository's logs are public, as `terraform.yml` notes.
- **The privileged jobs hold a read-only `GITHUB_TOKEN`,** except `report-drift`'s issue writes. PR text reaches them only through environment variables.
- **The agent's credentials stay on your Mac.** Its GitHub token sits in your Keychain and reaches only the Claude Code session, through the launch script. Its Azure sign-in sits in its own folder, which the guard keeps the agent from naming. Its first password sits in your Keychain.

## 9. Changing a guardrail after u2

Once step 10 is live, the agent cannot write protected paths. These include the guard and its policy, `tools/ci/`, `.github/`, the settings files, the audit log and the role's Terraform file. A change there goes like this (W12, SD-13):
1. The agent writes the new files under `guardrail-staging/`, at the paths they will have, and opens the PR as its machine user, as it opens every PR (decision Q7).
2. You run `tools/claude-hooks/land-staged.sh` on the PR's branch from your own terminal. It moves each staged file into place and removes the staging folder. You commit and push, and that is how workflow changes reach GitHub too, since the agent's token cannot change workflows.
3. You add the `guardrail-change` label, approve and merge. The label counts because its latest `labeled` event is yours. GitHub stops only a PR's author from approving it, so your approval counts even after your push.

The agent never approves or merges a PR. The guard blocks both, including through `gh api` (BR3.5). If its token were used to approve anyway, the approval would not count, because the ruleset asks for a code owner's approval and the code owners file names only you (section 5).
