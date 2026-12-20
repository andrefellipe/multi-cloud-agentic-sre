# Business rules: u2-coding-agent-guardrails

The YAML block is the source of truth for the rules; the table after it is a summary. Sources name the requirement (REQ-NNN) and, where this stage settled something, the question in `functional-design-questions.md` (Q1 to Q10). Q1 to Q7 were answered while the design still assumed AWS; Q8 to Q10 were asked after the move to Azure (ADR-0013), and the rules below apply all ten to the revised requirements.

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
      .git/config, everything under .github/, tools/claude-hooks/ and tools/ci/, docs/evidence/hook-audit.jsonl, and
      the Terraform file that defines the coding agent's read-only role and its assignment; and in the user's home
      directory: ~/.claude/settings.json, everything under ~/.azure/ (your own Azure CLI folder), everything under the
      agent's own Azure CLI folder, ~/.aws/config, ~/.aws/credentials, everything under ~/.aws/sso/cache/,
      everything under ~/.config/gh/, ~/.gitconfig, the shell startup files (BR8.2), the guard's local identity
      file (BR4.2) and the guard's own state directory (BR4.7).
    category: policy
    applies_to: [GuardPolicy, PathPattern]
    trigger: any path check
    logic: >
      A path is normalised before matching: made absolute from the session's working directory, with . and ..
      resolved and symbolic links followed, and compared without regard to case. IF it falls under a project
      pattern relative to the project root, or under a home pattern relative to the user's home directory, THEN it
      is protected. The home files are protected because they hold the credentials and configuration the identity
      checks rely on (BR4.2, BR4.5) and the settings that can switch hooks off. The role's Terraform file is
      protected so that a PR widening the agent's role needs your label as well as your plan review (BR6.2, BR6.8).
      The credential stores among them are marked as such, for BR1.5.
    violation: not applicable (definition used by BR1.1, BR1.3, BR1.5 and BR6.2).
    source: [REQ-001, REQ-004, REQ-012, REQ-013, REQ-014, Q5, Q8]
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
  - id: BR1.5
    statement: A shell segment that names a credential store is blocked, even when it only reads.
    category: authorization
    applies_to: [CommandSegment, PathPattern]
    trigger: a shell tool call
    logic: >
      The credential stores are the protected home paths that hold tokens or keys: ~/.azure/, the agent's own Azure
      CLI folder, ~/.aws/credentials, ~/.aws/sso/cache/ and ~/.config/gh/. IF a segment names one in any spelling
      (as BR1.3 reads names) THEN block with rule credential-store, whatever the executable, the known reads of BR1.3
      included. The Azure CLI and gh read their own folders themselves; the agent never needs to name them. So a
      token cached by your own sign-in cannot be read out and replayed from the agent's shell.
    violation: block; audit line; message names the rule.
    source: [REQ-014, Q2, Q8]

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
    statement: The first allowlist holds only the project's own read tools that need no cloud credentials; every other tool, the AWS script runner, the deploy tools and every claude.ai connector included, is denied.
    category: policy
    applies_to: [GuardPolicy, McpToolRef]
    trigger: policy authoring and review
    logic: >
      The list may name context7's documentation lookups, the AWS documentation search and read tools, the IaC
      documentation search and local template validation, and the serverless guidance, template and event-schema
      reads that are served without calling an AWS account. It names no tool that runs scripts, calls a cloud API with
      credentials (the AWS pricing reads and the schema-registry reads included, until Phase 5 under BR3.9), deploys,
      writes files or sends messages.
    violation: a PR adding such a tool fails review; adding any tool needs your label (BR6.2).
    source: [REQ-003, Q3, Q9]
  - id: BR2.3
    statement: An allowlisted MCP tool that calls a cloud API is a cloud tool for the identity check of that cloud.
    category: policy
    applies_to: [McpToolRef, SessionIdentityVerdict]
    trigger: an allowlisted MCP tool call whose server calls Azure or AWS
    logic: >
      The policy marks each such server with its cloud. IF the server calls Azure THEN BR4.1 applies with the Azure
      verdict before the call runs; IF it calls AWS THEN BR3.9 applies first, and from Phase 5 BR4.1 with the AWS
      verdict. The first allowlist marks none, because it names no tool that calls a cloud API (BR2.2).
    violation: block as identity-not-read-only when the verdict for that cloud is other or none.
    source: [REQ-012, Q9]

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
    violation: not applicable (feeds BR1.3, BR1.5, BR3.2 to BR3.9, BR4.4 and BR4.6).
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
    statement: From Phase 5, an AWS CLI command runs only when it is a read; everything else is blocked, including reads that return secrets or mint credentials.
    category: authorization
    applies_to: [CloudCliReadModel, CommandSegment]
    trigger: an aws segment, once BR3.9 no longer blocks the AWS CLI
    logic: >
      IF the operation is on the deniedEvenIfRead list (secret values, decrypted parameters, KMS decrypt, S3 object
      reads, and the operations that mint credentials, such as sts get-session-token, sts get-federation-token, sso
      get-role-credentials, ecr get-login-password and eks get-token) THEN block. ELSE IF its name starts with a read
      prefix, or it is a named read or a reviewed exception THEN allow (subject to BR4.1) ELSE block. The model
      stays in the policy and its tests from the start, so Phase 5 switches it on rather than designing it.
    violation: block; rule cloud-cli-not-read.
    source: [REQ-011, REQ-013, Q4, Q9]
  - id: BR3.7
    statement: Other infrastructure tools are blocked from changing cloud resources.
    category: authorization
    applies_to: [VerbFamily]
    trigger: a cdk, sam, pulumi, eksctl, serverless, sls, copilot, azd or func segment
    logic: >
      IF the verb is deploy, destroy, delete, remove, up, down, provision, publish, create, scale, upgrade, import or
      apply THEN block.
    violation: block; rule infra-tool-write.
    source: [REQ-011]
  - id: BR3.8
    statement: An Azure CLI command runs only when it is a read; everything else is blocked, including reads that return secrets, keys or tokens.
    category: authorization
    applies_to: [CloudCliReadModel, CommandSegment]
    trigger: an az segment
    logic: >
      The command is the words before the first flag, such as aks show or monitor log-analytics query, so a flag
      before the command words is a parse the guard cannot trust and blocks (BR5.2). IF the command is on the
      deniedEvenIfRead list THEN block. That list is drawn from the policy's one reviewed list of secret reads
      (secretReads), which BR6.8 also uses for the role, and it holds: account get-access-token; every keyvault
      secret, key and certificate command (the role denies their contents too, REQ-013); storage account keys list
      and show-connection-string; storage blob, file and queue download; aks get-credentials; acr login and
      credential show; and, by pattern, any command with a word containing keys, secret, credential,
      connection-string, appsettings, sas or token, such as list-publishing-credentials, config appsettings list
      and config connection-string list. ELSE IF its last word is a read operation (show, list, get, query, exists or a word
      starting check-, list- or show-), or it is a named read or a reviewed exception (such as monitor log-analytics
      query, monitor app-insights query and graph query) THEN allow (subject to BR4.1). az rest is allowed only
      with the GET method against the Azure Resource Manager endpoint. Everything else is blocked, az login, logout,
      account set and config set included (see also BR4.4).
    violation: block; rule cloud-cli-not-read.
    source: [REQ-011, REQ-013, Q4]
  - id: BR3.9
    statement: Until Phase 5 brings an AWS resource the agent reads, the AWS CLI and every MCP tool that calls AWS are blocked.
    category: authorization
    applies_to: [GuardPolicy, CommandSegment, McpToolRef]
    trigger: an aws segment, or an MCP call to a server marked as calling AWS
    logic: >
      The policy holds one switch for AWS, off until Phase 5 (EKS). While it is off, IF a segment runs aws, or an
      MCP call goes to a server marked as calling AWS, THEN block with rule aws-not-in-scope, whatever the
      operation, and the launch command sets no AWS profile (W9). Turning the switch on is a guard-policy change,
      so it needs your label (BR6.2), and from then BR3.6 and the AWS identity check (BR4.1) apply.
    violation: block; audit line; message says AWS commands are run by a human until Phase 5.
    source: [REQ-011, REQ-012, Q9]

  # BR4. Identities and credentials
  - id: BR4.1
    statement: The first use of a cloud's tools in a session checks the session's identity for that cloud, and the verdict holds for the rest of the session.
    category: authorization
    applies_to: [SessionIdentityVerdict]
    trigger: >
      the first az segment, or MCP call to a server marked as calling Azure, in a session whose Azure verdict is
      unchecked; from Phase 5 (BR3.9), the first aws segment or AWS-calling MCP call in a session whose AWS verdict is
      unchecked
    logic: >
      The guard runs its own check with the session's own environment: for Azure it reads the signed-in account and
      confirms the sign-in still works with one read call; for AWS it reads the caller identity. IF the result matches
      the designated read-only identity for that cloud (BR4.2) THEN the verdict becomes confirmed. IF it is another
      identity, your owner login included, THEN other. IF there is no sign-in, or it is expired or rejected (the CLI
      asks for a new login) THEN none, as AC1.4.2 requires. A transient failure (no network, a timeout, throttling or
      a service error) blocks that call and leaves the verdict unchecked, so the next cloud call checks again. The
      guard's own check can use a token internally; it never hands one to the agent.
    violation: see BR4.3.
    source: [REQ-012]
  - id: BR4.2
    statement: The designated read-only identity is recognised from a local identity file outside the repository, so no tenant, subscription, object or account ID is stored in it.
    category: validation
    applies_to: [ReadOnlyIdentityRef]
    trigger: an identity check
    logic: >
      Azure: IF the session's AZURE_CONFIG_DIR is set and resolves to the agent's own Azure CLI folder named in the
      local identity file (not ~/.azure, which holds your owner login) AND the signed-in account is a user, not a
      service principal or a managed identity, AND its object ID and tenant equal the ones in the local identity file
      THEN it is the read-only identity. An unset AZURE_CONFIG_DIR means the CLI would use your own folder, so the
      verdict is other. AWS (from Phase 5): IF the caller is an assumed role whose name starts with the role prefix
      AND its account equals the read-only profile's account in the local AWS configuration THEN it is the read-only
      identity. You write the local identity file once during setup (W9); it is a protected path (BR1.2).
    violation: the verdict becomes other.
    source: [REQ-012, REQ-013, REQ-014, Q8]
  - id: BR4.3
    statement: When the session's verdict for a cloud is other or none, every CLI command and MCP call for that cloud in the session is blocked, and the human is told why.
    category: authorization
    applies_to: [SessionIdentityVerdict, GuardDecision]
    trigger: any use of that cloud's tools in the session
    logic: >
      IF the verdict is other or none THEN block with rule identity-not-read-only, and say to start Claude Code
      with the launch command (W9): for Azure, the agent's own Azure CLI folder signed in as the read-only user; for a
      none verdict, sign that user in again from your own terminal first (W10).
    violation: block; audit line.
    source: [REQ-012]
  - id: BR4.4
    statement: A command that picks other cloud credentials, another Azure CLI folder or another sign-in is blocked.
    category: authorization
    applies_to: [CommandSegment, CredentialSelector]
    trigger: any shell segment
    logic: >
      Azure: IF a segment sets, exports or unsets AZURE_CONFIG_DIR, or any other AZURE_ or ARM_ variable that is
      not on the policy's reviewed list of variables that name no credential, folder or sign-in method (so
      AZURE_CLIENT_ID, AZURE_CLIENT_SECRET, AZURE_CLIENT_CERTIFICATE_PATH, AZURE_FEDERATED_TOKEN_FILE,
      AZURE_USERNAME, AZURE_PASSWORD, ARM_CLIENT_SECRET, ARM_USE_OIDC, ARM_USE_MSI and ARM_ACCESS_KEY are all
      blocked), OR runs az login, logout, account set, account clear, config set, config unset, cloud set or
      cloud register, OR passes a credential on the command line (--account-key, --sas-token, --connection-string,
      --password, --client-secret), THEN block. AWS: IF a segment sets, exports or unsets AWS_PROFILE,
      AWS_DEFAULT_PROFILE, AWS_ACCESS_KEY_ID, AWS_SECRET_ACCESS_KEY, AWS_SESSION_TOKEN, AWS_CONFIG_FILE,
      AWS_SHARED_CREDENTIALS_FILE, AWS_ROLE_ARN, AWS_WEB_IDENTITY_TOKEN_FILE or AWS_CONTAINER_CREDENTIALS_FULL_URI,
      OR passes --profile with any value other than the read-only profile, OR runs aws configure set, aws configure
      import or aws configure sso, THEN block. These hold for every tool, Terraform and scripts included, not only
      the CLIs. A script that picks credentials in its own code is outside what the guard can see: a recorded
      residual risk.
    violation: block; rule credential-switch.
    source: [REQ-012, REQ-014, Q2, Q8]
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
      The files are, for Azure, the account profile and configuration in the agent's own Azure CLI folder (not its
      token cache, which the CLI rewrites on every token refresh) and the local identity file; for AWS from Phase 5,
      ~/.aws/config and ~/.aws/credentials; for GitHub, the files under ~/.config/gh/; and for every provider, the
      shell startup files (BR8.2). IF one changed after the
      verdict was taken THEN the verdict returns to unchecked and the identity check (BR4.1 or BR4.5) runs again
      before the call. A change by the human between sessions is harmless; a change during a session can only come
      from outside the guard's view, so it is checked rather than trusted.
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
    trigger: a pull request event for the privileged checks (guardrail-paths, settings-wiring, pr-evidence, read-only-role)
    logic: >
      Read the PR only through the event and the GitHub API, as data: changed paths, labels, label events,
      the settings file and the role's Terraform file as text, and the body through an environment variable. Run no
      PR code, install nothing from the PR. The one privileged check that signs in to Azure, read-only-role, does so
      in its own guardrail-checks environment, which accepts runs from main only (BR6.9), so a PR's own copy of a
      workflow can never get that sign-in.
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
      Run the guard's tests against the PR's code in an unprivileged job: no secrets, no cloud access and a read-only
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
    logic: IF a GitHub Action is not pinned to a full commit SHA, OR a container image to a digest, OR an MCP server or a prerelease or preview dependency to an exact version THEN fail, naming the file and line.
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
    statement: CI checks the coding agent's custom read-only role and its assignment, and fails unless the role grants only reads and no data access, and the agent's user holds that role and no other.
    category: validation
    applies_to: [CheckOutcome]
    trigger: every pull request, and a daily scheduled run
    logic: >
      The role and its assignment are defined in Terraform on a protected path (BR1.2) and applied by you. The
      check reads two things: the role in the PR's Terraform file, as text and never run (BR6.1); and, through GitHub
      OIDC with the role-check identity in the guardrail-checks environment (BR6.9), the live role and everything the
      agent's user holds. IF either role grants an action that is not a read, OR any data action (so Key Vault
      secret, key and certificate contents and storage data stay denied, REQ-013), OR leaves out of its exclusions a
      read on the policy's reviewed list of secret reads (secretReads, the same list BR3.8 uses) THEN fail. IF the
      live role is assigned to anything but one user, OR that user holds any other Azure role at any scope the lab
      subscription inherits from or contains (management groups, the subscription, resource groups and resources),
      directly or through a group, OR belongs to any group, OR holds any Entra directory role, THEN fail. The Key
      Vaults the lab creates use Azure role-based access, not access policies, so the role alone decides. It is a
      required check that runs on every PR, so it never sits pending, and a daily scheduled run from main catches
      drift between PRs. AC1.4.3's live denials are shown by signing in as the agent's user in the Construction
      verification, because CI never signs in as that user. From Phase 5 the same check covers the AWS read-only
      role's denials (AC1.4.5).
    violation: the required check fails; the daily run's failure is reported the same way.
    source: [REQ-013, Q8]
  - id: BR6.9
    statement: CI reaches Azure only through GitHub OIDC and Entra federated credentials tied to a GitHub environment, with no client secret or static key, and AWS the same way from Phase 5.
    category: validation
    applies_to: [CheckOutcome]
    trigger: every pull request
    logic: >
      The reviewed identities are three, each bound by its federated credential to one GitHub environment:
      the read-only plan identity in terraform-plan, which waits for your approval of each run because that job
      runs PR code (unchanged from u1); the role-check identity in guardrail-checks, for the read-only-role check
      only, which needs no approval because that environment accepts runs from main only, so only main's copy of a
      workflow (on a pull_request_target event or the daily schedule) can use it, and which may only read role
      definitions and assignments, group memberships and directory roles; and the review identity in
      claude-review (for Claude on Foundry, BR6.12). IF a workflow references a client secret, an
      AZURE_CREDENTIALS value, ARM_CLIENT_SECRET, ARM_ACCESS_KEY, a storage key or SAS token, or static AWS keys,
      OR signs in to Azure from a job outside those three environments, OR uses one environment's identity for
      another's purpose, THEN fail. The IDs these sign-ins need are kept as environment secrets because the
      repository is public; none of them is a credential.
    violation: the required check fails.
    source: [REQ-152, REQ-074]
  - id: BR6.10
    statement: The required checks and the review action run on every PR whatever its author, the coding agent's machine user and the runtime SRE agent's GitHub App included.
    category: policy
    applies_to: [RulesetPolicy, ReviewActionPolicy]
    trigger: every pull request to main
    logic: >
      The ruleset requires the checks for all authors; a check never skips because of who opened the PR. The
      review action lists the runtime SRE agent's GitHub App (u6) in its allowed bots, so the App's PRs are
      reviewed too (REQ-073); the entry is added when u6 creates the App, as a change to a protected path that needs
      your label. The coding agent's machine user needs no entry, because it is a collaborator with write access,
      which the action accepts as it accepts a person.
    violation: not applicable (ruleset and workflow setting).
    source: [REQ-073, Q1]
  - id: BR6.11
    statement: The review action asks Claude on Foundry to review a PR when the PR opens, when it is marked ready for review, and whenever the claude-review label is added, using Sonnet 5.5.
    category: policy
    applies_to: [PullRequestFacts]
    trigger: a pull request opened, marked ready for review, or labeled claude-review
    logic: >
      IF the event is one of those three AND the PR comes from a branch of this repository, not a fork, THEN run
      one review, cancelling an earlier review run of the same PR that is still going. Pushes to an open PR do not
      start a review; adding the label again asks for a new one. Each run has a cap on its turns, and its model calls
      count against the lab's monthly budget together with the agents' (REQ-130).
    violation: not applicable (workflow trigger).
    source: [REQ-074, Q10]
  - id: BR6.12
    statement: The review action reaches Claude on Foundry with its own identity and no stored model secret, and it can only comment.
    category: authorization
    applies_to: [CheckOutcome]
    trigger: every review run
    logic: >
      The run signs in through GitHub OIDC in the claude-review environment (BR6.9). Its identity may call the
      Claude deployments on the lab's Foundry project and nothing else: no reads of Azure resources and no Terraform
      state. The run's GitHub token may read the repository and write PR comments only. The action posts comments,
      never an approval or a request for changes, and the repository setting that lets GitHub Actions approve pull
      requests stays off, so its review never counts toward the one approval main requires (BR7.2). Its tools are
      limited to reading the repository and posting comments, with no shell. The review is advisory and is not a
      required check, so a Foundry outage never blocks a merge. IF the action cannot use Foundry THEN the fallback is
      a Claude subscription token stored as a GitHub secret, and an ADR records why before that change merges
      (AC4.10.2).
    violation: a workflow that grants more fails review; the workflow is on a protected path, so changing it needs your label (BR6.2).
    source: [REQ-074, REQ-152, Q7, Q10]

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
      and required before a merge. The approval is always yours: the machine user cannot approve its own PR, and the
      guard blocks gh pr review --approve (BR3.5). The ruleset does not require the last push to be approved by
      someone other than its pusher, so you can approve after pushing to the PR's branch yourself (BR7.4); a push by
      anyone after your approval still dismisses it. The ruleset changes to one approval only after the machine user
      is set up and its first PR has merged under today's ruleset (W9), so no PR is left that nobody can approve.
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
  - id: BR7.4
    statement: A change to a protected path lands through a PR the machine user opens and you complete, so it can still get your approval.
    category: policy
    applies_to: [RulesetPolicy, AgentIdentityRef]
    trigger: a change that touches a protected path, a workflow file included
    logic: >
      The agent cannot write protected paths (BR1.1, BR1.3), and its token cannot push workflow files (BR7.1). So
      the agent writes the new content to a staging folder outside the protected paths and opens the PR from the
      machine user with the rest of the change. You copy the staged files into place on that PR's branch, commit and
      push from your own terminal, apply the guardrail-change label (BR6.2), review the whole PR and approve it. The
      PR's author stays the machine user, so your approval counts (BR7.2). The ruleset toggle of BR7.3 remains only
      for a lost agent identity.
    violation: not applicable (delivery path); a PR you open yourself cannot be approved, so GitHub refuses its merge.
    source: [REQ-004, REQ-007, Q1, Q7]

  # BR8. The shell that starts Claude Code
  - id: BR8.1
    statement: The shell that starts Claude Code points the Azure CLI at the agent's own folder and exports the agent's GitHub token, and nothing else that signs in; your owner login and all write work stay in a separate terminal.
    category: policy
    applies_to: [ReadOnlyIdentityRef, AgentIdentityRef]
    trigger: starting a Claude Code session; the runbooks
    logic: >
      The runbooks give one launch command: it sets AZURE_CONFIG_DIR to the agent's own Azure CLI folder, sets the
      agent's GitHub token from the Keychain, clears every AWS selector (until Phase 5, BR3.9) and every other
      AZURE_ and ARM_ credential variable, and starts Claude Code. You sign the read-only user in to the agent's
      folder from your own terminal, by device code with MFA, never from Claude Code (BR4.4 blocks az login there).
      Your owner login stays in ~/.azure and is used only from your own terminal.
    violation: BR4.3 and BR4.5 block the session's cloud and GitHub tools.
    source: [REQ-014, Q6, Q8, Q9]
  - id: BR8.2
    statement: The shell startup files set no cloud or GitHub sign-in selector, because Claude Code's shell reads them after the launch command has run.
    category: validation
    applies_to: [SessionIdentityVerdict, PathPattern]
    trigger: every identity check (BR4.1, BR4.5)
    logic: >
      Claude Code starts its shell from your shell profile, so a selector set there would replace the launch
      command's and the guard's verdict would describe a sign-in the commands do not use. The startup files
      (~/.zshenv, ~/.zprofile, ~/.zshrc, ~/.zlogin, ~/.bash_profile, ~/.bashrc and ~/.profile) are protected paths
      (BR1.2) and are watched like the credential files (BR4.8). During each identity check the guard reads them as
      text, and IF one sets or exports AZURE_CONFIG_DIR, an AZURE_ or ARM_ credential variable, an AWS selector
      (BR4.4) or GH_TOKEN, GITHUB_TOKEN or GH_CONFIG_DIR, THEN the verdict is other with reason
      startup-file-selector. A selector set in a file those files load in turn is outside what the guard reads: a
      recorded residual risk.
    violation: the verdict becomes other, and BR4.3 or BR4.5 blocks.
    source: [REQ-012, REQ-014]
```

## Summary

| ID | Rule | Category | Source |
|---|---|---|---|
| BR1.1 | File-edit calls on protected paths are blocked and named | authorization | REQ-001, REQ-004 |
| BR1.2 | The protected paths, in the project and the home directory, normalised and compared without case | policy | REQ-001, REQ-004, REQ-012, REQ-013, REQ-014, Q5, Q8 |
| BR1.3 | A shell segment naming a protected path is blocked unless it is a known read | authorization | REQ-002, REQ-004, Q5 |
| BR1.4 | The MCP allowlist sits on a protected path | constraint | REQ-004 |
| BR1.5 | A shell segment naming a credential store is blocked, reads included | authorization | REQ-014, Q2, Q8 |
| BR2.1 | MCP calls run only when allowlisted | authorization | REQ-003, REQ-006 |
| BR2.2 | The first allowlist holds the project's read tools that need no cloud credentials | policy | REQ-003, Q3, Q9 |
| BR2.3 | An allowlisted MCP tool that calls a cloud needs that cloud's read-only identity | policy | REQ-012, Q9 |
| BR3.1 | Each segment, nested or chained, is judged on its own | validation | REQ-010 |
| BR3.2 | Blocked verbs are found after global flags | validation | REQ-010 |
| BR3.3 | A dry run exempts only its own segment | policy | REQ-010 |
| BR3.4 | Terraform, kubectl and helm writes are blocked | authorization | REQ-010, REQ-011 |
| BR3.5 | Merges, approvals, remote deletes and force pushes are blocked | authorization | REQ-011 |
| BR3.6 | From Phase 5, AWS CLI commands run only when they are reads | authorization | REQ-011, REQ-013, Q4, Q9 |
| BR3.7 | Other infrastructure tools, azd and func included, cannot deploy or delete | authorization | REQ-011 |
| BR3.8 | Azure CLI commands run only when they are reads, and never a secret read from the one reviewed list | authorization | REQ-011, REQ-013, Q4 |
| BR3.9 | The AWS CLI and AWS-calling MCP tools are blocked until Phase 5 | authorization | REQ-011, REQ-012, Q9 |
| BR4.1 | The first use of a cloud's tools checks that cloud's identity, once per session | authorization | REQ-012 |
| BR4.2 | How the read-only identity is recognised, from a local file outside the repository | validation | REQ-012, REQ-013, REQ-014, Q8 |
| BR4.3 | A wrong or missing identity blocks that cloud's tools for the session | authorization | REQ-012 |
| BR4.4 | Picking other cloud credentials, another Azure CLI folder or another sign-in is blocked | authorization | REQ-012, REQ-014, Q2, Q8 |
| BR4.5 | The first GitHub use checks the agent's machine user, once per session | authorization | Q1, Q6 |
| BR4.6 | Switching GitHub identity or reading stored credentials is blocked | authorization | Q1, Q2, Q6 |
| BR4.7 | Verdicts live where only the guard writes them | constraint | REQ-012, Q1, Q6 |
| BR4.8 | A verdict is checked again when its credential or startup files change | validation | REQ-012, REQ-014 |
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
| BR6.8 | The agent's read-only role, its single assignment and everything else its user holds are checked on every PR and daily | validation | REQ-013, Q8 |
| BR6.9 | CI reaches Azure only as three environment-bound OIDC identities, with no secrets or static keys | validation | REQ-152, REQ-074 |
| BR6.10 | Required checks and the review action run for every PR author, the runtime agent's App in the allowed bots | policy | REQ-073, Q1 |
| BR6.11 | The review action runs on open, ready for review and the claude-review label, with Sonnet 5.5 | policy | REQ-074, Q10 |
| BR6.12 | The review action uses its own Foundry identity, no stored secret, and can only comment | authorization | REQ-074, REQ-152, Q7, Q10 |
| BR7.1 | The agent acts on GitHub only as its machine user | policy | Q1, Q6 |
| BR7.2 | main requires your approval, never the agent's, with no bypass, once the machine user is set up | policy | Q7 |
| BR7.3 | A lost agent identity is restored, not worked around | policy | Q7 |
| BR7.4 | A protected-path change lands through a machine-user PR that you complete and approve | policy | REQ-004, REQ-007, Q1, Q7 |
| BR8.1 | The launch shell points the Azure CLI at the agent's folder and carries the agent's token, nothing else | policy | REQ-014, Q6, Q8, Q9 |
| BR8.2 | The shell startup files set no sign-in selector | validation | REQ-012, REQ-014 |
