# ADR-0025: The coding agent works as its own GitHub and Entra users, and `main` needs your approval as code owner

- Status: Proposed; the review identity's Foundry resource is amended by [ADR-0026](0026-review-action-own-foundry-resource.md); the machine user's token amended here on 2026-12-14 (point 1); the ruleset's other settings noted on 2026-12-20 (point 6); the identity checks tied to the launch on 2026-12-27 (point 1)
- Date: 2026-12-10
- Requirements: REQ-007, REQ-011.3, REQ-012, REQ-013, REQ-014, REQ-073, REQ-074; contract C11

## Context

Claude Code, the coding agent that builds this project, works today under your own identities:

- **GitHub.** Its `gh` and `git push` use your login. A `guardrail-change` label it adds looks exactly like one you add, so the label gate of REQ-007 cannot tell them apart. Contract C11 left that open (requirements review R-01).
- **Azure.** Its Azure CLI uses your default folder, `~/.azure`, signed in as the subscription's owner. REQ-014 rules that out: the agent's CLI must use its own folder, signed in as a read-only identity (REQ-013).
- **AWS.** Its shell still exports the old read-only AWS profile, and `.mcp.json` still lists four AWS MCP servers. Since ADR-0013, nothing the agent needs is on AWS until EKS joins in Phase 5.
- **Approvals.** The `main` ruleset requires five checks and no approval. GitHub forbids approving your own PR, and every PR is yours, so your merge is the only gate (team practice).
- **The review action.** Phase 3's Claude Code GitHub Action was planned on Bedrock through OIDC. ADR-0013 left its route on Azure open.

The u2 design settles these. Its records are under `aidlc/spaces/default/intents/261110-agentic-sre-inception/construction/u2-coding-agent-guardrails/`:

- the functional design's decisions Q1, Q6 and Q7 (2026-11-20), and Q8, Q9 and Q10 (2026-12-10, after the move to Azure), in `functional-spec.md`;
- the NFR design's SD-1, SD-7, SD-13, SD-16 and SD-17, in `security-design.md`;
- the infrastructure design's required checks, resources, rollout order and staging flow, in `cicd-pipeline.md` sections 1, 5, 6 and 9.

The design also changes contract C11, the CI gate, which u2 owns (open question 2 of `functional-spec.md`). C11 is safety-relevant, so its change is recorded here.

The guard that u2 builds runs before each tool call, but it is a check on your Mac that reads command text. The primary control is what the agent's own identities are allowed to do (SD-1). This record is about those identities and the merge gate around them.

## Decision

1. **The coding agent gets its own GitHub identity, a machine user** (Q1, Q6, REQ-007.2).
   - A second GitHub account, added to this repository as a collaborator with write access.
   - Its token is a personal access token (classic) with one scope, `public_repo`: no `workflow` scope and nothing else. It expires within one year. A push that adds or changes a workflow file is refused for lack of the `workflow` scope, which is intended. If the repository ever goes private, the token needs `repo` in place of `public_repo`.
   - **Amended 2026-12-14.** The design first chose a fine-grained token covering this repository only, with contents and pull requests read and write. GitHub's documentation lists "Using fine-grained personal access token to contribute to repositories where the user is an outside or repository collaborator" among fine-grained tokens' gaps, and the machine user is a repository collaborator here, so such a token could not do the agent's work. You chose the classic token with `public_repo` alone (owner's decision, recorded in PR 9's code generation).
   - The token sits in your macOS Keychain. The launch script, `tools/claude-hooks/start-claude.sh`, reads it straight into `GH_TOKEN` for the session. Git in this repository uses the GitHub CLI's credential helper, so pushes go out as the machine user.
   - The guard checks once per session that GitHub sees the machine user's login, and blocks `gh` and remote `git` otherwise. It blocks switching GitHub identity and reading the Keychain (REQ-012.2).
   - **Amended 2026-12-27.** "Once per session" became "once per session and start". Earlier that day, the coding agent's session had been resumed with plain `claude --continue`, without the launch script. The session ID stayed the same and no watched file changed, so the guard kept the GitHub verdict the launch script's start had left. `gh` then ran as your own login and opened PR #102 in your name, which you could not approve. Each verdict now keeps a fingerprint of the launch environment: a SHA-256 digest of the names and values of `GH_TOKEN`, `AZURE_CONFIG_DIR` and every listed sign-in variable that is set. A start with another environment checks again, for GitHub and Azure alike. #102 was closed and reopened by the machine user as #103.
   - The agent opens every PR from the machine user, the ones you ask for included (Q7). It never approves or merges: the guard blocks both, `gh api` included (BR3.5).
2. **The coding agent gets its own Azure identity, an Entra user with a custom read-only role** (Q8, REQ-013.2).
   - A member user in your tenant, with MFA, in no group and holding no directory role. Its first password goes into your Keychain, never into a file.
   - The role, `sre-lab-coding-agent-read-only`, is in Terraform at `infra/azure/permanent/coding_agent_role.tf`, a protected path:
     - `actions = ["*/read"]`, and no data actions;
     - `not_actions` holds every Azure operation behind the guard's list of secret reads, so the role says in one place what it must never hold;
     - the lab subscription is its only assignable scope.
   - It has one assignment, to that user, at the subscription. The user's object ID reaches Terraform from a variable on your machine and is never committed.
   - `tools/ci/check_plan.py`'s `role-scope` rule refuses any assignment wider than one resource (REQ-102.1). It gains one exception, written in its own code, for this assignment only: its address and root, the subscription scope, this role definition with reads only, and principal type `User`.
   - You sign the user in from your own terminal, by device code with MFA, into the agent's own Azure CLI folder, `~/.config/sre-lab-agent/azure/` (mode 0700). A local identity file, `~/.config/sre-lab-guard/identity.toml` (mode 0600, outside the repository), names that folder, the user's object ID and tenant, and the machine user's login.
   - The launch script sets `AZURE_CONFIG_DIR` to that folder. It clears every other `AZURE_` and `ARM_` variable, every AWS and `UV_` variable, and `GITHUB_TOKEN` and `GH_CONFIG_DIR` (REQ-014.1).
   - Before the session's first Azure read, the guard checks the folder, then the object ID, tenant and identity type in one access token, which it reads and drops in memory (REQ-012.1). It blocks any command that picks another folder, sign-in or credential (REQ-012.2). A sign-in selector in a shell startup file fails the check (REQ-012.3).
3. **The AWS CLI is blocked until Phase 5** (Q9, REQ-011.3). So is every AWS MCP tool that calls AWS, and the launch script sets no AWS profile. The AWS read model and identity check stay in the guard behind a policy switch, `awsEnabled = false`, and come on with EKS.
4. **The review action reaches Claude on Foundry through GitHub OIDC** (Q10, REQ-074.1).
   - `.github/workflows/claude-review.yml` runs `anthropics/claude-code-action` with Claude Sonnet 5.5 when a PR opens, is marked ready for review, or gets the `claude-review` label. It never runs for a fork.
   - It signs in, in the `claude-review` environment, as its own Entra identity, `sre-lab-ci-claude-review`: an app with no secret and no certificate, one federated credential for that environment, and Cognitive Services User on the Foundry resource. No model secret is stored anywhere.
   - It checks out `main`'s copy and loads no project settings. The PR reaches it only as a diff written to the runner's temporary folder, so none of the PR's hooks, MCP servers or instructions run.
   - It can only comment: `contents: read`, `pull-requests: write` and `id-token: write`, at most 20 turns and 10 minutes. The limit was 10 until 2026-12-15, when two large pull requests (#94 and #95) needed 12 and 15 turns, at $0.41 and $0.25; past the limit the comments posted, but the check failed. It is advisory, not a required check.
   - If the action cannot use Foundry, the fallback is a Claude subscription token stored as a secret of that environment, and an ADR records why before that change merges (REQ-074.2).
5. **CI checks the agent's role with an identity of its own** (SD-17, REQ-013.1, REQ-013.3).
   - `sre-lab-ci-role-check` is an app with no secret and no certificate, with one federated credential for the `guardrail-checks` environment. That environment admits runs from `main` only.
   - It holds two kinds of read access and nothing else:
     - a custom role, `sre-lab-ci-role-check-reader`, with `Microsoft.Authorization/roleDefinitions/read`, `Microsoft.Authorization/roleAssignments/read` and `Microsoft.Resources/subscriptions/read`, at the management group above the subscription. The third was added on 2026-12-14, before the role was first created: REQ-013.3 names the first two only, but the check also has to sign in to the subscription and ask Azure Resource Graph which management groups are above it, and both need to read the subscription's own record;
     - Microsoft Graph's `GroupMember.Read.All` and `RoleManagement.Read.Directory`, with your admin consent.
   - On every PR, daily and on a manual run, `read-only-role` checks the role's Terraform text and the live role, that the role has exactly one assignment, to a user, and that this user holds no other Azure role at any scope from the management groups down, belongs to no group and holds no directory role. A failing daily run opens or comments on one `guardrail-drift` issue.
   - `infra/azure/bootstrap.sh` creates both CI identities, in the same way as the plan identity, and you run it.
6. **`main` needs one approval, from a code owner, and has no bypass** (Q7, REQ-007.3, REQ-073.1).
   - The ruleset requires the ten checks of point 8 for every author, each pinned to the GitHub Actions app.
   - It requires one approving review, which must come from a code owner. New commits dismiss an approval. There is no rule that the last push be approved by someone else, so you can push to the agent's branch and still approve.
   - Force pushes and deletions stay blocked, and there is no bypass list.
   - `.github/CODEOWNERS` names you for every path.
   - The repository setting that lets GitHub Actions create and approve pull requests stays off.
   - **The rule's other settings stay as GitHub set them** (noted on 2026-12-20, when the ruleset was applied). Rollout step 12 changes only what this point names. GitHub's pull request rule also carries:
     - all three merge methods allowed, so squash-only merging stays team practice, not a rule;
     - no required reviewers by file pattern;
     - no required resolution of review threads;
     - GitHub's extra approval for unattributed changes, a public-preview setting that is on by default. It asks for one more approval on a pull request that Copilot opens without a human collaborator. The machine user is a user account, so it does not apply here: #98, the first pull request under the new ruleset, merged on your one approval.
   - **Why code owners.** The machine user has write access, and on GitHub a write collaborator's approval counts. The guard keeps the agent from approving, but that check is on your Mac. With the code-owner rule, only your approval meets the ruleset, so an approval given with the agent's token never counts.
   - **Order.** The machine user's first PR, the one that adds the code owners file, merges under today's ruleset. Only then do you apply the new ruleset (rollout step 12). So no PR ever waits for an approval nobody can give.
7. **A change to a protected path goes through a staging folder** (REQ-007.4, `cicd-pipeline.md` section 9). The protected paths include the guard and its policy, `tools/ci/`, `.github/`, the settings files, the audit log and the role's Terraform file.
   1. The agent writes the new files under `guardrail-staging/`, at the relative paths they will have, and opens the PR as the machine user.
   2. You run `tools/claude-hooks/land-staged.sh` on the PR's branch from your own terminal. It copies each staged file into place and removes the staging folder. You commit and push. This is also how workflow changes reach GitHub, since the agent's token cannot push them.
   3. You add the `guardrail-change` label, review, approve and merge. The label counts because its latest `labeled` event is yours. Your approval counts because the PR's author is still the machine user.

   `guardrail-paths` fails while the PR still holds `guardrail-staging/`, so staged copies never reach `main`.
8. **C11's check set becomes these ten required checks** (`cicd-pipeline.md` section 1):

   | Check | Where it runs | Against C11 as written |
   |---|---|---|
   | `pr-evidence` | `guardrail-gate.yml`, `main`'s copy, on `pull_request_target` | Unchanged; moves from `methodology-checks.yml` |
   | `guardrail-paths` | The same | The label counts only when its latest `labeled` event is yours, which answers C11's open question; it also fails while the PR holds `guardrail-staging/` |
   | `settings-wiring` | The same | Also rejects `disableAllHooks` |
   | `read-only-role` | The same, plus a daily schedule and manual runs; OIDC as the role-check identity in `guardrail-checks` | New |
   | `guard-tests` | `methodology-checks.yml`, on the PR's own code | C11 ran it from `main`. Testing a change to the guard needs the PR's code, so it runs unprivileged, and your label protects the tests |
   | `oidc-only` | `methodology-checks.yml`, on the PR's own code | New: fails on any secret cloud credential in a workflow, and on an environment used by the wrong job |
   | `python-quality` | `python-quality.yml`, on the PR's own code | Carries C11's `quality` Python steps (Ruff, mypy, the 80% coverage floor) and its `traceability` (the REQ citations) |
   | `platform-render` | `platform-render.yml`, on the PR's own code | Carries C11's ShellCheck and pinning |
   | `terraform-fmt-validate` | `terraform.yml`, on the PR's own code | Carries C11's Terraform format and validate |
   | `terraform-plan` | `terraform.yml`, on the PR's own code; its plan job waits for your approval and signs in as the plan identity | Not in C11; already required since u1 |

   - Every check runs on every PR, with no path filter, because a check skipped by a path filter stays pending and blocks the PR.
   - C11's rule that no privileged job runs the PR's code (REQ-008) stands. The gate reads the PR through the API as data, and `read-only-role` reads the PR's role file as text.
   - Three jobs run but are not required: `report-drift`, the review action, and `terraform-plan-azure`, whose result `terraform-plan` carries.
   - A gate check becomes required only after it has passed on a real PR. `read-only-role` must also have failed on each of three planted violations: an assignment at the management group, one at a resource group, and a group membership.
   - C2's GitHub App is the runtime SRE agent's identity (u6), not the coding agent's. The two never share a token. The review action's allowed bots list stays empty until u6 creates that App (REQ-073).

## Options considered

- **One GitHub login, with the guard keeping the agent off the label** (Q1, option A). Claude recommended it in the functional design, and you chose a separate identity instead (option B). Rejected: with one login the label's actor proves nothing, and the guard, a check on your Mac, would be all that kept the agent from acting as you on GitHub.
- **A GitHub App for the coding agent** (Q6, option B). Rejected. Its one-hour tokens would be minted from the App's private key by a helper on the same Mac, and that key would have to stay out of the agent's reach. It has more moving parts than a machine user with one narrow token, for no gain in what the agent can do.
- **A fine-grained token, with the repository moved into an organization** (2026-12-14). A fine-grained token can serve a member of the organization that owns the repository, so it could keep the narrow per-repository permissions first chosen. Rejected for its cost: the repository's address changes, so the CI identities' federated credentials, whose subjects name the repository, and the rulesets would all need redoing.
- **A bypass list with you on it** (Q7, option B). Rejected. A bypass actor can merge without the checks or the approval, and the ruleset has kept no bypass list since Phase 0. With every PR authored by the machine user, you never need one. For a lost agent token, you lower the ruleset for one merge from your own terminal and restore it straight after, and GitHub records both changes (W10).
- **Keeping 0 approvals** (Q7, option C). Rejected. Your merge would stay the only gate by convention, and the block on merge commands would be the guard's alone. With a required code-owner approval, GitHub itself refuses a merge you have not approved, whatever token tries it.
- **The agent using your own Azure sign-in,** as it does today. Rejected. Your login can write and can read secrets, REQ-014 rules it out, and the guard would be the only thing between the agent and the subscription. The agent's own user bounds what any gap in the guard can reach.
- **A service principal with a certificate for the agent** (Q8, option B). Rejected. It needs no interactive sign-in, but its certificate, a long-lived credential, would sit in the agent's folder where the agent's shell can reach it. The user's folder holds only the CLI's token cache, which lapses and which you can revoke.
- **The AWS CLI on reads only during Phases 1 to 3** (Q9, option B). Rejected. Until EKS joins in Phase 5, the only AWS resource is the DNS delegation, which you apply with your admin profile. A read identity there would serve nothing and still be reachable from the session.
- **Other ways to tie the identity verdict to a start** (2026-12-27). Rejected:
  - A random marker the launch script sets for each start. Every start through the script would check again, but two starts without it look the same whatever token each exports, so a verdict from one would stand for the other. It would also change the launch script.
  - Checking on every call: a round trip to GitHub or Azure before every `gh` call and every Azure read.
  - Keeping the values themselves: the verdict file would then hold the token, which it must never do. The fingerprint is one-way, and the token's random characters cannot be recovered from it.
- **Wider Graph permissions, with the role reads at the subscription.** The first NFR design draft gave the role-check identity Graph's `Directory.Read.All`, which listing a user's own memberships needs, and its role reads at the subscription only. Rejected at the design review (R-08). `Directory.Read.All` reads the whole directory, the draft departed from REQ-013.3, and a listing at the subscription might not show a role the user holds at a management group above it, which is the very drift the check exists to catch. The design went back to REQ-013.3: the two narrower Graph permissions, with the groups' members listed instead, and the role reads at the management group above, each scope listed on its own.
- **Reviews on every push, or only on the label** (Q10, options B and C). Rejected. Every push would multiply the runs counted against the lab's monthly budget (REQ-130), and the label alone would review only the PRs you remember to label.

## Consequences

- **Your setup work.** From your own terminal, with the u2 runbook's commands, in the order of `cicd-pipeline.md` section 6:
  - create the Entra user, apply its role, create its Azure CLI folder and sign it in, and write the identity file;
  - create the two environments and three labels, then run `bootstrap.sh`;
  - create the machine user, its token and the Keychain entry, and set git's credential helper;
  - remove every sign-in selector from your shell startup files, the AWS profile export included, install the new settings, and start Claude Code only through the launch script;
  - after the machine user's first PR merges, apply the new ruleset and read it back.
- **How you work changes.**
  - Every PR comes from the machine user. You review and approve it, then merge.
  - A PR you open yourself cannot merge, because GitHub does not let you approve your own: ask the agent to open it, or use the runbook's break-glass, step 53.
  - A change to a protected path takes more steps: you land the staged files, push, label and approve.
  - The team practice says the ruleset requires 0 approvals. It changes after rollout step 12, through AI-DLC's learning step, not by editing `team.md`.
- **Lapsed sign-ins.**
  - Azure: you sign the agent's user in again from your own terminal, and the next Azure call checks the identity again, with no restart.
  - GitHub: the token expires within a year. You make a new one, replace it in the Keychain and restart Claude Code (W10).
- **`terraform plan` in the agent's shell cannot read the remote state,** because the role has no storage data access. Plans for PRs come from CI's `terraform-plan`; `terraform fmt` and `validate` still run locally.
- **Running cost.** None of the identities, roles, environments or settings costs money. The review action's model calls are estimated at $20 to $40 a month, and at most about $145 with no cache hits. Each run's job summary shows its real tokens, and two weeks after the first review the measured cost replaces the estimate in the u2 runbook.
- **Rollback.** Each piece has its own undo in `cicd-pipeline.md` section 7. The review workflow can be switched off at once with `gh workflow disable claude-review.yml`, and the ruleset restored from the JSON you save before changing it.
- **Security implications.**
  - **The agent's reach is bounded by its identities, not by the guard alone.** In Azure it can read the subscription's control plane, with no data actions and no secret reads. On GitHub it can push branches, open PRs, add labels and comment. It cannot change workflows, administer the repository, approve in a way that counts, or merge.
  - **No secret is stored for the agent, and none in CI.** The agent's GitHub token and first password sit in your Keychain. Its Azure sign-in is a token cache in its own folder, which the CLI keeps in plain files on macOS, so the folder is a credential store the guard keeps the agent from naming. All three CI identities sign in through OIDC, each bound to one environment, and `oidc-only` fails any workflow that names a secret credential.
  - **Your owner logins stay out of the session.** The launch script carries only the agent's selectors. `~/.azure` is a credential store the agent may not name or select, and the runbook ends your admin work with a sign-out there, so your login is not there to borrow.
  - **The review identity reaches more than the Claude deployments.** Cognitive Services User carries every data action on the Foundry resource. REQ-074.1's "only the Claude deployments" therefore holds only while that resource holds nothing else. The runbook reads back what it holds at rollout step 5, and stops there if it holds anything more, so you decide on a narrower role first. Key authentication is off there, so the role's key listing opens nothing. A narrower custom role remains an open question for both identities on that resource, the hosted agent's and the review's.
  - **The `claude-review` environment has no branch limit,** because PR branches must use it. What keeps other workflows from using its identity is that only you change workflows, since the machine user's token has no `workflow` scope, and that `oidc-only` fails a job whose environment does not match its purpose.
  - **The classic token is not bound to this repository.** `public_repo` lets the machine user write only where it has write access, which is this repository alone, but it also lets it do on other public repositories what any GitHub account can: create public repositories of its own, fork, open issues and pull requests, and comment. A fine-grained token would not have reached them. Whatever the agent could publish that way it can already reach on the network, so the token adds no new channel out of the session; what it adds is a public account that can act in this project's name.
  - **A PR that tries to steer the reviewer** can get only a misleading comment. The run uses `main`'s configuration, reads the PR as data and can only comment, and your approval is still required.
  - **The role-check identity can read every group's members and every directory role assignment in the tenant.** That is narrower than `Directory.Read.All`, and the identity signs in only from `main`. If the management group above the subscription is the tenant's root, assigning its role there needs your elevated access once. You remove that elevation straight after, and a read-back at the root scope confirms it is gone.
  - **The repository is public.** The drift issue and the job logs carry only the check's fixed vocabulary, never an ID, a name or PR text.
- **Residual risks.**
  - **Scripts that choose credentials in their own code** are not visible to the guard, which reads command text. Such a script could point the Azure CLI at `~/.azure` or use another GitHub token. A change it makes to a watched file is caught at the next cloud or GitHub use, but borrowing your owner login is not. This is why you sign your owner login out after admin work.
  - **A replaced CLI.** The guard runs `az`, `gh` and `uv` by absolute path and protects their Homebrew folders, but a `brew` command, or anything outside Claude Code, can replace them without naming a path. The guard would then trust what the replaced tool prints. What the session can reach is still bounded by the credentials it holds: the agent's read-only user and its narrow token.
  - **A script that writes `disableAllHooks` into a settings file** in your home directory switches the guard off without the guard noticing. A managed hook would close that, and it was not chosen (decision Q5). Until then, the same two identities bound what an agent without its guard could do.
- **To watch.**
  - What the Foundry resource holds. Anything added there beyond the Claude deployments is within the review identity's reach.
  - Which answer the lab tenant gives on eligible directory roles, recorded at rollout step 6.
  - GitHub disables a public repository's scheduled workflows after 60 days without activity. The next PR's gate checks then wait, and you run `gh workflow enable guardrail-gate.yml` from your own terminal.
  - The machine user's token expiry date.
  - The repository's visibility. A private repository needs the token's scope changed from `public_repo` to `repo`.
  - Whether the action's pinned version can use Foundry, which Code Generation reads from its `action.yml`. If it cannot, REQ-074.2's fallback applies, with its own ADR first.

## AI involvement

Claude proposed the options for decisions Q1 to Q10 in u2's functional design, with a recommendation for each. You chose the recommended option for Q2 to Q10. For Q1, Claude recommended keeping one GitHub login and having the guard block the agent from the label; you rejected that and chose a separate identity for the agent, which led to Q6 and Q7. Claude's first NFR design draft gave the role-check identity `Directory.Read.All` with role reads at the subscription; the design review rejected that, and the design returned to REQ-013.3. Claude proposed the staging flow in the functional design and the code-owner rule in the infrastructure design, which you approved with those stages. Claude drafted this record from those design records. During PR 9's code generation, Claude found GitHub's documented gap for fine-grained tokens on a collaborator's repository and set out the choices; on 2026-12-14 you chose a classic token with `public_repo` alone and rejected moving the repository into an organization, and Claude amended point 1 and the options to match. Whether it is accepted is your call at review.
