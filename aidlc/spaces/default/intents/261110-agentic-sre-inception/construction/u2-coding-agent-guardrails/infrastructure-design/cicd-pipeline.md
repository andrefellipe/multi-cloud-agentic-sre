# CI/CD pipeline: u2-coding-agent-guardrails

Sources:
- `construction/u2-coding-agent-guardrails/nfr-design/security-design.md` (SD-1 to SD-15) and `construction/u2-coding-agent-guardrails/nfr-design/logical-components.md` (GC1 to GC14);
- the CodingAgentGuard and GuardrailCiGate entries in `inception/domain-design/components.md`;
- workflows W7 to W10 and open question 2 in `construction/u2-coding-agent-guardrails/functional-design/functional-spec.md`;
- contract C11 in `inception/contract-design/contract-summary.md`;
- the repository on `main` today: four workflows; a `main` ruleset with five required checks, no approvals and no bypass; and `guard-bash.sh` wired to the Bash tool only.

u2 is a library unit. It deploys no service and builds no lab resource. So this file is its whole infrastructure design:
- the checks every PR passes;
- the one AWS role and the GitHub settings behind those checks;
- the order in which u2's pieces go live;
- how to undo each piece.

## 1. Required checks after u2

GitHub matches a required check by its name and by the app that reports it; it does not look at the workflow or the event. Every check below is pinned to the GitHub Actions app, so a status posted by anything else does not count. Two rules follow:
- **Every check runs on every PR, with no path filter.** A check skipped by a path filter stays pending and blocks the PR. One exception stays from u1: `terraform-plan` runs only for branches in this repository, so a PR from a fork waits until you push its branch here. Every PR the agent opens comes from a branch in this repository.
- **A PR's own workflow must never report a gate check's name.** The agent's token cannot add or change workflows, and `.github/` needs your label.

| Check | Workflow | Event | Runs | Credentials | Requirements | Change with u2 |
|---|---|---|---|---|---|---|
| `pr-evidence` | `guardrail-gate.yml` | `pull_request_target` | `main`'s copy | read-only token | C10, REQ-008.1 | moved from `methodology-checks.yml` |
| `guardrail-paths` | `guardrail-gate.yml` | `pull_request_target` | `main`'s copy | read-only token | REQ-007.1 | new |
| `settings-wiring` | `guardrail-gate.yml` | `pull_request_target` | `main`'s copy | read-only token | REQ-009.1 | new |
| `iam-simulation` | `guardrail-gate.yml` | `pull_request_target`, and a daily `schedule` | `main`'s copy | OIDC to the simulation role, in the `guardrail-gate` environment | REQ-013.1 | new |
| `guard-tests` | `methodology-checks.yml` | `pull_request` | the PR's code | `contents: read` | REQ-015.1, REQ-005.3 | new; absorbs today's `test-guard.sh` step |
| `oidc-only` | `methodology-checks.yml` | `pull_request` | the PR's code | `contents: read` | REQ-152.1 | new |
| `python-quality` | `python-quality.yml` | `pull_request` | the PR's code | `contents: read` | REQ-150.1, REQ-151.1 | unchanged name; covers the guard's Python |
| `platform-render` | `platform-render.yml` | `pull_request` | the PR's code | `contents: read` | REQ-150.1, REQ-112.1 | unchanged name; ShellCheck and pin check extended |
| `terraform-fmt-validate` | `terraform.yml` | `pull_request` | the PR's code | `contents: read` | REQ-150.1 | unchanged |
| `terraform-plan` | `terraform.yml` | `pull_request` | the PR's code | OIDC to the read-only plan role | REQ-152.1 | unchanged; u2 adds nothing to its role |

SD-12's `quality`, `pinning` and `traceability` keep running as steps of `python-quality`, `platform-render` and `terraform-fmt-validate`. u2 extends those steps rather than renaming checks the ruleset already requires:
- **ShellCheck** also covers `tools/claude-hooks/*.sh` from rollout step 6. That step adds the launch script, `tools/claude-hooks/start-claude.sh`, and removes the shell guard. The launch script sits under a protected path, so the label gate covers it too.
- **The pin check** stops skipping `methodology-checks.yml`. u2 pins that workflow's checkout by commit SHA and its runner as `ubuntu-24.04`.
- **The REQ citation step** gains u2's list, `tests/u2/req-ids.txt`, beside `tests/u1/req-ids.txt`.

GitHub evaluates required checks from `pull_request_target` runs as it does from `pull_request` runs. Step 4 of the rollout (section 5) confirms that on a real PR before any gate check becomes required.

## 2. The privileged gate workflow

`.github/workflows/guardrail-gate.yml` (GC9):

| Setting | Value | Why |
|---|---|---|
| Triggers | `pull_request_target` (opened, reopened, edited, synchronize, labeled, unlabeled, ready_for_review); a daily `schedule`; `workflow_dispatch` | Label changes and body edits run the gate again; the daily run catches IAM drift between PRs (BR6.8) |
| Checkout | The base branch only, with `persist-credentials: false`; never a PR ref | REQ-008.1 |
| Permissions | `{}` at the top; each job asks for `contents: read` and `pull-requests: read`; only `iam-simulation` adds `id-token: write` | Least privilege |
| PR data | Through the API and environment variables only, never inside a `run` script's text | No script injection from PR text |
| Concurrency | One group per PR; a newer run cancels an older one | The latest label state decides |
| On `schedule` | Only `iam-simulation` runs; the PR jobs skip | There is no PR to read |
| Pins | Actions by commit SHA; runner `ubuntu-24.04` | REQ-112.1 |
| Failure notice | GitHub's own e-mail for a failed scheduled run, sent to whoever last changed the schedule, which is you (section 8) | Drift found between PRs reaches you |
| Schedule limit | In a public repository, GitHub silently turns a scheduled workflow off after 60 days without activity. The per-PR run is the real control, and the daily run is best effort. The runbook's phase-gate checks read the workflow's state with `gh api` and turn it back on if needed | A long idle spell must not hide drift |

The jobs:
- **`guardrail-paths`.**
  - Reads the protected paths from `main`'s copy of `tools/claude-hooks/guard-policy.toml`, which is what the checkout holds.
  - Pages through the PR's changed files and matches both names of each (SD-11).
  - Passes only when no protected path changed, or the `guardrail-change` label is on the PR and its latest `labeled` event is yours.
- **`settings-wiring`.**
  - Fetches the PR's `.claude/settings.json` and `tools/claude-hooks/settings.hooks.json` at the head commit, as text.
  - Holds the fixed properties in its own code, from `main`: one catch-all PreToolUse entry for the guard, `onFailure: block`, a timeout of 30, a guard command that starts uv by absolute path and runs `tools/claude-hooks/guard.py` with `-I -S`, and no `disableAllHooks`.
  - Compares the rest of the guard command with `main`'s `settings.hooks.json`. When the PR carries your label, it compares with the PR's own copy instead, so a change to the wiring, such as a new uv path, lands in one labelled PR. This refines SD-10's "compares the PR's file against this shape".
- **`pr-evidence`.** Runs `main`'s `tools/ci/check_pr_body.py` with the body from an environment variable.
- **`iam-simulation`.**
  - Runs in the `guardrail-gate` environment and assumes the simulation role through `aws-actions/configure-aws-credentials`, pinned by SHA.
  - Calls `iam simulate-principal-policy` on the live read-only role with every expected allow and deny case, and fails unless each one matches (BR6.8).
  - Fails when the environment's secrets are missing, so it never passes without checking. It becomes required only after it has passed (section 5).

## 3. The unprivileged checks

`methodology-checks.yml` (GC10):
- **`guard-tests`.**
  - Installs uv with the same SHA-pinned action, version and checksum as `python-quality.yml`.
  - Runs the guard's pytest suite through uv: blocked and allowed cases for every rule; the meta-test that each rule has both kinds; and the benchmark with its CI margin (REQ-005.3).
  - Until the shell guard is retired (section 5, step 6), it also runs `test-guard.sh`.
- **`oidc-only`.** Scans `.github/workflows/` and fails on either of these:
  - a static AWS key, as an `aws-access-key-id` input or an `AWS_ACCESS_KEY_ID` variable;
  - a role assumed from anything other than the plan role's secret or the simulation environment's secret.
- **Both jobs** pin their actions by SHA and run on `ubuntu-24.04`, with `contents: read` and no cloud access.

## 4. AWS and GitHub resources

| Resource | Where | Settings | Created by |
|---|---|---|---|
| Simulation role `sre-lab-ci-iam-simulation` (GC11) | `infra/aws/permanent/ci.tf` | Trusts the account's existing GitHub OIDC provider, with `aud` `sts.amazonaws.com` and `sub` exactly `<repository>:environment:guardrail-gate`. One permission: `iam:SimulatePrincipalPolicy` on the live read-only role. One-hour sessions. No cost | Terraform PR; you apply from `infra/aws/permanent` |
| `guardrail-gate` environment (GC14) | GitHub repository settings | Deployment branches: `main` only. Secrets: the simulation role's ARN and the live read-only role's ARN, so the account ID stays masked. No required reviewers, so runs never wait | You, with `gh api` |
| `guardrail-change` label | GitHub repository | You add it to approve a protected-path change | You, with `gh label create` |
| Agent machine user and token (GC13) | GitHub; your Keychain | A collaborator with write access. Fine-grained token for this repository only: contents and pull requests read and write, metadata read; no workflows, administration or environments; expires within a year | You (W9) |
| `main` ruleset (GC12) | GitHub repository settings | The ten required checks of section 1, each pinned to GitHub Actions; one approval; stale approvals dismissed; no bypass list; force pushes and deletions blocked. "Require approval of the most recent push" stays off, because in section 8's flow you make that push. Every PR is opened by the machine user (decision Q7), so you can always approve it | You, with `gh api`, after the machine user's first PR merges |
| Actions approval setting | GitHub repository settings | "Allow GitHub Actions to create and approve pull requests" stays off, so no workflow can supply the approval | You; read back with `gh api` |

The live read-only role is an IAM Identity Center permission set, so its ARN carries the generated `AWSReservedSSO_` name. Code Generation scopes the simulation permission to that role by path and name prefix, and never to `*`.

## 5. Rollout order

The order keeps every PR mergeable. A `pull_request_target` check runs only once its workflow is on `main`, and a check becomes required only after it has passed on a real PR. Steps 1 to 6 change workflows or the guard, so they land before the agent switches to its own identity, whose token cannot change workflows. Until step 9 the gate checks are not required, so you merge each step's PR only with every check green, `guardrail-paths` included.

| Step | What | Who | Done when |
|---|---|---|---|
| 1 | The guard package, its policy and its tests in `tools/claude-hooks/`, with `test-guard.sh`'s cases ported; the `guard-tests` job added beside today's checks | PR | `guard-tests` passes. Nothing is wired yet |
| 2 | The simulation role | Terraform PR; you apply | The plan shows one role and its policy; the apply is done |
| 3 | The `guardrail-gate` environment and its secrets, and the `guardrail-change` label | You, with `gh api` and `gh label create` | A read-back with `gh api` matches |
| 4 | The gate workflow. `pr-evidence` reports from both workflows until step 5 | PR | On the next PR, all four gate checks appear on its head commit and pass. On a test PR, a `pull_request` job cannot assume the simulation role |
| 5 | `methodology-checks.yml`: the old `pr-evidence` job goes, `oidc-only` is added, pins | PR with your label | Each check reports once, and `guardrail-paths` passes with your label |
| 6 | The settings wiring (catch-all matcher, uv) and the launch script; `guard-bash.sh` and `test-guard.sh` removed | PR with your label. You install the settings from your own terminal and restart Claude Code with the launch script | `guardrail-paths` and `settings-wiring` pass; a command the guard must block is refused and logged by the new guard |
| 7 | Machine user, token, Keychain entry and git credential helper (W9) | You | In the session, `gh api user` shows the agent's login |
| 8 | The first PR from the machine user | Agent | It merges under today's ruleset |
| 9 | The ruleset change and the Actions approval setting | You, with `gh api`; save the old ruleset JSON first | A read-back matches section 4 |

Two records go with this rollout:
- **An ADR** for the agent's identity and the one-approval ruleset (decisions Q1, Q6 and Q7), with C11's new check set. C11 is a safety-relevant contract, so its change is recorded this way.
- **The team practice on approvals.** It changes after step 9 through AI-DLC's learning step, not by editing `team.md`.

## 6. Rollback

After step 9, a revert PR follows section 8: you push the branch, the agent opens the PR, and you approve it. The break-glass of W10, lowering the ruleset for one merge, is only for when the agent's identity is unavailable.

| Piece | Sign it has gone wrong | Undo |
|---|---|---|
| The guard (steps 1 and 6) | Claude Code blocks calls it should allow, or every call | From your own terminal, install `main`'s previous `settings.hooks.json` and restart Claude Code; then a revert PR with your label |
| The gate workflow (step 4) | Gate checks fail on PRs that are fine | A revert PR with your label. If the broken gate also blocks the revert, take that check out of the ruleset with `gh api`, merge, and put it back (W10's break-glass) |
| The simulation role (step 2) | It cannot be assumed, or has the wrong permission | A revert PR, which you apply. `iam-simulation` fails meanwhile, which holds merges |
| The ruleset (step 9) | Merges are blocked unexpectedly | Re-apply the JSON you saved before the change, with `gh api` |
| The machine user (step 7) | Its token is lost or leaked | Revoke it and make a new one (W10) |

## 7. Secrets in CI/CD

- **No AWS key anywhere.** Both roles are assumed through OIDC (REQ-152.1), and `oidc-only` fails any workflow that names a static key.
- **Role ARNs are secrets only so GitHub masks the account ID in logs.** The simulation role's and the read-only role's ARNs live in the `guardrail-gate` environment, where only that environment's jobs can read them.
- **The privileged jobs hold a read-only `GITHUB_TOKEN`.** PR text reaches them only through environment variables.
- **The agent's token stays out of GitHub.** It lives in your Keychain and reaches only the Claude Code session, through the launch script.

## 8. Changing a guardrail after u2

Once step 6 is live, the agent cannot write protected paths. These include the guard and its policy, `tools/ci/`, `.github/`, the settings files and the audit log. A change there goes like this:
1. The agent drafts it outside those paths, for example as a patch under `build/`.
2. You apply it from your own terminal, commit it and push the branch. You push any workflow change this way too, since the agent's token cannot change workflows.
3. The agent opens the PR as its machine user, as it opens every PR (decision Q7). GitHub stops only a PR's author from approving it, so after step 9 you can still give the one approval.
4. You add the `guardrail-change` label, approve and merge. The label counts because its latest `labeled` event is yours, the repository owner's, whoever opened the PR.

The agent never approves or merges a PR. Its token could, but the guard blocks both, including through `gh api` (BR3.5).
