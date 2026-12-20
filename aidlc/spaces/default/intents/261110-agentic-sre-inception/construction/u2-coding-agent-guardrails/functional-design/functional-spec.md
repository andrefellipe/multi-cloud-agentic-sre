# Functional specification: u2-coding-agent-guardrails

This file is the source of truth for the workflows and state machines of the coding-agent guardrails. Data shapes are in `entities.md` and decision logic in `rules.md`; the diagram and the rules summary below are derived from them.

This version reworks the design of 2026-11-20 for the move to Azure (ADR-0013). Decisions Q1 to Q7 stand. Q8 to Q10 were added on 2026-12-10 for what changed: the agent's read-only Azure identity, the AWS CLI until Phase 5, and the CI review action on Foundry.

## Scope

- **Unit**: U2 in `inception/units-generation/unit-of-work.md`. It is a library unit, embedded as repository tooling (Claude Code hooks and CI workflows), and changes to its own files are protected paths.
- **Stories** (from `inception/user-stories/stories.md`): US1.1, US1.2, US1.3, US1.4, US1.5, US4.10, US5.1 and US5.2, built in the order the story map gives (US1.1, US1.2, US1.5, US1.4, US1.3, US5.2, US5.1, US4.10).
- **Components**: CodingAgentGuard, the guard Claude Code runs before each tool call, and GuardrailCiGate, the required CI checks and the review action (`inception/domain-design/components.md`).
- **Contract**: C11, the CI gate, which this unit owns, and the PR description check of C10 (`inception/contract-design/contract-summary.md`).
- **Boundary**:
  - The unit adds these cloud pieces, each declared in code and applied by you:
    - the agent's custom read-only role and its assignment, in Terraform;
    - the review action's Entra identity, with its federated credential and its role on the Foundry project;
    - the role-check identity, with its federated credential and its read access to role assignments, group memberships and directory roles.

    u1's unit note expected the review action's identity and role in u1's Terraform, but they are not there, so this unit adds them.
  - Its only cloud calls are the guard's identity check, CI's read-only-role check and the review action's Claude calls. The first two are reads.
  - No AWS call is made until Phase 5.

## Decisions taken in this stage

From `functional-design-questions.md`:

| Question | Decision | Effect on the design |
|---|---|---|
| Q1. Who may apply the `guardrail-change` label | The coding agent gets its own GitHub identity, and CI requires the label from you | BR6.2 checks the label's actor; BR4.5 and BR4.6 keep the agent on its own identity |
| Q2. The admin sign-in reachable from Claude Code's shell | The guard blocks every way a command can pick other credentials. Answered for AWS; this version applies it to Azure too: another Azure CLI folder, another sign-in, and the AZURE_ and ARM_ credential variables | BR4.4; scripts that choose credentials in their own code are a recorded residual risk |
| Q3. The first MCP allowlist | The project's own read tools only; the claude.ai connectors are denied | BR2.2 |
| Q4. Cloud CLI policy | Allow reads only; block everything else | BR3.8 for `az` and BR3.6 for `aws`, with reads that return secrets, keys or tokens denied as well |
| Q5. Settings files that can switch hooks off | `.claude/settings.local.json` and `~/.claude/settings.json` become protected | BR1.2 |
| Q6. The kind of agent identity | A machine user with a fine-grained token for this repository | BR7.1, BR8.1 |
| Q7. Approvals on `main` | One approval required, stale approvals dismissed, no bypass; every PR comes from the agent's identity | BR7.2, BR7.3; the team practice on approvals changes to match |
| Q8. The read-only Azure identity | A separate Entra user with the custom read-only role, signed in by you into the agent's own Azure CLI folder by device code with MFA; no secret on disk | BR4.2, BR6.8, BR8.1, W9 |
| Q9. The AWS CLI in Phases 1 to 3 | Blocked, with the AWS-calling MCP tools, until Phase 5; the launch command sets no AWS profile; the AWS read model and identity check stay designed and switch on with EKS | BR3.9, BR2.2, BR3.6 |
| Q10. When the review action runs | When a PR opens or is marked ready, and whenever the `claude-review` label is added, with Sonnet 5.5 | BR6.11, BR6.12, W11 |

The decision of 2026-11-20 to block the Azure CLI outright no longer holds: the revised requirements make the Azure CLI the agent's cloud CLI (REQ-011 to REQ-014). BR3.8 now holds the Azure read model.

## Workflows

### W1. Guard one tool call

1. Claude Code hands the guard the call before it runs: the session, the tool's name and input and, for an MCP call, the server's name and source. It does this for calls made by subagents too.
2. The guard loads the policy. If the policy is missing, unreadable or invalid, the call is blocked (BR5.1).
3. The guard sorts the call into shell, file edit or MCP. Shell goes to W2, file edit to W3, MCP to W4. The settings wiring sends it nothing else (BR6.3), and a call it cannot read or classify is blocked (BR5.1).
4. On a block, the guard appends one audit line (BR5.3) and returns the decision with its message (BR5.4). An allow is not logged.
5. Any error, or reaching the guard's own deadline, blocks the call (BR5.1). If the guard cannot start, exits abnormally, times out or prints invalid output, Claude Code blocks the call, because the settings wiring sets that (BR6.3).

### W2. Judge a shell call

1. Split the command into segments, unwrapping nested commands (BR3.1). If that cannot be done with confidence, block (BR5.2).
2. For each segment, in this order:
   1. Does it pick other cloud credentials, another Azure CLI folder or another sign-in, switch GitHub identity or read stored credentials? Block (BR4.4, BR4.6).
   2. Does it name a credential store, even to read it? Block (BR1.5).
   3. Does it name another protected path or a hook-control settings key anywhere, inline code and heredoc bodies included, without being a known read that writes nothing? Block (BR1.3, BR1.2).
   4. Skip the global flags and read the verb. Is it a blocked verb of a family? Block, unless this segment's own dry run exempts it (BR3.2 to BR3.5, BR3.7).
   5. Is it the Azure CLI? Apply the Azure read model (BR3.8), then the Azure identity check (W5).
   6. Is it the AWS CLI? Block while AWS is off (BR3.9). From Phase 5, apply the AWS read model (BR3.6), then the AWS identity check (W5).
   7. Is it `gh`, or a `git` command that talks to the remote? Run the GitHub identity check (W6).
3. The first block decides the call. If no segment is blocked, allow.

### W3. Judge a file-edit call

1. Normalise every target path: make it absolute, resolve `.` and `..`, follow symbolic links, and compare without regard to case (BR1.2).
2. If any target is protected, block (BR1.1); otherwise allow.

### W4. Judge an MCP call

1. Look the server, its source and the tool up on the allowlist (BR2.1). If they are not there, block, logging the server and the tool.
2. If the tool is marked as calling AWS, block while AWS is off (BR3.9).
3. If the tool is marked as calling a cloud, run that cloud's identity check (BR2.3, W5). The first allowlist marks none.
4. Allow.

### W5. Check a cloud identity, once per session

1. Read the session's verdict for that cloud from the guard's state directory (BR4.7). A missing, unreadable or foreign verdict file counts as `unchecked`. So does a settled verdict whose watched files changed after it was taken (BR4.8).
   - For Azure, the watched files are the account profile and configuration in the agent's own Azure CLI folder, and the local identity file.
   - For AWS, from Phase 5, they are `~/.aws/config` and `~/.aws/credentials`.
   - For every cloud, they include the shell startup files.
2. If it is `confirmed`, continue. If it is `other` or `none`, block, and tell the human how to start a session correctly (BR4.3).
3. If it is `unchecked`, read the shell startup files as text. If one sets a sign-in selector, the verdict is `other` (BR8.2).
4. Otherwise run the identity check with the session's own environment, within the guard's deadline:
   - **Azure:** check that `AZURE_CONFIG_DIR` resolves to the agent's own folder named in the local identity file. Read the signed-in account from it: its type, object ID and tenant. Confirm the sign-in still works with one read call.
   - **AWS (from Phase 5):** read the caller identity.
5. Compare the result with the read-only identity (BR4.2), and set the verdict (BR4.1):
   - `confirmed`: it is the read-only identity;
   - `other`: it is another identity, your owner login included, or the CLI would use another folder;
   - `none`: there is no sign-in, or it is expired or rejected.

   The verdict is written once, exclusively; a check that loses a race reads the verdict already written. After a transient failure (no network, a timeout, throttling, a service error), block this call and keep `unchecked`. The guard's check may use a token internally; it never passes one to the agent.
6. Continue according to the verdict.

### W6. Check the GitHub identity, once per session

1. Read the session's GitHub verdict the same way. A missing or untrusted file counts as `unchecked`. So does a settled verdict whose files under `~/.config/gh/`, or whose shell startup files, changed after it was taken.
2. If it is `confirmed`, continue. If it is `other` or `none`, block, and tell the human how to recover (BR4.5, W10).
3. If it is `unchecked`, read the shell startup files as text (BR8.2). Then read the authenticated GitHub login with the session's own environment, within the deadline.
4. Set the verdict:
   - `confirmed`: the login is the agent's machine user;
   - `other`: it is another login, or a startup file sets a GitHub selector;
   - `none`: there is no token, or GitHub rejects it as expired or revoked.

   After a transient failure (no network, a timeout, rate limiting, a service error), block this call and keep `unchecked`.
5. Continue according to the verdict.

### W7. Run the privileged PR checks, from `main`

These run when a PR is opened, reopened, edited, synchronised, labelled, unlabelled or marked ready, from `main`'s copy of the workflow (a `pull_request_target` event). `read-only-role` also runs daily on a schedule, from `main`.

1. Read the PR as data through the event and the GitHub API (BR6.1). That covers:
   - the changed paths, the labels and the label events;
   - the PR's `.claude/settings.json` and its Terraform file for the agent's role, both as text;
   - the body, through an environment variable.
2. Run `guardrail-paths`. Match the changed paths against `main`'s copy of the protected paths. Where any match, require the label, with its latest `labeled` event made by the repository owner (BR6.2).
3. Run `settings-wiring`. Check that the three guard matchers are present and fail closed (BR6.3).
4. Run `pr-evidence`, the PR description check of contract C10, with the body from the environment.
5. Run `read-only-role` (BR6.8). It works in three steps:
   1. Check the role in the PR's Terraform text: reads only, no data actions, and every read on the policy's reviewed list of secret reads excluded.
   2. Sign in through GitHub OIDC in the `guardrail-checks` environment as the role-check identity, and check the live role the same way. That environment accepts runs from `main` only, so it needs no approval, and a PR's own copy of a workflow cannot use it (BR6.9).
   3. Check that the live role is assigned to one user. Check that this user holds no other Azure role, directly or through a group, at any scope from the management groups above the subscription down to its resources. Check that it belongs to no group and holds no Entra directory role.

   It runs on every PR, so it never sits pending, and the daily run catches drift between PRs.
6. Report each as its own required check, with findings that never echo PR text or IDs.

### W8. Run the unprivileged PR checks

1. Run `guard-tests`. These use the PR's own code, with no secrets, no cloud access and a read-only token (BR6.4). A PR that changes the guard or its tests also needs your label (BR6.2). The agent cannot give this job more access, because its token has no workflows permission (BR7.1), and any change to `.github/` needs your label.
2. Run `quality` (BR6.6), `pinning` (BR6.5), `traceability` (BR6.7) and `oidc-only` (BR6.9).

### W9. Set up the agent's identities (you, once, with runbook commands from your own terminal)

GitHub:

1. Create the machine user, and add it to this repository as a collaborator with write access (BR7.1).
2. Create its fine-grained token: this repository only, contents and pull requests read and write, no workflows, no administration. Store the token in the macOS Keychain.

Azure:

3. Create a separate Entra user for the coding agent in your tenant, and register its MFA.
4. Merge and apply the Terraform PR that defines the custom read-only role and assigns it to that user. The user's object ID reaches Terraform through a variable on your machine and is never committed.
5. Create the agent's own Azure CLI folder, readable by you only. Sign the new user in to that folder by device code with MFA.
6. Write the local identity file, readable by you only and outside the repository. It names the folder, and the user's object ID and tenant (BR4.2).

The shell and the session:

7. Remove every cloud and GitHub sign-in selector from your shell startup files, the AWS profile export included (BR8.2).
8. Start Claude Code with one launch command (BR8.1). It sets `AZURE_CONFIG_DIR` to the agent's folder and the agent's token from the Keychain, clears every AWS selector and every other `AZURE_` and `ARM_` credential variable, and starts Claude Code.
9. Make git in this repository use the GitHub CLI's credential helper, so pushes go out as the machine user.
10. Install the settings wiring for the three guard matchers from a terminal outside Claude Code, as ADR-0004 does today.

CI:

11. Create the review identity. It is an Entra application with a federated credential that trusts only the `claude-review` environment, and it holds only the role that calls the Claude deployments on the Foundry project (BR6.12). Create that environment and put its IDs in environment secrets.
12. Create the role-check identity, and the `guardrail-checks` environment limited to runs from `main` (BR6.9). It is an Entra application with a federated credential that trusts only that environment. It holds two kinds of read access and nothing else:
    - reads of role definitions and assignments, from the management group above the subscription down;
    - the Microsoft Graph read permissions for group memberships and directory roles.

    Put its IDs in that environment's secrets.
13. Check that the repository setting that lets GitHub Actions approve pull requests is off.
14. Let the first PR from the machine user merge under today's ruleset. Only then change the `main` ruleset (BR7.2) to:
    - one approval, with stale approvals dismissed;
    - no rule that the last push be approved by someone else;
    - no bypass, and the required checks.

    Change the team practice on approvals to match. In this order, no PR is ever waiting for an approval nobody can give.

### W10. Recover a lost identity (you)

1. **GitHub:** the GitHub check blocks `gh` and remote `git` in the session, and its message names this recovery (BR4.5). Create a new fine-grained token for the machine user with the same permissions, replace the one in the Keychain, and start Claude Code again with the launch command (BR7.3).
2. **Azure:** when the agent's sign-in has lapsed, Azure refuses the calls, or the check sets `none`. Sign the agent's user in again to its folder from your own terminal. That rewrites the folder's account profile, so the next cloud call checks the identity again (BR4.8), with no restart needed.
3. If a merge cannot wait for a new GitHub token, change the ruleset from your own terminal to no required approvals for that merge, and change it back straight after. GitHub records both changes, and no bypass list is ever added.

### W11. Run the review action

1. A PR opens, is marked ready for review, or gets the `claude-review` label (BR6.11). A PR from a fork does not start a review. A newer run for the same PR cancels an older one still going.
2. The job runs in the `claude-review` environment and signs in to Entra through GitHub OIDC as the review identity (BR6.9, BR6.12). No model secret is stored.
3. The action asks Claude Sonnet 5.5 on the Foundry project to review the PR, with tools limited to reading the repository and posting comments, and a cap on its turns.
4. It posts its review as comments. It never approves or requests changes, and it is not a required check.
5. If the action cannot use Foundry, the fallback is a Claude subscription token stored as a GitHub secret. An ADR records why before that change merges (AC4.10.2).

### W12. Land a change to a protected path (the agent, then you)

1. The agent writes the new content of each protected file to a staging folder outside the protected paths. It cannot write the protected paths themselves (BR1.1, BR1.3), and its token cannot push workflow files (BR7.1).
2. The agent opens the PR from the machine user, with the rest of the change and the staged files.
3. You copy the staged files into place on that PR's branch, then commit and push from your own terminal.
4. You apply the `guardrail-change` label (BR6.2), review the whole PR and approve it. The PR's author is still the machine user, so your approval counts, and the agent never supplies one (BR7.2, BR7.4).
5. A push by anyone after your approval dismisses it, so a later change needs your review again.

## State machines

### SessionIdentityVerdict (one per session and provider)

```mermaid
stateDiagram-v2
  [*] --> unchecked
  unchecked --> confirmed: identity matches
  unchecked --> other: another identity, folder or startup-file selector
  unchecked --> none: no usable sign-in
  unchecked --> unchecked: transient failure, call blocked
  confirmed --> unchecked: watched files changed or verdict file untrusted
  other --> unchecked: watched files changed or verdict file untrusted
  none --> unchecked: watched files changed or verdict file untrusted
  confirmed --> [*]: session ends
  other --> [*]: session ends
  none --> [*]: session ends
```

Text fallback:

- A verdict starts `unchecked`. The first use of a cloud's tools, or of GitHub, moves it to `confirmed`, `other` or `none`. The providers are Azure, GitHub, and AWS from Phase 5.
- A transient failure blocks that call and leaves it `unchecked`.
- A settled verdict lasts until the session ends, unless a file it rests on changes, or its file is missing or cannot be trusted. The files are the credential, configuration and startup files. Then it returns to `unchecked`, and the check runs again (BR4.7, BR4.8).
- `other` and `none` block every later use of that provider's tools until then.

### The guardrail-paths check on one PR

```mermaid
stateDiagram-v2
  [*] --> evaluating
  evaluating --> notApplicable: no protected path changed
  evaluating --> awaitingOwnerLabel: protected path changed without the owner's label
  evaluating --> passedByOwnerLabel: protected path changed and the owner's label is the latest
  notApplicable --> evaluating: new commits
  awaitingOwnerLabel --> evaluating: labeled, unlabeled or new commits
  passedByOwnerLabel --> evaluating: labeled, unlabeled or new commits
```

Text fallback: every relevant PR event re-evaluates the check. A PR that touches no protected path passes as not applicable. One that does stays failed until the label is present and its latest `labeled` event is yours, and it is evaluated again on every label change and every push. New commits also dismiss your approval under the ruleset (BR7.2), so a change added after your review needs your review again.

## Derived views

### Entity relationships (derived from `entities.md`)

```mermaid
erDiagram
  GuardPolicy ||--o{ PathPattern : owns
  GuardPolicy ||--o{ McpToolRef : owns
  GuardPolicy ||--o{ VerbFamily : owns
  GuardPolicy ||--o{ CloudCliReadModel : owns
  GuardPolicy ||--o{ CredentialSelector : owns
  GuardPolicy ||--o{ SecretReadRef : owns
  GuardPolicy ||--o{ ReadOnlyIdentityRef : owns
  GuardPolicy ||--|| AgentIdentityRef : owns
  ToolCallRequest ||--o{ CommandSegment : produces
  ToolCallRequest ||--|| GuardDecision : produces
  GuardDecision ||--o| GuardAuditRecord : produces
  SessionIdentityVerdict ||--o{ ToolCallRequest : governs
  PullRequestFacts ||--o{ LabelEvent : owns
  PullRequestFacts ||--o{ CheckOutcome : produces
  CheckOutcome }o--|| GuardPolicy : reads
  CheckOutcome ||--o{ ReadOnlyRoleFacts : reads
  ReadOnlyRoleFacts ||--o{ RoleAssignmentFact : owns
  ReviewActionPolicy }o--|| CiIdentityRef : reads
  ReviewActionPolicy ||--o{ PullRequestFacts : reads
```

Text fallback:

- The guard side:
  - The policy owns the path patterns, MCP tool references, verb families, the `az` and `aws` read models, the credential selectors and the reviewed list of secret reads. It also owns one read-only identity reference per cloud and the agent's GitHub identity reference.
  - A tool call yields its segments and one decision; a block yields one audit record.
  - A session's identity verdicts govern its tool calls.
- The CI side:
  - PR facts own their label events and yield check outcomes, and the checks read `main`'s policy.
  - The read-only-role check reads role facts, which own the role's assignments.
  - The review action's policy reads its CI identity and the PR's facts.

### Rules summary (derived from `rules.md`)

- **Protected paths** (BR1.1 to BR1.5):
  - file edits are blocked on the guardrails, CI, MCP configuration, git configuration and the audit log;
  - the same holds for the agent's role in Terraform, both Azure CLI folders and the other credential files, the shell startup files, the guard's identity file and state, and every settings file that can switch hooks off;
  - a shell command that names one of them is blocked unless it is a known read, and one that names a credential store is blocked even then;
  - the allowlist is itself protected.
- **MCP** (BR2.1 to BR2.3): deny by default; the first allowlist holds only the project's read tools that need no cloud credentials; a tool that calls a cloud needs that cloud's read-only identity.
- **Commands** (BR3.1 to BR3.9):
  - each segment is judged on its own, after its global flags;
  - a dry run covers only its own segment;
  - infrastructure, cluster, merge, remote-delete and force-push commands are blocked;
  - the Azure CLI runs reads only, and never a read on the reviewed list of secret reads, which the role check also uses;
  - the AWS CLI is blocked until Phase 5, then runs reads only.
- **Identities** (BR4.1 to BR4.8, BR8.2):
  - one Azure check and one GitHub check per session, and an AWS check from Phase 5;
  - each is kept where only the guard writes, and repeated when the files it rests on change;
  - picking other credentials, another Azure CLI folder or another sign-in is blocked;
  - so are switching GitHub identity and reading the Keychain;
  - a sign-in selector in a shell startup file fails the check.
- **Failing closed** (BR5.1 to BR5.4): any failure blocks; each block leaves one content-free audit line and a message naming the rule.
- **CI** (BR6.1 to BR6.12):
  - privileged checks run from `main` on PR data only;
  - a protected path needs your label;
  - the settings wiring is checked, and the settings file may not disable hooks;
  - guard tests, pinning, quality and traceability run on every PR;
  - the agent's read-only role, its one assignment and everything else its user holds are checked on every PR and daily;
  - CI reaches Azure only as three environment-bound OIDC identities: the plan identity, the role-check identity (from `main` only) and the review identity;
  - every check runs for every PR author;
  - the review action runs on open, ready and the label, with its own Foundry identity, and can only comment.
- **Identity, ruleset and launch** (BR7.1 to BR7.4, BR8.1):
  - the agent's machine user and its narrow token;
  - your approval on `main`, never the agent's, with no bypass, switched on once the machine user works;
  - a protected-path change is staged by the agent and completed, labelled and approved by you on the machine user's PR;
  - a lost token is replaced rather than worked around;
  - a launch shell that points the Azure CLI at the agent's folder and carries the agent's token, and nothing else that signs in.

## Edge cases

- **The agent's Azure sign-in expires after a confirmed verdict.** Azure refuses the calls; the guard does not. You sign the user in again from your own terminal. That rewrites the folder's account profile, so the next call checks the identity again and confirms it (BR4.8).
- **No Azure sign-in at the first Azure use.** The verdict becomes `none`, and Azure tools are blocked, as AC1.4.2 requires. When you sign the user in, the folder changes and the check runs again. See open question 1. A network failure or throttling at that moment is transient instead: it blocks only that call.
- **Your owner login.** It sits in `~/.azure`, which the agent's commands may not name (BR1.5) or select (BR4.4). If the agent's session uses it all the same, the identity check finds another identity and blocks every Azure command.
- **A watched file changes during a session.** The next cloud or GitHub use checks the identity again before it runs (BR4.8).
- **A sign-in selector in a shell startup file.** Claude Code's shell reads the startup files after the launch command has run. A selector there would replace the launch command's, so the identity check fails until you remove it (BR8.2).
- **`terraform plan` in the agent's shell.** It signs in as the read-only user through the agent's folder. The role has no storage data access (REQ-013), so it cannot read the remote state. Plans for PRs come from CI's `terraform-plan` job, and `terraform fmt` and `validate` still run locally.
- **An Azure CLI extension that is not installed.** The CLI's offer to install it is a configuration change, which the agent may not make. You install it from your own terminal, into the agent's folder.
- **An interpreter or tool that names a protected path.** `python3 -c`, `node -e`, `perl -e`, `dd`, `patch`, `git apply` and the like are blocked when they name one, in any spelling. Only the known reads may name it, and never a credential store (BR1.3, BR1.5).
- **Paths that disguise a protected file.** Other letter case, `..`, symbolic links into a protected directory and absolute paths are all normalised before matching (BR1.2).
- **Text that only mentions a blocked command.** A heredoc written to a file or passed to a non-shell program is data, so a runbook that quotes `terraform apply` can be written. The current guard blocks it.
- **Subagents.** Their calls pass through the same guard.
- **Commands you run yourself in Claude Code with `!`.** These are not tool calls, so the guard does not see them, by design.
- **The audit log cannot be written.** The block still stands (BR5.1). The missing line shows up as a failed audit-content test the next time the tests run.
- **A review run on a PR whose text tries to steer the reviewer.** The review identity can only call Claude, and the run can only comment. The worst outcome is a misleading comment, and your approval is still required (BR6.12, BR7.2).

## Residual risks

- **An unforeseen shell or MCP form** (risk R1 in the requirements). The read-only identity stays the main control, and the guard is the second layer.
- **Scripts that choose credentials in their own code** are not visible to the guard (decisions Q2 and Q6).
  - Such a script can point the Azure CLI at `~/.azure`, choose an AWS profile or use a GitHub token.
  - A change it makes to a watched file is caught at the next cloud or GitHub use (BR4.8). Using your owner login that way is not caught.
  - The runbook therefore asks you to sign your owner login out when you finish admin work, so the login is not there to borrow while the agent works.
- **Scripts that build a protected path at run time** and write it are not visible either: a script file that assembles `~/.claude/settings.json` from pieces, for example.
  - For files in the repository, the CI path check catches the change before it can merge (BR6.2).
  - For the settings files in the home directory, nothing after the fact can help. Once `disableAllHooks` is written, Claude Code stops calling the guard, so the guard cannot notice.
  - The control that closes this is a managed hook, which no project, local or user setting can disable. That was option B of decision Q5, which you did not choose. Until then, the read-only Entra user and the agent's narrow GitHub token bound what an agent without its guard could do.
- **A sign-in selector set by a file the startup files load in turn** is outside what the guard reads (BR8.2).
- **The agent's own token** is in its session by design. It can push branches, open PRs and add labels, and CI and the ruleset judge the result (BR6.2, BR7.2).
- **Hooks switched off by launch flags or managed settings.** Both are outside the agent's reach, since you start Claude Code and own the machine.

## Open questions

1. AC1.4.2 blocks a session's cloud tools when it starts with no sign-in or the wrong identity. In this design, a later sign-in by you lifts the block without a restart, because only you can change the agent's Azure CLI folder and the check runs again when it changes. If AC1.4.2 should be read strictly, `other` and `none` would stay until Claude Code restarts.
2. This design differs from contract C11 in six ways, and C11 (which this unit owns) should be updated to match:
   - **guard-tests:** `guard-tests` runs in the unprivileged job on the PR's own code, because testing a PR's change to the guard needs that code. Your label protects the test files (W8, BR6.2).
   - **Pinning:** `pinning` is a check of its own, not part of `quality`.
   - **Two new checks:** `read-only-role` (privileged, every PR and daily, in its own `guardrail-checks` environment) and `oidc-only`.
   - **Label proof:** C11's open question is answered by decisions Q1 and Q6. The label counts only when its latest `labeled` event is yours, and the coding agent acts as a different user.
   - **Settings check:** the settings check also rejects `disableAllHooks`.
   - **Review action:** the review action (W11) is advisory, not a required check, and runs in its own `claude-review` environment.

   C2's "agent GitHub App" is the runtime SRE agent's identity (u6). The coding agent's machine user is a different identity, and the two never share a token. REQ-073 lists that App in the review action's allowed bots (AC4.4.4); the entry is added when u6 creates the App, and the machine user needs none (BR6.10).

**Left to later stages:**

- NFR Requirements and NFR Design choose the guard's implementation language. The team practice prefers Python 3.12 for tools, while shell scripts must stay macOS bash 3.2 compatible.
- They also settle the guard's start-up time against its 10-second deadline, and the exact interpreter, read-command and Azure read lists.
- Code Generation settles which servers `.mcp.json` keeps when every tool of a server is denied, and the review action's turn cap.
