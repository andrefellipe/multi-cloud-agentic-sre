# Functional specification: u2-coding-agent-guardrails

This file is the source of truth for the workflows and state machines of the coding-agent guardrails. Data shapes are in `entities.md` and decision logic in `rules.md`; the diagram and the rules summary below are derived from them.

## Scope

- **Unit**: U2 in `inception/units-generation/unit-of-work.md`. It is a library unit, embedded as repository tooling (Claude Code hooks and CI workflows), and changes to its own files are protected paths.
- **Stories** (from `inception/user-stories/stories.md`): US1.1, US1.2, US1.3, US1.4, US1.5, US5.1 and US5.2, built in the order the story map gives (US1.1, US1.2, US1.5, US1.4, US1.3, US5.2, US5.1).
- **Components**: CodingAgentGuard, the guard Claude Code runs before each tool call, and GuardrailCiGate, the required CI checks (`inception/domain-design/components.md`).
- **Contract**: C11, the CI gate, which this unit owns, and the PR description check of C10 (`inception/contract-design/contract-summary.md`).
- **Boundary**: no lab resource. The only AWS calls are the guard's identity read and CI's policy simulation, both read-only.

## Decisions taken in this stage

From `functional-design-questions.md`:

| Question | Decision | Effect on the design |
|---|---|---|
| Q1. Who may apply the `guardrail-change` label | The coding agent gets its own GitHub identity, and CI requires the label from you | BR6.2 checks the label's actor; BR4.5 and BR4.6 keep the agent on its own identity |
| Q2. The admin sign-in reachable from Claude Code's shell | The guard blocks every way a command can pick other AWS credentials | BR4.4; scripts that choose a profile in their own code are a recorded residual risk |
| Q3. The first MCP allowlist | The project's own read tools only; the claude.ai connectors are denied | BR2.2 |
| Q4. Cloud CLI policy | Allow reads only; block everything else | BR3.6, with reads that return secrets or mint credentials denied as well |
| Q5. Settings files that can switch hooks off | `.claude/settings.local.json` and `~/.claude/settings.json` become protected | BR1.2 |
| Q6. The kind of agent identity | A machine user with a fine-grained token for this repository | BR7.1, BR8.1 |
| Q7. Approvals on `main` | One approval required, stale approvals dismissed, no bypass; every PR comes from the agent's identity | BR7.2, BR7.3; the team practice on approvals changes to match |
| The Azure CLI (decided 2026-11-20) | Blocked for the coding agent until Azure work is in scope; AKS is out of scope for Phases 1 to 3 | BR3.8; an Azure identity check and read model are designed when Azure work starts |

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
   1. Does it pick other AWS credentials, switch GitHub identity or read stored credentials? Block (BR4.4, BR4.6).
   2. Does it name a protected path or a hook-control settings key anywhere, inline code and heredoc bodies included, without being a known read that writes nothing? Block (BR1.3, BR1.2).
   3. Skip the global flags and read the verb. Is it a blocked verb of a family? Block, unless this segment's own dry run exempts it (BR3.2 to BR3.5, BR3.7).
   4. Is it the AWS CLI? Apply the read model (BR3.6), then the AWS identity check (W5). Is it the Azure CLI? Block (BR3.8).
   5. Is it `gh`, or a `git` command that talks to the remote? Run the GitHub identity check (W6).
3. The first block decides the call. If no segment is blocked, allow.

### W3. Judge a file-edit call

1. Normalise every target path: make it absolute, resolve `.` and `..`, follow symbolic links, and compare without regard to case (BR1.2).
2. If any target is protected, block (BR1.1); otherwise allow.

### W4. Judge an MCP call

1. Look the server, its source and the tool up on the allowlist (BR2.1). If they are not there, block, logging the server and the tool.
2. If the server is an AWS server, run the AWS identity check (BR2.3, W5).
3. Allow.

### W5. Check the AWS identity, once per session

1. Read the session's AWS verdict from the guard's state directory (BR4.7). A missing, unreadable or foreign verdict file counts as `unchecked`. So does a settled verdict whose credential files (`~/.aws/config`, `~/.aws/credentials`) changed after it was taken (BR4.8).
2. If it is `confirmed`, continue. If it is `other` or `none`, block, and tell the human how to start a session correctly (BR4.3).
3. If it is `unchecked`, read the caller identity with the session's own environment, within the guard's deadline.
4. Compare it with the read-only identity (BR4.2), and set the verdict (BR4.1):
   - `confirmed`: it is the read-only identity;
   - `other`: it is another identity;
   - `none`: credentials are missing, or the sign-in is missing, expired or rejected.

   The verdict is written once, exclusively; a check that loses a race reads the verdict already written. After a transient failure (no network, a timeout, throttling, a service error), block this call and keep `unchecked`.
5. Continue according to the verdict.

### W6. Check the GitHub identity, once per session

1. Read the session's GitHub verdict the same way. A missing or untrusted file counts as `unchecked`, and so does a settled verdict whose files under `~/.config/gh/` changed after it was taken.
2. If it is `confirmed`, continue. If it is `other` or `none`, block, and tell the human how to recover (BR4.5, W10).
3. If it is `unchecked`, read the authenticated GitHub login with the session's own environment, within the deadline.
4. Set the verdict:
   - `confirmed`: the login is the agent's machine user;
   - `other`: it is another login;
   - `none`: there is no token, or GitHub rejects it as expired or revoked.

   After a transient failure (no network, a timeout, rate limiting, a service error), block this call and keep `unchecked`.
5. Continue according to the verdict.

### W7. Run the privileged PR checks, from `main`

These run when a PR is opened, reopened, edited, synchronised, labelled, unlabelled or marked ready.

1. Read the PR as data through the event and the GitHub API (BR6.1): changed paths, labels, label events, the PR's `.claude/settings.json` as text, and the body through an environment variable.
2. Run `guardrail-paths`. Match the changed paths against `main`'s copy of the protected paths. Where any match, require the label, with its latest `labeled` event made by the repository owner (BR6.2).
3. Run `settings-wiring`. Check that the three guard matchers are present and fail closed (BR6.3).
4. Run `pr-evidence`, the PR description check of contract C10, with the body from the environment.
5. Run `iam-simulation`. Simulate the live read-only role through GitHub OIDC with the read-only CI role. The role is configured in IAM Identity Center rather than in this repository, so the check needs nothing from the PR (BR6.8). It runs on every PR, so it never sits pending, and a daily run catches drift between PRs.
6. Report each as its own required check, with findings that never echo PR text.

### W8. Run the unprivileged PR checks

1. Run `guard-tests`. These use the PR's own code, with no secrets, no AWS access and a read-only token (BR6.4). A PR that changes the guard or its tests also needs your label (BR6.2). The agent cannot give this job more access, because its token has no workflows permission (BR7.1), and any change to `.github/` needs your label.
2. Run `quality` (BR6.6), `pinning` (BR6.5), `traceability` (BR6.7) and `oidc-only` (BR6.9).

### W9. Set up the agent's identity (you, once, with runbook commands)

1. Create the machine user, and add it to this repository as a collaborator with write access (BR7.1).
2. Create its fine-grained token: this repository only, contents and pull requests read and write, no workflows, no administration. Store the token in the macOS Keychain.
3. Start Claude Code with one launch command. It exports the read-only AWS profile, the agent's token from the Keychain and the agent's login reference, and nothing else (BR8.1).
4. Make git in this repository use the GitHub CLI's credential helper, so pushes go out as the machine user.
5. Install the settings wiring for the three guard matchers from a terminal outside Claude Code, as ADR-0004 does today.
6. Let the first PR from the machine user merge under today's ruleset. Only then change the `main` ruleset to one approval, stale approvals dismissed, no bypass and the required checks (BR7.2), and change the team practice on approvals to match. In this order, no PR is ever waiting for an approval nobody can give.

### W10. Recover a lost agent identity (you)

1. The GitHub check blocks `gh` and remote `git` in the session, and its message names this recovery (BR4.5).
2. Create a new fine-grained token for the machine user with the same permissions, replace the one in the Keychain, and start Claude Code again with the launch command (BR7.3).
3. If a merge cannot wait, change the ruleset from your own terminal to no required approvals for that merge, and change it back straight after. GitHub records both changes, and no bypass list is ever added.

## State machines

### SessionIdentityVerdict (one per session and provider)

```mermaid
stateDiagram-v2
  [*] --> unchecked
  unchecked --> confirmed: identity matches
  unchecked --> other: another identity
  unchecked --> none: no usable credentials
  unchecked --> unchecked: transient failure, call blocked
  confirmed --> unchecked: credential files changed or verdict file untrusted
  other --> unchecked: credential files changed or verdict file untrusted
  none --> unchecked: credential files changed or verdict file untrusted
  confirmed --> [*]: session ends
  other --> [*]: session ends
  none --> [*]: session ends
```

Text fallback: a verdict starts `unchecked`. The first AWS use (AWS) or GitHub use (GitHub) moves it to `confirmed`, `other` or `none`. A transient failure blocks that call and leaves it `unchecked`. A settled verdict lasts until the session ends, unless the credential files it rests on change, or its file is missing or cannot be trusted. Then it returns to `unchecked` and the check runs again (BR4.7, BR4.8). `other` and `none` block every later use of that provider's tools until then.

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
  GuardPolicy ||--|| ReadOnlyIdentityRef : owns
  GuardPolicy ||--|| AgentIdentityRef : owns
  ToolCallRequest ||--o{ CommandSegment : produces
  ToolCallRequest ||--|| GuardDecision : produces
  GuardDecision ||--o| GuardAuditRecord : produces
  SessionIdentityVerdict ||--o{ ToolCallRequest : governs
  PullRequestFacts ||--o{ LabelEvent : owns
  PullRequestFacts ||--o{ CheckOutcome : produces
  CheckOutcome }o--|| GuardPolicy : reads
```

Text fallback: the policy owns the path patterns, MCP tool references, verb families, cloud CLI read models, credential selectors and the two identity references. A tool call yields its segments and one decision; a block yields one audit record. A session's identity verdict governs its tool calls. On the CI side, PR facts own their label events and yield check outcomes, and the checks read `main`'s policy.

### Rules summary (derived from `rules.md`)

- **Protected paths** (BR1.1 to BR1.4):
  - file edits to the guardrails, CI, MCP configuration, git configuration, the audit log, the credential files, the guard's state and every settings file that can switch hooks off are blocked;
  - so is any shell command that names one of them, unless it is a known read;
  - the allowlist is itself protected.
- **MCP** (BR2.1 to BR2.3): deny by default; the first allowlist holds the project's read tools only; the AWS ones still need the read-only identity.
- **Commands** (BR3.1 to BR3.8):
  - each segment is judged on its own, after its global flags;
  - a dry run covers only its own segment;
  - infrastructure, cluster, merge, remote-delete and force-push commands are blocked;
  - the AWS CLI runs reads only, and the Azure CLI does not run at all for now.
- **Identities** (BR4.1 to BR4.8):
  - one AWS check and one GitHub check per session, kept where only the guard writes and repeated when the credential files change;
  - picking other credentials, switching GitHub identity and reading the Keychain are blocked.
- **Failing closed** (BR5.1 to BR5.4): any failure blocks; each block leaves one content-free audit line and a message naming the rule.
- **CI** (BR6.1 to BR6.10):
  - privileged checks run from `main` on PR data only;
  - a protected path needs your label;
  - the settings wiring is checked, and the settings file may not disable hooks;
  - guard tests, pinning, quality, traceability, the live role simulation and OIDC-only access;
  - every check runs for every PR author.
- **Identity and ruleset** (BR7.1 to BR7.3, BR8.1):
  - the agent's machine user and its narrow token;
  - your approval on `main` with no bypass, switched on once the machine user works;
  - a lost token is replaced rather than worked around;
  - a launch shell that carries only the read-only profile and the agent's token.

## Edge cases

- **The sign-in expires after a confirmed AWS verdict.** AWS refuses the calls; the guard does not. Signing in again restores them, and the verdict stays `confirmed`. Signing in writes only the token cache, not the configuration files BR4.8 watches.
- **No AWS credentials, or an expired sign-in, at the first AWS use.** The verdict becomes `none`, and AWS tools stay blocked for the rest of the session, as AC1.4.2 requires. You restart Claude Code after signing in. A network failure or throttling at that moment is transient instead: it blocks only that call. See open question 1.
- **A credential or configuration file changes during a session.** The next AWS or GitHub use checks the identity again before it runs (BR4.8).
- **An interpreter or tool that names a protected path.** `python3 -c`, `node -e`, `perl -e`, `dd`, `patch`, `git apply` and the like are blocked when they name one, in any spelling. Only the known reads may name it (BR1.3).
- **Paths that disguise a protected file.** Other letter case, `..`, symbolic links into a protected directory and absolute paths are all normalised before matching (BR1.2).
- **Text that only mentions a blocked command.** A heredoc written to a file or passed to a non-shell program is data, so a runbook that quotes `terraform apply` can be written. The current guard blocks it.
- **Subagents.** Their calls pass through the same guard.
- **Commands you run yourself in Claude Code with `!`.** These are not tool calls, so the guard does not see them, by design.
- **The audit log cannot be written.** The block still stands (BR5.1). The missing line shows up as a failed audit-content test the next time the tests run.

## Residual risks

- **An unforeseen shell or MCP form** (risk R1 in the requirements). The read-only identity stays the main control, and the guard is the second layer.
- **Scripts that choose credentials in their own code**, an AWS profile or a GitHub token, are not visible to the guard (decisions Q2 and Q6). A change they make to the credential files is caught at the next AWS or GitHub use (BR4.8).
- **Scripts that build a protected path at run time** and write it are not visible either: a script file that assembles `~/.claude/settings.json` from pieces, for example.
  - For files in the repository, the CI path check catches the change before it can merge (BR6.2).
  - For the settings files in the home directory, nothing after the fact can help. Once `disableAllHooks` is written, Claude Code stops calling the guard, so the guard cannot notice.
  - The control that closes this is a managed hook, which no project, local or user setting can disable. That was option B of decision Q5, which you did not choose. Until then, the read-only AWS identity and the agent's narrow GitHub token bound what an agent without its guard could do.
- **The agent's own token** is in its session by design. It can push branches, open PRs and add labels, and CI and the ruleset judge the result (BR6.2, BR7.2).
- **Hooks switched off by launch flags or managed settings.** Both are outside the agent's reach, since you start Claude Code and own the machine.

## Open questions

1. A session that starts without AWS credentials keeps its cloud tools blocked until Claude Code restarts (AC1.4.2). Should a later sign-in lift that block, since a session with no credentials can do no harm? This design follows the criterion as written.
2. This design differs from contract C11 in five ways, and C11 (which this unit owns) should be updated to match:
   - **guard-tests:** `guard-tests` runs in the unprivileged job on the PR's own code, because testing a PR's change to the guard needs that code. Your label protects the test files (W8, BR6.2).
   - **Pinning:** `pinning` is a check of its own, not part of `quality`.
   - **Two new checks:** `iam-simulation` (privileged, every PR and daily) and `oidc-only`.
   - **Label proof:** C11's open question is answered by decisions Q1 and Q6. The label counts only when its latest `labeled` event is yours, and the coding agent acts as a different user.
   - **Settings check:** the settings check also rejects `disableAllHooks`.

   C2's "agent GitHub App" is the runtime SRE agent's identity (u6). The coding agent's machine user is a different identity, and the two never share a token.

**Left to later stages.** The guard's implementation language is left to NFR Requirements and NFR Design. The team practice prefers Python 3.12 for tools, while shell scripts must stay macOS bash 3.2 compatible. So are its start-up time against the 10-second deadline and the exact interpreter and read-command lists.
