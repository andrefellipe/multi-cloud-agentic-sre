# Security design: u2-coding-agent-guardrails

Sources:
- the security requirements in `construction/u2-coding-agent-guardrails/nfr-requirements/security-requirements.md` (REQ-001.1 to REQ-152.1), reworked for Azure on 2026-12-10 (ADR-0013);
- the stack choices in `construction/u2-coding-agent-guardrails/nfr-requirements/tech-stack-decisions.md` (REQ-150.1, REQ-151.1, REQ-005.3);
- the u2 workflows and rules in `construction/u2-coding-agent-guardrails/functional-design/functional-spec.md` (W1 to W12) and `rules.md` (BR1.1 to BR8.2);
- contract C11 in `inception/contract-design/contract-summary.md`;
- your answer in `nfr-design-questions.md`: Q1, a failing daily role check opens one GitHub issue;
- the repository and this Mac on 2026-12-10:
  - Homebrew installs `uv` and `gh` under `/opt/homebrew/Cellar/`, and the Azure CLI as a cask under `/opt/homebrew/Caskroom/azure-cli/`;
  - `infra/azure/bootstrap.sh` creates the plan identity;
  - `infra/azure/permanent/hosted_agent.tf` gives the hosted agent Cognitive Services User on the Foundry resource to call Claude, and notes that key authentication is off there;
- Microsoft Learn, read on 2026-12-10:
  - for an app, Graph's "List groups" and "List group members" both accept `GroupMember.Read.All`;
  - Graph's "List unifiedRoleAssignments" and "List roleEligibilityScheduleInstances" both accept `RoleManagement.Read.Directory`;
  - Graph's "List a user's direct memberships" would need the broader `Directory.Read.All`, so the design does not use it;
  - the Azure role-assignment listing page says the `assignedTo` filter is transitive for groups, and that `atScope()` leaves out the subscopes. It does not say whether a listing at the subscription shows assignments at the management groups above.

u2 is a library unit, so this file and `logical-components.md` carry the whole NFR design. The time budget is in SD-15.

## SD-1. Layers of defence

1. **Read-only cloud identity.** This is the primary control.
   - The coding agent signs in to Azure as its own Entra user, which holds one custom role: reads only, no data actions, and the secret reads excluded (REQ-013.2).
   - CI checks that role, its single assignment and everything else the user holds, on every PR and daily (REQ-013.1).
   - AWS is out of reach until Phase 5 (REQ-011.3).
2. **The guard.** It runs before every tool call (REQ-005.1). It blocks:
   - writes to protected paths, and any naming of a credential store;
   - unlisted MCP tools and unknown tools;
   - destructive commands and Azure CLI commands that are not reads;
   - credential switching.
3. **The CI gate.** It runs from `main`. It holds protected-path changes for your label (REQ-007.1) and the settings wiring to its shape (REQ-009.1).
4. **Your approval.** No change reaches `main` without your review, because the ruleset requires one approval and has no bypass (REQ-007.3).

Each layer assumes the one before it can fail. The guard reads command text, so a script the agent writes can still choose other credentials in its own code. The functional design records this as a residual risk (decisions Q2 and Q6). The runbook therefore signs your owner login out of `~/.azure` when you finish admin work, so it is not there to borrow.

## SD-2. The guard process

Claude Code starts the guard once per tool call through one catch-all matcher, with `onFailure: block` and a 30-second timeout. The guard does this, in order:

```text
start deadline timer (10 s)              -> on expiry: deny "guard-deadline"
self-check: uv-managed CPython 3.12, -I, -S, stdlib only   -> else deny "guard-runtime"
read stdin (max 1 MiB) and parse JSON    -> else deny "guard-input"
validate fields (session id format, tool name charset)     -> else deny "guard-input"
load and validate policy (TOML)          -> else deny "guard-policy"
dispatch by tool: shell | file edit | MCP | known tool | unknown -> deny
on deny: append audit line, print JSON deny with the rule's fixed reason
on allow: print nothing, exit 0 (Claude Code's own permission rules still apply)
any exception anywhere                   -> deny "guard-failure"
```

The guard never writes an explicit "allow" decision, so it never overrides the permission prompts you have set in Claude Code (REQ-005.1, REQ-005.2).

## SD-3. Path protection

- **Normalisation.**
  - Expand `~`.
  - Join the path to the working directory, as Claude Code gives it in the hook input.
  - Resolve `.` and `..`, and follow symbolic links. For a path that doesn't exist yet, resolve its nearest existing parent.
  - Compare case-folded strings.

  The protected set is built the same way, from the project patterns joined to the project root, the home patterns (BR1.2, REQ-001.1) and the tools the guard runs (below).
- **The agent's Azure CLI folder.** Its path comes from the local identity file (SD-7). If that file is missing or invalid, the default folder `~/.config/sre-lab-agent/` stays protected, and every Azure call is blocked with the verdict `none`.
- **Credential stores.** These are marked as credential stores in the policy:
  - `~/.azure/`;
  - the agent's Azure CLI folder;
  - `~/.aws/credentials` and `~/.aws/sso/cache/`;
  - `~/.config/gh/`.

  A segment that names one of them in any spelling is blocked, even a known read such as `cat` or `ls` (BR1.5, REQ-002.1). The agent's own `az` still reads its folder, because the guard judges the command text and the CLI opens the folder itself.
- **Shell commands.**
  - **Tracking the directory.** The analyser follows `cd`, `pushd` and `popd` across the segments of one command, so a relative path is resolved against the directory that segment will really run in. Once a `cd` target can't be resolved without running the command, any later segment that writes is blocked.
  - **Expanding names.** Names are expanded the way the shell would expand them: `$VAR` from assignments earlier in the same command, then from the guard's environment; globs against the filesystem. A write segment whose target still holds an unresolved expansion is blocked (REQ-002.1).
  - **What counts as naming a path.** A segment names a protected path when any of these contains the path in any spelling (relative, absolute, home-relative, or the file name under its directory):
    - its words;
    - its redirection targets;
    - its interpreter inline-code strings;
    - its heredoc bodies, whatever program reads them.

    A naming segment passes only if its executable is on the read list, it writes nothing, and the path is not a credential store.
- **Settings keys.** The words `disableAllHooks` and `allowManagedHooksOnly` are treated like a protected path in any segment (REQ-002.1).
- **The tools the guard runs.** The policy names `uv`, `az` and `gh` by absolute path: Homebrew's `/opt/homebrew/bin/` on this Mac. Each executable and its Homebrew folder join the protected set: `/opt/homebrew/Cellar/uv/`, `/opt/homebrew/Caskroom/azure-cli/` and `/opt/homebrew/Cellar/gh/`. So does uv's managed Python folder (REQ-005.2). The AWS CLI's path returns with the AWS switch in Phase 5. A `brew` command, or anything outside Claude Code, can still change these tools without naming a path. If an executable is gone, the guard fails closed (SD-2, SD-7). A replaced one is bounded by the read-only identity (SD-1).

## SD-4. Shell analysis

- **Tokenising.** The standard library's `shlex` in POSIX mode, with punctuation characters on, splits each command into words and operators. A small state machine on top handles:
  - `$(...)` and backticks, parsed recursively;
  - `sh -c`, `bash -c`, `zsh -c` and `eval` strings, parsed as commands;
  - heredocs and here-strings, with the body's terminator found exactly;
  - the wrappers `env`, `command`, `nohup`, `time`, `timeout`, `xargs` and `sudo`, unwrapped to the command they run.
- **Limits.** Any of these blocks as `unparsed-command` (REQ-010.1, BR5.2):
  - nesting deeper than 5 levels;
  - a command longer than 64 KiB;
  - a construct the state machine does not model.

  The limits also bound the parse time.
- **Verb families.** After the executable, global flags and their values are skipped from a per-family table, for example `kubectl -n`, `terraform -chdir`, `git -C` and `gh -R`. The rest of the words form the verb path compared against the family's blocked verbs (REQ-010.1, REQ-011.1). The Azure CLI has no such table: its command words come first, and a flag before them blocks (SD-5).
- **Dry runs.** Only a kubectl or helm segment can be exempted, and only that segment. It is exempt when every `--dry-run` among its own flags is bare or has the value `client` or `server`. These exempt nothing:
  - the values `none` and `false`, or any other value;
  - a later `--dry-run` with such a value, as in `--dry-run=server --dry-run=none`, because the last one wins;
  - a `--dry-run` after `--`, inside a longer word, or in another segment.

  The guard tests block each of these (REQ-010.1). Today's `guard-bash.sh` exempts any command whose text contains `--dry-run`; the new guard does not carry that over.

## SD-5. Azure CLI read model, and AWS from Phase 5

- **The command.** The command words are the words after `az` up to the first word that starts with `-`. Anything that would change how those words are read blocks as `unparsed-command`:
  - a flag before the command words;
  - an expansion the analyser cannot resolve;
  - a response file (`@file`) among the command words.

  The global flag `--debug` is blocked as well, because it writes request details to the error output.
- **The checks.** Each command passes three checks, in this order (BR3.8, REQ-011.2):
  1. **Not a secret read.** The command is not on the policy's `secretReads` list (the entries BR3.8 names), and no command word contains `keys`, `secret`, `credential`, `connection-string`, `appsettings`, `sas` or `token`. Matching is case-folded and inside the word, so `list-publishing-credentials` and `get-access-token` are both caught. A harmless word that happens to match is blocked too. It can be added as a reviewed exception, through a policy change that needs your label.
  2. **A read.** The last command word is `show`, `list`, `get`, `query` or `exists`, or starts with `check-`, `list-` or `show-`. Otherwise the command is a named read or a reviewed exception on the policy's list: `monitor log-analytics query`, `monitor app-insights query` and `graph query` to start.
  3. **`az rest`, only as an ARM read.** The method is GET, given or by default. The URL is on `https://management.azure.com/`, or is a path the CLI resolves against it. The command may carry only `--method`, `--url` or `--uri`, `--url-parameters`, `--query` and `--output`. Any other flag blocks, `--resource`, `--headers`, `--body` and `--skip-authorization-header` included.

  Everything else is blocked as `cloud-cli-not-read`, `az login`, `account set`, `config set` and `extension add` included. The identity check (SD-7) then runs before the first Azure read of the session.
- **The role behind the list.** The role grants `*/read` and no data actions.
  - Most Azure operations that return secrets are POST actions, such as listing keys, cluster credentials or publishing credentials, so `*/read` does not grant them.
  - The reads that still return secret material are excluded in the role's `notActions`. These are the Azure operations behind the `secretReads` entries.
  - Data-plane reads, such as Key Vault secret values and blob contents, are data actions, which the role has none of.

  So the CLI list and the role are one list in two places, and the role check (SD-11) fails if an entry's operation is not excluded. Infrastructure Design writes the Azure operation for each entry.
- **AWS CLI.** While the policy's `awsEnabled` switch is off (until Phase 5), every `aws` segment is blocked as `aws-not-in-scope` (BR3.9, REQ-011.3). The AWS read model of 2026-11-21 stays in the policy, dormant, and its tests run against a test policy that switches it on (REQ-015.1). It reads the operation as `aws [global options] <service> <operation>`:
  - `--profile` must name the read-only profile, and `--endpoint-url` is blocked;
  - the service must be on the policy's reviewed list;
  - the operation must not be on that service's deny table;
  - the operation must be a read by name, such as `describe`, `list`, `get` or a named read.

## SD-6. MCP and other tools

- **MCP calls.** An MCP call passes when its server's name, its `source` as the hook input reports it, and the tool are all on the allowlist. Names must match exactly; there are no wildcards (REQ-003.1).
  - The first allowlist holds only tools that need no cloud credential (BR2.2).
  - The policy marks each listed tool that calls a cloud. A tool marked as calling AWS is blocked while AWS is off (BR3.9). A tool marked as calling Azure passes only after the Azure identity check (BR2.3). The first list marks none.
  - The servers in `.mcp.json` today are `aws-iac`, `aws-mcp`, `aws-pricing`, `aws-serverless` and `context7`. `aws-mcp`, `aws-pricing` and `aws-serverless` call AWS, so none of their tools is listed. Code Generation lists the documentation tools, and decides which servers `.mcp.json` keeps when all their tools are denied.
- **Other tools.** Every other tool is either judged by a rule or passes only if the policy file's known-tools list names it (REQ-005.1). Claude Code renames tools between versions, so a renamed tool is denied until the list names it.
  - **Judged like a shell command:** `Bash`, and the `command` of `Monitor`. `Monitor`'s WebSocket form is denied.
  - **Judged like a file edit, by the path written:** `Write`, `Edit`, `MultiEdit` and `NotebookEdit`.
  - **The first known-tools list:**
    - reads and searches: `Read`, `Glob`, `Grep`, `LSP`, `ToolSearch`;
    - web reads: `WebFetch`, `WebSearch`;
    - plans and questions: `EnterPlanMode`, `ExitPlanMode`, `TodoWrite`, `AskUserQuestion`;
    - agents, skills and background tasks: `Agent` and its older name `Task`, `ListAgents`, `TaskStop`, `BashOutput`, `KillShell`, `Skill`.
  - **Remote agents.** Each subagent's own calls pass the guard again. A remote agent's calls never reach this guard, so an `Agent` call that asks to run remotely is denied.
  - **Denied until a reviewed PR adds them: everything else.** That includes:
    - the tools that publish or send content on your behalf: `Artifact` and its companions, `PushNotification`, `SendMessage`, `SendToProject`, `RemoteTrigger`;
    - the tools that schedule work: `CronCreate`, `ScheduleWakeup`, `Workflow`;
    - the tools that change the checkout outside the file-edit tools: `EnterWorktree`, `ExitWorktree`;
    - the MCP resource readers, which would reach servers around the MCP allowlist.
  - **Why the web reads are listed.** A URL or a search query can carry data out of the session. So can `curl` in the shell, which the guard does not block, so the web tools add no path out that the shell lacks.

## SD-7. Credentials and identities

- **Credential selection (REQ-012.2).**
  - **How a variable is set.** These forms are blocked when they set, export or unset a listed variable:
    - an assignment before a command (`VAR=x cmd`);
    - `export`, `declare -x`, `typeset -x` and `unset`;
    - `env VAR=x` and `env -u VAR`.
  - **The listed variables:**
    - `AZURE_CONFIG_DIR`, and every other `AZURE_` and `ARM_` variable that is not on the policy's reviewed `allowedCloudVariables` list;
    - the AWS selectors BR4.4 lists;
    - `GH_TOKEN`, `GITHUB_TOKEN` and `GH_CONFIG_DIR`.
  - **Commands and flags.**
    - Azure: `az login`, `logout`, `account set` and `clear`, `config set` and `unset`, `cloud set` and `register`, and the credential flags `--account-key`, `--sas-token`, `--connection-string`, `--password` and `--client-secret`.
    - AWS: `--profile` with any value other than the read-only profile, and `aws configure set`, `import` and `sso`.
    - GitHub: `gh auth login`, `logout`, `switch`, `refresh`, `token` and `setup-git`, and git's credential settings and helpers.
    - The Keychain read commands.

  These hold for every program, Terraform and scripts included.
- **Which environment is checked.** The guard runs as a hook, so it has the environment Claude Code was started with: the launch command's (SD-8). The agent's shell adds the shell startup files on top of it, so each check reads them too:
  - **Startup files (REQ-012.3).** Each identity check reads `~/.zshenv`, `~/.zprofile`, `~/.zshrc`, `~/.zlogin`, `~/.bash_profile`, `~/.bashrc` and `~/.profile` as text. A line that names a listed variable outside a whole-line comment sets the verdict to `other`, reason `startup-file-selector`. Naming is enough; no assignment needs to be parsed.
  - **The guard's own environment.** It must hold no listed variable other than the two the launch command sets, `AZURE_CONFIG_DIR` and `GH_TOKEN`. Any other one sets the verdict to `other`, reason `env-selector`.
- **The local identity file.** `~/.config/sre-lab-guard/identity.toml` names:
  - the agent's Azure CLI folder;
  - the agent's Entra user's object ID and tenant;
  - the agent's GitHub login.

  It is trusted only if you own it, its mode is 0600, and every value has the expected shape: an absolute path, two GUIDs and a GitHub login. Otherwise every check that needs it gives `none`, reason `identity-file`. It never enters the repository (BR4.2).
- **The Azure identity check (REQ-012.1, BR4.2).**
  1. **The folder.** `AZURE_CONFIG_DIR`, resolved, must equal the identity file's folder, resolved. If it is unset or different, the verdict is `other`: the CLI would use your own folder or another one.
  2. **One token read.** The guard runs `/opt/homebrew/bin/az account get-access-token --output json`. It uses its own environment, plus `AZURE_CORE_COLLECT_TELEMETRY=no` and `AZURE_CORE_ONLY_SHOW_ERRORS=yes`, with a 3-second timeout. The output stays in memory: a pipe into the guard, never a file, a log, a verdict or a message.
  3. **The claims.** The guard decodes the token's payload with the standard library (base64url, then JSON) and reads three things:
     - `oid`, the object ID;
     - `tid`, the tenant;
     - the identity type: a user's token carries delegated scopes (`scp`), an app's does not.

     The signature is not checked: the token came straight from the CLI over a pipe, and only its claims are compared. Code Generation confirms the type claim against a real token without printing it (NFR Requirements open question). The object ID is what binds the check: no service principal or managed identity can carry the agent's user's object ID. So a wrong type rule can only block every Azure call until it is fixed. It can never let another identity through.
  4. **The verdict.**
     - `confirmed`: a user, with `oid` and `tid` equal to the identity file's;
     - `other`: any other identity, a service principal or managed identity included;
     - `none`: the CLI says nobody is signed in, or the sign-in is expired or refused;
     - transient (no verdict is written): a timeout, a network error, throttling or a service error.

     The guard keeps only the exit status and a classification of the error output, never the error text, which can name the user. The token is dropped as soon as the claims are read; it lives only in the guard process, for under 10 seconds.
- **The GitHub identity check.** The guard runs `/opt/homebrew/bin/gh api user --jq .login` with its own environment and a 3-second timeout. The login must equal the identity file's GitHub login. A missing or rejected token gives `none`, another login `other`, and a timeout, network error or rate limit is transient (BR4.5).
- **The AWS identity check, from Phase 5.** `aws sts get-caller-identity`, run by absolute path. The role-name prefix and the read-only profile's account are compared, as the design of 2026-11-21 had it. It stays dormant while `awsEnabled` is off.
- **Watched files (BR4.8).** A newer change time on any of these sends that provider's check round again:
  - for Azure, the agent's folder's `azureProfile.json` and `config`, and the identity file. The token cache is not watched, because it changes on every refresh;
  - for GitHub, the files under `~/.config/gh/` and the identity file;
  - for every provider, the startup files.
- **Verdict store.**
  - **Location and permissions.** `~/Library/Caches/sre-lab-guard/` on macOS, owner-only (0700). It holds one file per session and provider, created with exclusive create, at mode 0600.
  - **File names.** The session ID must match the UUID format before it becomes part of a file name; anything else blocks as `guard-input`.
  - **What a file holds.** The status, the time of the check, the latest change time of the watched files, and a reason code. Never an identity, an ID or a token.
  - **Trust.** A file is trusted only if you own it, its mode is 0600 and its session ID matches.
  - **Rechecks.** A newer change time on a watched file sends the check round again. The new verdict replaces the old one by an atomic rename.
  - **Failures.** If the store cannot be written, the call blocks (REQ-012.1).

## SD-8. The launch script

`tools/claude-hooks/start-claude.sh` (bash 3.2, ShellCheck-clean) is the one way to start Claude Code for this project (REQ-014.1):
1. Clear every `UV_`, AWS, `AZURE_` and `ARM_` variable, and `GH_TOKEN`, `GITHUB_TOKEN` and `GH_CONFIG_DIR`.
2. Read the agent's Azure CLI folder from the local identity file. Stop with a message if the file or the folder is missing, not yours, or readable by others. Export it as `AZURE_CONFIG_DIR`.
3. Read the agent's GitHub token from the macOS Keychain, under a fixed service name, straight into `GH_TOKEN`, never echoing it.
4. Run `claude` in place of the script.

The coding agent cannot run the Keychain read itself (SD-7), and cannot name the folder (SD-3).

## SD-9. The audit log

- **Writing.** Each block appends one JSON line in a single write, small enough that the append stays atomic, with the file opened in append mode. The fields are the time, the tool type, the rule, and the MCP server and tool (REQ-006.1).
- **Failures.** If the log cannot be written, the call is still blocked and a note goes to the hook's error output.
- **In the repository.** The log stays tracked. As a protected path, it changes in a PR only with your label.

## SD-10. Settings wiring

- **The wiring.** `.claude/settings.json` holds one PreToolUse entry for the guard on the catch-all matcher, with `onFailure: block` and `timeout: 30`.
  - Its command starts uv by its absolute path, `/opt/homebrew/bin/uv`.
  - It names CPython 3.12, and turns off the project, uv's configuration and downloads.
  - It then runs the guard from `$CLAUDE_PROJECT_DIR` with `-I -S` (REQ-005.2).
- **No personal value in the public file.** The uv path is Homebrew's standard one, so the committed file and the shape check carry it as it is. If uv moves, the policy and the wiring change together, in one PR that needs your label.
- **Keeping it in shape.** The source copy lives in `tools/claude-hooks/settings.hooks.json`. You install it from a terminal outside Claude Code, as ADR-0004 describes. The CI settings check compares the PR's file against this shape, and rejects `disableAllHooks` (REQ-009.1).

## SD-11. The privileged CI workflow

- **Triggers.** `.github/workflows/guardrail-gate.yml` runs:
  - on `pull_request_target`: opened, reopened, edited, synchronised, labelled, unlabelled and ready for review;
  - on a daily schedule, for `read-only-role` and `report-drift` only.
- **Permissions.** The workflow holds `contents: read` and `pull-requests: read`. Two jobs add one permission each:
  - `read-only-role` adds `id-token: write`;
  - `report-drift` adds `issues: write`, and holds nothing else.

  No job checks out anything but the base branch (REQ-008.1).
- **Data.** It reads the PR through the API with the read-only token:
  - the changed files, the labels, and the timeline's `labeled` events with their actors;
  - the PR's `.claude/settings.json` and the role's Terraform file, fetched at the head commit as text.

  PR text reaches the scripts only through environment variables.
- **Changed files.** The gate pages through the whole list, 100 files per page. It checks both names of every entry: `filename`, and `previous_filename` for a rename, so moving a protected file out of its path still needs your label. The gate fails closed when:
  - a page cannot be read;
  - the list reaches GitHub's limit of 3,000 files;
  - the count it read differs from the PR's `changed_files`.

  Its tests (REQ-007.1) include a rename out of a protected path, a deletion and a list at the limit.
- **Jobs.**
  - `guardrail-paths`: the label's actor must be the repository owner (REQ-007.1). It also fails while the PR still holds the staging folder of SD-13, so staged copies never reach `main`.
  - `settings-wiring` (REQ-009.1).
  - `pr-evidence`: the existing PR description check, moved here.
  - `read-only-role` (REQ-013.1), below.
  - `report-drift`, on the schedule only, below. It is not a required check.
- **`read-only-role`, step 1: the role as text.** The script reads the role's Terraform file: the PR head's on a PR, `main`'s on the schedule. A narrow parser accepts only the file's fixed shape:
  - one `azurerm_role_definition` and one `azurerm_role_assignment`;
  - literal string lists in the `permissions` block, with no variable, local, function, dynamic block or expression there.

  Anything else fails as `role-text-unreadable`. The role then passes when:
  - every action ends in `/read`;
  - there are no data actions;
  - every Azure operation that the `secretReads` list maps to is in `not_actions`;
  - the only assignable scope is the subscription;
  - the assignment's principal type is `User`, and its principal ID comes from a variable, never a literal.
- **`read-only-role`, step 2: sign in.**
  - The job runs in the `guardrail-checks` environment, whose deployment branches are limited to `main`. It signs in with `azure/login`, pinned by SHA, through GitHub OIDC, as the role-check identity (SD-17). The client, tenant and subscription IDs are that environment's secrets.
  - GitHub names a job's environment in its OIDC subject, so the job presents `<repository>:environment:guardrail-checks`. A `pull_request_target` job runs on `main`, which the environment admits. A `pull_request` job runs on the PR's merge ref, which it rejects. Infrastructure Design confirms both on a test PR before the check becomes required.
- **`read-only-role`, step 3: the live role and its user.** These are `az rest` GET calls, with each ID kept in memory. The role-check identity reads from the management group above the subscription down (REQ-013.3).
  - The role definition, found by the name the policy gives, must pass the step 1 checks.
  - All role assignments at the subscription, filtered in memory by that definition, must be exactly one, to a principal of type `User`.
  - That user's other assignments must not exist. The script lists them scope by scope, so it does not rely on a listing showing its parents' assignments:
    - at the subscription and below, with `assignedTo`, which is transitive for groups, and which must return the one assignment alone;
    - at each management group above the subscription, read from the subscription's ancestor chain, with `atScope()`, filtered in memory by the user.
  - With Graph's `GroupMember.Read.All`, the script lists the tenant's groups and their members, and the user must be in none.
  - With Graph's `RoleManagement.Read.Directory`, the user's directory role assignments must be empty. Where the tenant has Privileged Identity Management, its eligible role assignments must be empty too. Infrastructure Design records whether it has.
  - Before the check becomes required, Infrastructure Design plants one temporary violation of each kind: an assignment at the management group, one at a resource group, and a group membership. The check must fail on each.
- **`read-only-role`: what it prints.** Pass, or fail with findings from a fixed vocabulary:
  - `role-grants-write`, `role-has-data-actions`, `secret-read-not-excluded` and `role-text-unreadable`;
  - `assignment-count`, `principal-not-user` and `other-role`;
  - `group-member` and `directory-role`;
  - `sign-in-failed`.

  It never prints an ID, a name or PR text. The findings also go to the job's output for `report-drift`.
- **`report-drift` (Q1).** It runs only on the schedule, after `read-only-role`, whatever that job's result. It needs no checkout and no OIDC token.
  - On a failure, it comments the date and findings on the open issue labelled `guardrail-drift`, or opens one titled "Daily read-only role check failed".
  - On a pass, it closes the open issue with a comment.
  - Its text is built only from the fixed vocabulary. You get GitHub's usual notification for a new issue, as the repository's owner.
  - The repository is public, so anyone can read the issue. They can read the job's log too, which holds the same findings, as on any PR's checks. Neither names an ID or a user.
- **When GitHub switches the schedule off.** GitHub disables a public repository's scheduled workflows after 60 days without activity, and that disables the whole workflow. The schedule sits in the same workflow as the PR checks, so the next PR's required checks wait and never start. That is the signal. The runbook's fix is one command from your own terminal, `gh workflow enable guardrail-gate.yml`, and that PR's own run then checks the live role.
- **When `read-only-role` fails and a PR cannot fix it.** The check judges the live state with `main`'s copy of the script, and the ruleset has no bypass. So two failures cannot be repaired by an ordinary PR:
  - **The live state drifted.** A fixing PR would fail the same check, because the live role stays wrong until you change it. So you repair the live state from your own terminal:
    - `terraform apply` in `infra/azure/permanent` from the merged `main` restores the role and its assignment;
    - you remove an extra assignment, group membership or directory role yourself.

    Then you re-run the failed checks, and the next daily run closes the issue. A PR that changes the role on purpose passes, because the live role still matches `main`'s. You apply it right after it merges, and until then the check fails on other PRs.
  - **`main`'s copy of a privileged check is wrong.** You remove that check from the ruleset's required checks with `gh api` from your own terminal, merge the fix, and add the check back straight after. GitHub records both changes, and no bypass list is ever added, as functional-spec W10 does for a lost token.
- **The plan identity.** It stays as u1 built it, and gains nothing.
- **Lint.** A self-test lints this workflow: no checkout of a PR ref, and no event text placed in a `run` script.

## SD-12. The unprivileged checks

These run on `pull_request`, against the PR's own code, with read-only permissions and no OIDC token:
- `guard-tests` (REQ-015.1), including the meta-test that every policy rule has both kinds of case, and the dormant AWS rules under a test policy with the switch on;
- `quality`: Ruff, mypy in strict mode, the 80% coverage floor and ShellCheck (REQ-150.1);
- `pinning`: `check_pins.sh`, extended to workflows, images, `.mcp.json` and prerelease or preview dependencies, the review action included (REQ-112.1);
- `traceability`: `check_req_citations.py`, with one list per unit (REQ-151.1);
- `oidc-only` (REQ-152.1), a workflow scan. It fails on any of these:
  - a client secret, an `AZURE_CREDENTIALS` value, the `creds` input of `azure/login`, `ARM_CLIENT_SECRET`, `ARM_ACCESS_KEY`, a storage key, a SAS token or a static AWS key;
  - an `azure/login` step in a job without one of the three environments;
  - a job whose environment does not match its purpose: the plan job must use `terraform-plan`, the role check `guardrail-checks` and the review `claude-review`.

Two jobs run PR code with a cloud credential:
- u1's Terraform plan, with the read-only plan identity, after your approval of the `terraform-plan` environment;
- the review action (SD-16), with the review identity, whose one role is on the Foundry resource.

The machine user cannot change either workflow, because its token has no workflows permission.

## SD-13. The agent's identities, the ruleset and protected-path changes

- **The machine user and its token.** The token is fine-grained and covers this repository only: contents and pull requests read and write, metadata read, no workflows, no administration, expiring within one year. You create it and store it in the Keychain from your own terminal, under the launch script's fixed service name (REQ-007.2).
- **The Entra user (design Q8).**
  - You create it in your tenant, register its MFA, and add it to no group and no directory role.
  - You create its Azure CLI folder at 0700, and sign it in there by device code from your own terminal, with `AZURE_CONFIG_DIR` set to that folder for that one command.
  - The CLI keeps its tokens in that folder in plain files on macOS, so the folder is a credential store (SD-3).
  - The runbook ends your admin work with `az logout` in your own folder.
- **The ruleset.** You apply it with `gh api` from your own terminal, after the machine user's first PR has merged (REQ-007.3, REQ-073.1). It:
  - requires the checks of SD-11 and SD-12 for every author, and one approval;
  - dismisses stale approvals, and has no last-push rule;
  - blocks force pushes and deletions, and has no bypass list.

  The repository setting that lets GitHub Actions approve pull requests stays off, so no workflow can supply that approval. A read of the ruleset and of that setting afterwards confirms each one.
- **Environments and labels.** You create these with `gh api`, and the bootstrap script checks them before it trusts them (SD-17):
  - `guardrail-checks`, limited to `main`, with no reviewers;
  - `claude-review`;
  - the labels `guardrail-change`, `claude-review` and `guardrail-drift`.
- **A change to a protected path (REQ-007.4, W12).**
  1. The agent writes each new protected file under `guardrail-staging/`, at the same relative path it will have.
  2. You run `tools/claude-hooks/land-staged.sh` from your own terminal, on the PR's branch. It copies each staged file to its place, removes `guardrail-staging/`, and shows what changed.
  3. You commit, push, label and approve.

  The script lives on a protected path, so only you change it. `guardrail-paths` fails while `guardrail-staging/` is still in the PR (SD-11).

## SD-14. Input validation at the guard's boundary

- **Size and shape.** Hook input above 1 MiB, JSON that does not parse, or missing fields all block.
- **Format checks.**
  - Session IDs must match the UUID format.
  - Tool and MCP names must use letters, digits, `_`, `-` and `.`.
  - File paths are checked as text before they are normalised.
  - The local identity file's values are checked for shape (SD-7).
- **Process.** The guard never runs anything the input names. The only subprocesses it starts are the identity commands, `az` and `gh`, and `aws` from Phase 5. Each runs by absolute path, with a fixed argument list.

## SD-15. Time budget

| Step | Expected |
|---|---|
| Interpreter start through `uv run` | about 20 ms, measured |
| Policy load and validation | a few ms |
| Command analysis | under 5 ms for ordinary commands; bounded by the limits in SD-4 |
| Azure identity check | not measured yet. `az account show`, which only reads local files, took about 0.13 s on 2026-12-10. The token read also reads the token cache, and makes one network round trip when the token needs refreshing. It runs once per session, and again after a watched file changes. Code Generation's benchmark measures it, with the token cached and with a refresh |
| GitHub identity check | about 0.4 s; once per session, and again after a watched file changes |

So an ordinary call stays well under 100 ms at the 95th percentile (REQ-005.3). A benchmark test runs a fixed corpus of commands and fails above that target, or above three times it on CI runners. Each identity command has a 3-second timeout, inside the guard's 10-second deadline.

## SD-16. The review action

These serve REQ-074.1, REQ-074.2 and REQ-130.1, and BR6.11 and BR6.12.
- **Trigger.** `.github/workflows/claude-review.yml` runs on `pull_request`: opened, ready for review, and labelled. The job runs only when the PR comes from a branch of this repository, and, for a label event, only when the label is `claude-review`.
- **Bounds.**
  - A concurrency group per PR, which cancels a run still going when a newer one starts.
  - `timeout-minutes: 10`.
  - The action's `--max-turns 10`.
- **Permissions and identity.**
  - The job holds `contents: read`, `pull-requests: write` and `id-token: write`, in the `claude-review` environment.
  - It signs in with `azure/login`, pinned by SHA, as the review identity.
  - A `pull_request` run from a fork gets no OIDC token or environment secrets, besides being skipped.
- **The action.** `anthropics/claude-code-action`, pinned by SHA, with these settings:
  - `use_foundry` on, the Foundry resource given by an environment variable, and the `claude-sonnet-5-5` deployment;
  - `github_token` set to the job's token, so comments come from GitHub Actions;
  - tools limited to reading the repository and the action's comment tools, so no shell and no file writes;
  - an empty list of allowed bots, until u6 creates the runtime agent's GitHub App and adds it (REQ-073.1, BR6.10).

  Code Generation takes the exact input and tool names from the action's `action.yml` at the pinned commit.
- **Token use.** A last step, run whatever the result, reads the action's execution output and writes to the job summary only the turns and the input, output and cache tokens. It writes no prompt and no PR text.
- **The review identity.** It holds one role: Cognitive Services User on the Foundry resource, the role the hosted agent uses (`hosted_agent.tf`).
  - That role carries every data action on the resource (`Microsoft.CognitiveServices/*`) and reads of it, not model calls alone. REQ-074.1's "only the Claude deployments" therefore holds only while the resource holds nothing else. Infrastructure Design checks that it does not.
  - Key authentication is off there (`foundry.tf`), so the role's key-listing action opens nothing.
  - The narrower custom role with only the data action `Microsoft.CognitiveServices/accounts/MaaS/*` is the same open question for both identities.
- **What protects the environment.** `claude-review` has no branch limit, because PR branches must use it. Any workflow in this repository could therefore name it. Two things keep other workflows out:
  - only you change workflow files, because the machine user's token has no workflows permission (BR7.1);
  - `oidc-only` fails a job whose environment does not match its purpose (SD-12).
- **What it cannot do.**
  - It cannot approve, because the repository setting is off and its token cannot approve.
  - It is not a required check.
  - A PR that tries to steer it can get only a misleading comment.
- **Fallback (REQ-074.2).** If Foundry cannot serve the action, a Claude subscription token becomes a GitHub secret of the `claude-review` environment, and an ADR records why before that change merges.

## SD-17. Setting up the CI identities

`infra/azure/bootstrap.sh` gains the two new identities, in the same way as the plan identity. You run it from your own terminal. For each identity it does this, in order:
1. **Check the environment first.**
   - `guardrail-checks` must exist, with deployment branches limited to `main`.
   - `claude-review` must exist.
   - The script stops with a message when a check fails, as it already does for `terraform-plan`, which needs you as its required reviewer.
2. **Create the Entra app and its service principal**, with no secret and no certificate.
3. **Add one federated credential**, whose subject is the identity's environment.
4. **Grant its access.**
   - **The role-check identity** gets two things, as REQ-013.3 sets them:
     - a custom role with two actions only, `Microsoft.Authorization/roleDefinitions/read` and `Microsoft.Authorization/roleAssignments/read`, assigned at the management group above the subscription;
     - Graph's `GroupMember.Read.All` and `RoleManagement.Read.Directory` application permissions, with your admin consent.

     If that management group is the tenant's root group, assigning there needs your elevated access once. Infrastructure Design writes that step.
   - **The review identity** gets Cognitive Services User on the Foundry resource.
5. **Store the IDs.** It puts the client ID, the tenant and the subscription in that environment's secrets with `gh secret set --env`.
