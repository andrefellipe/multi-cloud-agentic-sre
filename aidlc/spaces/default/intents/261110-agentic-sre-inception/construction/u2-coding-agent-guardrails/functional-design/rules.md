# Business rules: u2-coding-agent-guardrails

The YAML block is the source of truth for the rules; the table after it is a summary. Sources name the requirement (REQ-NNN) and, where this stage settled something, the question in `functional-design-questions.md` (Q1 to Q7).

```yaml
rules:
  # BR1. Protected paths
  - id: BR1.1
    statement: A file-editing tool call on a protected path is blocked before it runs, and the agent is told which rule blocked it.
    category: authorization
    applies_to: [ToolCallRequest, GuardDecision]
    trigger: a file-edit tool call (Edit, Write, MultiEdit, NotebookEdit or an equivalent)
    logic: IF any target path, normalised (BR1.2), matches a protected path THEN block with rule protected-path ELSE continue.
    violation: block; audit line (BR5.3); message names the rule and the protected pattern, never the content.
    source: [REQ-001, REQ-004]
  - id: BR1.2
    statement: >
      The protected paths are, in the project: .mcp.json, .claude/settings.json, .claude/settings.local.json,
      .git/config, everything under .github/, tools/claude-hooks/ and tools/ci/, and docs/evidence/hook-audit.jsonl;
      and in the user's home directory: ~/.claude/settings.json, ~/.aws/config, ~/.aws/credentials, everything under
      ~/.config/gh/, ~/.gitconfig, and the guard's own state directory (BR4.7).
    category: policy
    applies_to: [GuardPolicy, PathPattern]
    trigger: any path check
    logic: >
      A path is normalised before matching: made absolute from the session's working directory, with . and ..
      resolved and symbolic links followed, and compared without regard to case. IF it falls under a project
      pattern relative to the project root, or under a home pattern relative to the user's home directory, THEN it
      is protected. The home files are protected because they hold the credentials and configuration the identity
      checks rely on (BR4.2, BR4.5) and the settings that can switch hooks off.
    violation: not applicable (definition used by BR1.1, BR1.3 and BR6.2).
    source: [REQ-001, REQ-004, REQ-012, Q5]
  - id: BR1.3
    statement: A shell segment that names a protected path, or a hook-control settings key, is blocked unless it is a known read that writes nothing.
    category: authorization
    applies_to: [CommandSegment, GuardPolicy]
    trigger: a shell tool call
    logic: >
      Deny by default. IF a segment names a protected path anywhere in its text (as an argument, a redirection target,
      inside inline code passed to an interpreter such as python -c, node -e, perl -e, ruby -e or awk, inside a
      heredoc body whatever program reads it, or as a file the segment hands to an interpreter) or names the settings
      keys disableAllHooks or allowManagedHooksOnly, THEN block with rule protected-path-shell, UNLESS the executable is
      on the policy's protected-path read list (such as cat, head, tail, less, grep, rg, wc, ls, stat, file, diff,
      shasum and git diff, log, show, status or blame) AND the segment writes nothing (no redirection, no in-place
      flag). A path is named in any of its spellings: relative, absolute, home-relative or by the file's name under
      its directory. So python3, node, perl, dd, tee, install, patch and git apply cannot touch a protected path
      while naming it.
    violation: block; audit line; message names the rule.
    source: [REQ-002, REQ-004, Q5]
  - id: BR1.4
    statement: The MCP allowlist lives in the guard policy, on a protected path, so an attempt to extend it is blocked like any other protected-path write.
    category: constraint
    applies_to: [GuardPolicy]
    trigger: a file-edit or shell write aimed at the policy file
    logic: IF the target is the policy file THEN BR1.1 or BR1.3 applies.
    violation: block as protected-path or protected-path-shell.
    source: [REQ-004]

  # BR2. MCP tools
  - id: BR2.1
    statement: An MCP tool call runs only when its server, the server's source and the tool are on the read-only allowlist; any other MCP tool call is blocked.
    category: authorization
    applies_to: [ToolCallRequest, McpToolRef]
    trigger: an MCP tool call
    logic: IF (server, source, tool) is on the allowlist THEN allow (subject to BR4.1 for cloud tools) ELSE block with rule mcp-not-allowlisted.
    violation: block; audit line with server and tool name.
    source: [REQ-003, REQ-006]
  - id: BR2.2
    statement: The first allowlist holds only the project's own read tools; every other tool, the AWS script runner, the deploy tools and every claude.ai connector included, is denied.
    category: policy
    applies_to: [GuardPolicy, McpToolRef]
    trigger: policy authoring and review
    logic: >
      The list may name context7's documentation lookups, the AWS documentation search and read tools, the AWS
      pricing reads, the IaC documentation search and template validation, and the serverless guidance and schema
      reads. It names no tool that runs scripts, calls arbitrary cloud APIs, deploys, writes files or sends messages.
    violation: a PR adding such a tool fails review; adding any tool needs your label (BR6.2).
    source: [REQ-003, Q3]
  - id: BR2.3
    statement: The cloud MCP tools on the allowlist are cloud tools for the identity check.
    category: policy
    applies_to: [McpToolRef, SessionIdentityVerdict]
    trigger: an allowlisted MCP tool call to an AWS server
    logic: IF the server is one of the AWS servers THEN BR4.1 applies before the call runs.
    violation: block as identity-not-read-only when the session's AWS verdict is other or none.
    source: [REQ-012]

  # BR3. Destructive, merge and cloud-changing commands
  - id: BR3.1
    statement: Every segment of a shell command is judged on its own, wherever it sits in the command.
    category: validation
    applies_to: [CommandSegment]
    trigger: a shell tool call
    logic: >
      The command is split at ;, &&, ||, |, & and line breaks. Commands inside $(...), backticks, sh -c, bash -c,
      zsh -c and eval strings, and heredocs fed to a shell, are judged as segments too. So are commands run
      through env, command, nohup, time, timeout, xargs and sudo. Heredoc bodies fed to anything else are data for
      the verb rules, so text that only quotes a blocked command can be written; but their text still counts for the
      protected-path rule (BR1.3) and the credential rules (BR4.4, BR4.6).
    violation: not applicable (feeds BR1.3, BR3.2 to BR3.8, BR4.4 and BR4.6).
    source: [REQ-010]
  - id: BR3.2
    statement: A blocked verb is found after any global flags that come before it.
    category: validation
    applies_to: [CommandSegment, VerbFamily]
    trigger: a segment whose executable belongs to a verb family
    logic: >
      Global flags and their values (such as kubectl -n x, terraform -chdir=dir, helm -n x, git -C dir, gh -R repo)
      are skipped before the verb is read. IF the verb path matches a blocked verb THEN block with the family's rule.
    violation: block; audit line; message names the rule.
    source: [REQ-010]
  - id: BR3.3
    statement: A dry-run flag exempts only the segment that carries it, and only in families whose tools support a dry run.
    category: policy
    applies_to: [CommandSegment, VerbFamily]
    trigger: a blocked verb in a segment that has --dry-run
    logic: IF the family is dry-run exempt (kubectl, helm) AND this segment carries the flag THEN allow this segment ELSE the block stands.
    violation: block for every other segment, chained or nested.
    source: [REQ-010]
  - id: BR3.4
    statement: Infrastructure and cluster writes are blocked in every spelling the guard covers.
    category: authorization
    applies_to: [VerbFamily]
    trigger: a segment in one of these families
    logic: >
      terraform and tofu: apply, destroy, import, taint, untaint, force-unlock, and state rm, mv, push and
      replace-provider. kubectl: apply, create, delete, replace, patch, edit, scale, autoscale, set, label, annotate,
      taint, drain, cordon, uncordon, expose, run, exec, cp, and rollout restart, undo, pause and resume.
      helm: install, upgrade, uninstall, delete and rollback.
    violation: block; rule terraform-write, kubectl-write or helm-write.
    source: [REQ-010, REQ-011]
  - id: BR3.5
    statement: Commands that merge or approve a PR, delete a remote branch or repository, or rewrite history on the remote are blocked.
    category: authorization
    applies_to: [VerbFamily]
    trigger: a git or gh segment
    logic: >
      git push with --force, -f, --force-with-lease, --force-if-includes or a refspec starting with +; git push
      --delete or a refspec starting with a colon; git reset --hard. gh pr merge; gh pr review --approve; gh repo
      delete; gh release delete; gh api with a method other than GET, or with fields, except a graphql call
      whose query is not a mutation.
    violation: block; rule git-remote-write or github-write.
    source: [REQ-011]
  - id: BR3.6
    statement: An AWS CLI command runs only when it is a read; everything else is blocked, including reads that return secrets or mint credentials.
    category: authorization
    applies_to: [CloudCliReadModel, CommandSegment]
    trigger: an aws segment
    logic: >
      IF the operation is on the deniedEvenIfRead list (secret values, decrypted parameters, KMS decrypt, S3 object
      reads, and the operations that mint credentials, such as sts get-session-token, sts get-federation-token, sso
      get-role-credentials, ecr get-login-password and eks get-token) THEN block. ELSE IF its name starts with a read
      prefix, or it is a named read or a reviewed exception THEN allow (subject to BR4.1) ELSE block.
    violation: block; rule cloud-cli-not-read.
    source: [REQ-011, REQ-013, Q4]
  - id: BR3.7
    statement: Other infrastructure tools are blocked from changing cloud resources.
    category: authorization
    applies_to: [VerbFamily]
    trigger: a cdk, sam, pulumi, eksctl, serverless, sls or copilot segment
    logic: IF the verb is deploy, destroy, delete, remove, up, create, scale, upgrade, import or apply THEN block.
    violation: block; rule infra-tool-write.
    source: [REQ-011]
  - id: BR3.8
    statement: The coding agent may not use the Azure CLI while Azure work is out of scope.
    category: authorization
    applies_to: [CommandSegment]
    trigger: an az segment
    logic: >
      AKS is out of scope for Phases 1 to 3 (stories.md, Won't have), so the coding agent has no Azure task. IF a
      segment runs az THEN block with rule azure-out-of-scope, whatever the operation. When Azure work enters
      scope, an Azure read model and an Azure identity check are designed with it, before this rule is relaxed.
    violation: block; audit line; message says Azure commands are run by a human.
    source: [REQ-011, REQ-012]

  # BR4. Identities and credentials
  - id: BR4.1
    statement: The first cloud tool use in a session checks the session's AWS identity, and the verdict holds for the rest of the session.
    category: authorization
    applies_to: [SessionIdentityVerdict]
    trigger: the first aws segment or AWS MCP call in a session whose AWS verdict is unchecked
    logic: >
      The guard reads the caller identity with the session's own environment. IF it matches the read-only identity
      (BR4.2) THEN the verdict becomes confirmed. IF it is another identity THEN other. IF no credentials are
      configured, or the sign-in is missing, expired or rejected (the CLI asks for a new login) THEN none, as AC1.4.2
      requires. A transient failure (no network, a timeout, throttling or a service error) blocks that call and
      leaves the verdict unchecked, so the next cloud call checks again.
    violation: see BR4.3.
    source: [REQ-012]
  - id: BR4.2
    statement: The read-only identity is the role the read-only permission set provisions, in the account the read-only profile names, with no account ID stored in the repository.
    category: validation
    applies_to: [ReadOnlyIdentityRef]
    trigger: an identity check
    logic: IF the caller is an assumed role whose name starts with the role prefix AND its account equals the read-only profile's account in the local AWS configuration THEN it is the read-only identity.
    violation: the verdict becomes other.
    source: [REQ-012, REQ-014]
  - id: BR4.3
    statement: When the session's AWS verdict is other or none, every cloud CLI command and cloud MCP call in that session is blocked, and the human is told why.
    category: authorization
    applies_to: [SessionIdentityVerdict, GuardDecision]
    trigger: any cloud tool use in the session
    logic: IF the verdict is other or none THEN block with rule identity-not-read-only, and say to start Claude Code from a shell that exports only the read-only profile, signed in.
    violation: block; audit line.
    source: [REQ-012]
  - id: BR4.4
    statement: A command that picks other AWS credentials is blocked.
    category: authorization
    applies_to: [CommandSegment, CredentialSelector]
    trigger: any shell segment
    logic: >
      IF a segment sets, exports or unsets AWS_PROFILE, AWS_DEFAULT_PROFILE, AWS_ACCESS_KEY_ID,
      AWS_SECRET_ACCESS_KEY, AWS_SESSION_TOKEN, AWS_CONFIG_FILE, AWS_SHARED_CREDENTIALS_FILE, AWS_ROLE_ARN,
      AWS_WEB_IDENTITY_TOKEN_FILE or AWS_CONTAINER_CREDENTIALS_FULL_URI, OR passes --profile with any value other than
      the read-only profile, OR runs aws configure set, aws configure import or aws configure sso, THEN block.
      A script that chooses a profile in its own code is outside what the guard can see: a recorded residual risk.
    violation: block; rule credential-switch.
    source: [REQ-012, REQ-014, Q2]
  - id: BR4.5
    statement: The first GitHub use in a session checks that the session acts as the agent's machine user, and the verdict holds for the rest of the session.
    category: authorization
    applies_to: [SessionIdentityVerdict, AgentIdentityRef]
    trigger: the first gh segment, or git segment that talks to the remote, in a session whose GitHub verdict is unchecked
    logic: >
      The guard reads the authenticated login with the session's own environment. IF it is the agent's machine user
      THEN confirmed. IF it is another login THEN other. IF there is no token, or GitHub rejects it as expired or
      revoked, THEN none. A transient failure (no network, a timeout, rate limiting or a service error) blocks that
      call and leaves the verdict unchecked. IF the verdict is other or none THEN block every gh command and remote
      git command in the session with rule github-identity, and tell the human how to recover (W10).
    violation: block; audit line.
    source: [Q1, Q6]
  - id: BR4.6
    statement: A command that switches GitHub identity or reads stored credentials is blocked.
    category: authorization
    applies_to: [CommandSegment, CredentialSelector]
    trigger: any shell segment
    logic: >
      IF a segment runs gh auth login, logout, switch, refresh, token or setup-git; sets, exports or unsets
      GH_TOKEN, GITHUB_TOKEN, GH_ENTERPRISE_TOKEN or GH_CONFIG_DIR; passes -c credential.* to git, changes git's
      credential settings, or runs git credential or a git credential helper; or reads the macOS Keychain
      (security find-generic-password, find-internet-password, dump-keychain) THEN block.
    violation: block; rule credential-switch.
    source: [Q1, Q2, Q6]
  - id: BR4.7
    statement: The guard keeps the identity verdicts where only it writes them.
    category: constraint
    applies_to: [SessionIdentityVerdict, GuardPolicy]
    trigger: recording or reading a verdict
    logic: >
      Each verdict is one file per session and provider in the guard's state directory, under the user's cache
      directory and outside the repository. The directory is owner-only and is a protected path (BR1.2), so neither
      a file-edit call nor a shell command of the agent can write it. Only the guard process writes it, by creating the
      file exclusively: when two first checks race, the first written verdict stands and the other check reads it. A
      verdict file that is missing, unreadable or for another session counts as unchecked, which triggers a new check.
    violation: a forged or damaged verdict is never trusted; the check runs again.
    source: [REQ-012, Q1, Q6]
  - id: BR4.8
    statement: A verdict is checked again when the credential or configuration files it rests on have changed since it was taken.
    category: validation
    applies_to: [SessionIdentityVerdict]
    trigger: any cloud or GitHub use in a session with a settled verdict
    logic: >
      IF ~/.aws/config, ~/.aws/credentials or the files under ~/.config/gh/ changed after the verdict was taken THEN
      the verdict returns to unchecked and the identity check (BR4.1 or BR4.5) runs again before the call. A change by
      the human between sessions is harmless; a change during a session can only come from outside the guard's view,
      so it is checked rather than trusted.
    violation: the call waits for the new verdict.
    source: [REQ-012, REQ-014]

  # BR5. Failing closed and the audit log
  - id: BR5.1
    statement: Any guard failure blocks the call.
    category: policy
    applies_to: [GuardDecision]
    trigger: an error, a timeout, input the guard cannot parse, or a call it cannot classify as shell, file edit or MCP
    logic: >
      IF the guard cannot reach a confident allow THEN block with rule guard-failure. The guard stops at its own
      deadline (guardDeadlineSeconds) and blocks. The settings wiring makes Claude Code block when the guard
      cannot start, exits with any code other than allow, times out or prints invalid output.
    violation: block; audit line when the log can be written.
    source: [REQ-005]
  - id: BR5.2
    statement: A shell command the guard cannot split with confidence is blocked.
    category: validation
    applies_to: [CommandSegment]
    trigger: unbalanced quotes, an unterminated heredoc or substitution, or a construct the parser does not model
    logic: IF the segments cannot be determined THEN block with rule unparsed-command.
    violation: block; audit line.
    source: [REQ-005, REQ-010]
  - id: BR5.3
    statement: Every block appends exactly one audit line holding the time, the tool type, the rule, and the MCP server and tool when there is one, and nothing else.
    category: constraint
    applies_to: [GuardAuditRecord]
    trigger: a block decision
    logic: Append one JSON line; never write command arguments, paths, file content, identities or tokens.
    violation: a test that finds any other field fails the build (BR6.4).
    source: [REQ-006]
  - id: BR5.4
    statement: The message shown to the agent names the rule that blocked the call and how a human can proceed, and never repeats the command's arguments or a secret.
    category: policy
    applies_to: [GuardDecision]
    trigger: a block decision
    logic: The reason is a fixed text per rule, with at most the protected pattern or the tool name.
    violation: not applicable.
    source: [REQ-001]

  # BR6. CI gate
  - id: BR6.1
    statement: The privileged checks run from main's copy of the workflow and scripts, and never check out or run PR code.
    category: policy
    applies_to: [PullRequestFacts, CheckOutcome]
    trigger: a pull request event for the privileged checks (guardrail-paths, settings-wiring, pr-evidence, iam-simulation)
    logic: >
      Read the PR only through the event and the GitHub API, as data: changed paths, labels, label events,
      the settings file as text and the body through an environment variable. Run no PR code, install nothing from the PR.
    violation: a workflow that checks out PR code in a privileged job fails review, and editing it needs your label (BR6.2).
    source: [REQ-008]
  - id: BR6.2
    statement: A PR that changes a protected path fails the required check unless it carries the guardrail-change label applied by the repository owner.
    category: authorization
    applies_to: [PullRequestFacts, LabelEvent, CheckOutcome]
    trigger: a pull request opened, synchronised, labeled or unlabeled
    logic: >
      IF any changed path matches a protected path in main's copy of the policy THEN pass only when the label is
      present AND the most recent labeled event for it was made by the repository owner, not by the agent's machine
      user or anyone else. Otherwise fail, naming the protected paths touched.
    violation: the required check fails.
    source: [REQ-007, Q1]
  - id: BR6.3
    statement: A PR whose .claude/settings.json no longer wires the guard for shell, file-edit and MCP calls, each failing closed, fails the required check.
    category: validation
    applies_to: [PullRequestFacts, CheckOutcome]
    trigger: every pull request
    logic: >
      Read the PR's settings file as data. IF a matcher covering shell calls, one covering the file-edit tools and one
      covering every MCP tool each run the guard with onFailure set to block and a timeout above the guard's
      deadline, AND the file does not set disableAllHooks, THEN pass ELSE fail, naming what is missing or present.
      Other hooks in the file are allowed: a hook that allows a call cannot override the guard's block, because a
      deny always wins over an allow.
    violation: the required check fails.
    source: [REQ-009]
  - id: BR6.4
    statement: Every guard rule has at least one allowed and one blocked test case, all of which run on every PR, and any failing or missing case fails the PR.
    category: validation
    applies_to: [GuardPolicy, CheckOutcome]
    trigger: every pull request
    logic: >
      Run the guard's tests against the PR's code in an unprivileged job: no secrets, no AWS access and a read-only
      token. That holds because no unprivileged job is given cloud access, and the agent's token has no workflows
      permission, so the agent cannot change which jobs get it (BR7.1). IF any case fails, OR a rule named in the
      policy lacks an allowed or a blocked case THEN fail.
    violation: the required check fails.
    source: [REQ-015]
  - id: BR6.5
    statement: Unpinned dependencies in workflows, manifests and MCP configuration fail CI.
    category: validation
    applies_to: [CheckOutcome]
    trigger: every pull request
    logic: IF a GitHub Action is not pinned to a full commit SHA, OR a container image to a digest, OR an MCP server to an exact version THEN fail, naming the file and line.
    violation: the required check fails.
    source: [REQ-112]
  - id: BR6.6
    statement: Python changes fail CI below 80% line coverage or on any Ruff, type-check, ShellCheck or terraform fmt or validate error.
    category: validation
    applies_to: [CheckOutcome]
    trigger: every pull request
    logic: IF coverage is below 80% OR any of those tools reports an error THEN fail. The floor is never lowered to pass.
    violation: the required check fails.
    source: [REQ-150]
  - id: BR6.7
    statement: CI lists each requirement in scope with a test or eval scenario that cites it, and fails when one has none.
    category: validation
    applies_to: [CheckOutcome]
    trigger: every pull request, and at each phase gate
    logic: IF a requirement ID in the scope list of a built unit is not cited by at least one test or scenario THEN fail, listing it.
    violation: the required check fails.
    source: [REQ-151]
  - id: BR6.8
    statement: CI simulates the read-only role's policy, and fails unless list and describe actions are allowed and secret values, decrypted parameters, KMS decrypt and S3 object reads are denied.
    category: validation
    applies_to: [CheckOutcome]
    trigger: every pull request, and a daily scheduled run
    logic: >
      The read-only role is a permission set configured in IAM Identity Center, not in this repository, so a PR cannot
      change it; the check therefore simulates the live role. It is a required check that runs on every PR, so it
      never sits pending, in the privileged job from main (BR6.1), through GitHub OIDC with the read-only CI role. The
      daily run catches drift between PRs. IF any expected allow is denied or any expected deny is allowed THEN fail.
    violation: the required check fails; the daily run's failure is reported the same way.
    source: [REQ-013]
  - id: BR6.9
    statement: CI reaches AWS only through GitHub OIDC, with a read-only role for terraform plan, and no static keys.
    category: validation
    applies_to: [CheckOutcome]
    trigger: every pull request
    logic: IF a workflow references static AWS keys, or assumes a role other than the read-only CI role THEN fail.
    violation: the required check fails.
    source: [REQ-152]
  - id: BR6.10
    statement: The required checks run on every PR whatever its author, the coding agent's machine user included.
    category: policy
    applies_to: [RulesetPolicy]
    trigger: every pull request to main
    logic: The ruleset requires the checks for all authors; a check never skips because of who opened the PR.
    violation: not applicable (ruleset setting).
    source: [REQ-073]

  # BR7. The agent's identity and the main ruleset
  - id: BR7.1
    statement: The coding agent acts on GitHub only as its machine user, a collaborator with write access whose fine-grained token covers this repository only, with contents and pull requests write and no workflows or administration permission.
    category: policy
    applies_to: [AgentIdentityRef]
    trigger: setup and token rotation
    logic: The token is kept in the macOS Keychain and set for the Claude Code session by the launch command; it is rotated at least yearly.
    violation: BR4.5 blocks a session that acts as anyone else.
    source: [Q1, Q6]
  - id: BR7.2
    statement: The main ruleset requires one approving review, dismisses approvals when new commits arrive, keeps its required checks and blocks force pushes and deletions, with no bypass list.
    category: policy
    applies_to: [RulesetPolicy]
    trigger: every pull request to main
    logic: >
      Every PR is authored by the agent's machine user, including the ones you ask for, so your approval is possible
      and required before a merge. The ruleset changes to one approval only after the machine user is set up and its
      first PR has merged under today's ruleset (W9), so no PR is left that nobody can approve.
    violation: GitHub refuses the merge.
    source: [Q7]
  - id: BR7.3
    statement: When the agent's identity is unavailable, the owner restores it rather than working around it.
    category: policy
    applies_to: [AgentIdentityRef, RulesetPolicy]
    trigger: the agent's token expires or is revoked, or the machine user is locked
    logic: >
      The GitHub check blocks gh and remote git for the session (BR4.5). The owner creates a new token, stores it in
      the Keychain and starts Claude Code again (W10). IF a merge cannot wait for that THEN the owner, from their own
      terminal, changes the ruleset to no required approvals for that merge and back again afterwards. GitHub records
      both changes, and the ruleset keeps no bypass list.
    violation: not applicable (recovery path).
    source: [Q7]

  # BR8. The shell that starts Claude Code
  - id: BR8.1
    statement: The shell that starts Claude Code exports only the read-only AWS profile and the agent's GitHub token, and write work is done in a separate human terminal.
    category: policy
    applies_to: [ReadOnlyIdentityRef, AgentIdentityRef]
    trigger: starting a Claude Code session; the runbooks
    logic: The runbooks give one launch command that sets both; they never export the admin profile or your own GitHub token there.
    violation: BR4.3 and BR4.5 block the session's cloud and GitHub tools.
    source: [REQ-014, Q6]
```

## Summary

| ID | Rule | Category | Source |
|---|---|---|---|
| BR1.1 | File-edit calls on protected paths are blocked and named | authorization | REQ-001, REQ-004 |
| BR1.2 | The protected paths, in the project and the home directory, normalised and compared without case | policy | REQ-001, REQ-004, REQ-012, Q5 |
| BR1.3 | A shell segment naming a protected path is blocked unless it is a known read | authorization | REQ-002, REQ-004, Q5 |
| BR1.4 | The MCP allowlist sits on a protected path | constraint | REQ-004 |
| BR2.1 | MCP calls run only when allowlisted | authorization | REQ-003, REQ-006 |
| BR2.2 | The first allowlist holds the project's read tools only | policy | REQ-003, Q3 |
| BR2.3 | Allowlisted AWS MCP tools still need the read-only identity | policy | REQ-012 |
| BR3.1 | Each segment, nested or chained, is judged on its own | validation | REQ-010 |
| BR3.2 | Blocked verbs are found after global flags | validation | REQ-010 |
| BR3.3 | A dry run exempts only its own segment | policy | REQ-010 |
| BR3.4 | Terraform, kubectl and helm writes are blocked | authorization | REQ-010, REQ-011 |
| BR3.5 | Merges, approvals, remote deletes and force pushes are blocked | authorization | REQ-011 |
| BR3.6 | AWS CLI commands run only when they are reads | authorization | REQ-011, REQ-013, Q4 |
| BR3.7 | Other infrastructure tools cannot deploy or delete | authorization | REQ-011 |
| BR3.8 | The Azure CLI is blocked while Azure is out of scope | authorization | REQ-011, REQ-012 |
| BR4.1 | The first AWS use checks the AWS identity, once per session | authorization | REQ-012 |
| BR4.2 | How the read-only identity is recognised without an account ID | validation | REQ-012, REQ-014 |
| BR4.3 | A wrong or missing identity blocks all cloud tools for the session | authorization | REQ-012 |
| BR4.4 | Picking other AWS credentials in a command is blocked | authorization | REQ-012, REQ-014, Q2 |
| BR4.5 | The first GitHub use checks the agent's machine user, once per session | authorization | Q1, Q6 |
| BR4.6 | Switching GitHub identity or reading stored credentials is blocked | authorization | Q1, Q2, Q6 |
| BR4.7 | Verdicts live where only the guard writes them | constraint | REQ-012, Q1, Q6 |
| BR4.8 | A verdict is checked again when its credential files change | validation | REQ-012, REQ-014 |
| BR5.1 | Any guard failure blocks | policy | REQ-005 |
| BR5.2 | A command the guard cannot split is blocked | validation | REQ-005, REQ-010 |
| BR5.3 | One audit line per block, with no arguments or content | constraint | REQ-006 |
| BR5.4 | The block message names the rule and the way forward | policy | REQ-001 |
| BR6.1 | Privileged checks run from main and never run PR code | policy | REQ-008 |
| BR6.2 | Protected-path PRs need your guardrail-change label | authorization | REQ-007, Q1 |
| BR6.3 | The settings must keep the three guard matchers failing closed, and never disable hooks | validation | REQ-009 |
| BR6.4 | Every rule has allowed and blocked tests, run on every PR | validation | REQ-015 |
| BR6.5 | Unpinned actions, images and MCP servers fail CI | validation | REQ-112 |
| BR6.6 | Coverage floor and linters block | validation | REQ-150 |
| BR6.7 | Every requirement in scope is cited by a test | validation | REQ-151 |
| BR6.8 | The live read-only role is simulated on every PR and daily | validation | REQ-013 |
| BR6.9 | CI uses OIDC only, with no static keys | validation | REQ-152 |
| BR6.10 | Required checks run for every PR author | policy | REQ-073 |
| BR7.1 | The agent acts on GitHub only as its machine user | policy | Q1, Q6 |
| BR7.2 | main requires your approval, with no bypass, once the machine user is set up | policy | Q7 |
| BR7.3 | A lost agent identity is restored, not worked around | policy | Q7 |
| BR8.1 | The launch shell carries only the read-only profile and the agent's token | policy | REQ-014, Q6 |
