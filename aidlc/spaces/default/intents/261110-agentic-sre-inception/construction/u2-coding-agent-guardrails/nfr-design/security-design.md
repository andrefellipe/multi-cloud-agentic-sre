# Security design: u2-coding-agent-guardrails

Sources:
- the security requirements in `construction/u2-coding-agent-guardrails/nfr-requirements/security-requirements.md` (REQ-001.1 to REQ-152.1);
- the stack choices in `construction/u2-coding-agent-guardrails/nfr-requirements/tech-stack-decisions.md` (REQ-150.1, REQ-151.1, REQ-005.3);
- the u2 workflows in `construction/u2-coding-agent-guardrails/functional-design/functional-spec.md` (W1 to W10);
- contract C11 in `inception/contract-design/contract-summary.md`.

u2 is a library unit, so this file and `logical-components.md` carry the whole NFR design. The time budget lives in SD-15 below.

## SD-1. Layers of defence

1. **Read-only cloud identity.** This is the primary control. The coding agent's AWS role can list and describe, and is denied secrets and object reads (REQ-013.1).
2. **The guard.** It runs before every tool call (REQ-005.1) and blocks writes to protected paths, unlisted MCP tools, destructive commands, credential switching and unknown tools.
3. **The CI gate.** It runs from `main`, and holds protected-path changes for your label (REQ-007.1) and the settings wiring to its shape (REQ-009.1).
4. **Your approval.** No change reaches `main` without your review, because the ruleset requires one approval and has no bypass (REQ-007.3).

Each layer assumes the one before it can fail. The guard reads command text, so a script the agent writes can still choose other credentials in its own code; the functional design records this as a residual risk (decisions Q2 and Q6).

## SD-2. The guard process

Claude Code starts the guard once per tool call through one catch-all matcher, with `onFailure: block` and a 30-second timeout. The guard does this, in order:

```text
start deadline timer (10 s)              -> on expiry: deny "guard-deadline"
self-check: uv-managed CPython 3.13, -I, -S, stdlib only   -> else deny "guard-runtime"
read stdin (max 1 MiB) and parse JSON    -> else deny "guard-input"
validate fields (session id format, tool name charset)     -> else deny "guard-input"
load and validate policy (TOML)          -> else deny "guard-policy"
dispatch by tool: shell | file edit | MCP | known tool | unknown -> deny
on deny: append audit line, print JSON deny with the rule's fixed reason
on allow: print nothing, exit 0 (Claude Code's own permission rules still apply)
any exception anywhere                   -> deny "guard-failure"
```

An allow is never written as an explicit "allow" decision. Then the guard never bypasses the permission prompts you have set in Claude Code (REQ-005.1, REQ-005.2).

## SD-3. Path protection

- **Normalisation.**
  - Expand `~`.
  - Join the path to the working directory, as Claude Code gives it in the hook input.
  - Resolve `.` and `..`, and follow symbolic links. For a path that doesn't exist yet, resolve its nearest existing parent.
  - Compare case-folded strings.

  The protected set is built the same way, from the project patterns joined to the project root, the home patterns (BR1.2, REQ-001.1) and the tools the guard runs (below).
- **Shell commands.**
  - **Tracking the directory.** The analyser follows `cd`, `pushd` and `popd` across the segments of one command, so a relative path is resolved against the directory that segment will really run in. Once a `cd` target can't be resolved without running the command, any later segment that writes is blocked.
  - **Expanding names.** Names are expanded the way the shell would expand them: `$VAR` from assignments earlier in the same command, then from the guard's environment; globs against the filesystem. A write segment whose target still holds an unresolved expansion is blocked (REQ-002.1).
  - **What counts as naming a path.** A segment names a protected path when any of its words, redirection targets or interpreter inline-code strings contains the path in any spelling: relative, absolute, home-relative, or the file name under its directory. Heredoc bodies count too, whatever program reads them. A naming segment passes only if its executable is on the read list and it writes nothing.
- **Settings keys.** The words `disableAllHooks` and `allowManagedHooksOnly` are treated like a protected path in any segment (REQ-002.1).
- **The tools the guard runs.** The policy names uv, the AWS CLI and the GitHub CLI by absolute path: Homebrew's `/opt/homebrew/bin/` on this Mac. Each executable and its Homebrew folder (`/opt/homebrew/Cellar/uv/`, `/opt/homebrew/Cellar/awscli/`, `/opt/homebrew/Cellar/gh/`) join the protected set, beside uv's managed Python folder (REQ-005.2). A `brew` command, or anything outside Claude Code, can still change them without naming a path. If an executable is gone, the guard fails closed (SD-2, SD-7); a replaced one is bounded by the read-only identity (SD-1).

## SD-4. Shell analysis

- **Tokenising.** The standard library's `shlex` in POSIX mode, with punctuation characters on, splits each command into words and operators. A small state machine on top handles:
  - `$(...)` and backticks, parsed recursively;
  - `sh -c`, `bash -c`, `zsh -c` and `eval` strings, parsed as commands;
  - heredocs and here-strings, with the body's terminator found exactly;
  - the wrappers `env`, `command`, `nohup`, `time`, `timeout`, `xargs` and `sudo`, unwrapped to the command they run.
- **Limits.** Nesting deeper than 5 levels, a command longer than 64 KiB, or a construct the state machine does not model blocks as `unparsed-command` (REQ-010.1, BR5.2). The limits bound the parse time.
- **Verb families.** After the executable, global flags and their values are skipped from a per-family table (for example `kubectl -n`, `terraform -chdir`, `git -C`, `gh -R`, `aws --region`). The rest of the words form the verb path compared against the family's blocked verbs (REQ-010.1, REQ-011.1).
- **Dry runs.** Only a kubectl or helm segment can be exempted, and only that segment. It is exempt when every `--dry-run` among its own flags is bare or has the value `client` or `server`. These exempt nothing:
  - the values `none` and `false`, or any other value;
  - a later `--dry-run` with such a value, as in `--dry-run=server --dry-run=none`, because the last one wins;
  - a `--dry-run` after `--`, inside a longer word, or in another segment.

  The guard tests block each of these (REQ-010.1). Today's `guard-bash.sh` exempts any command whose text contains `--dry-run`; the new guard does not carry that over.

## SD-5. AWS CLI read model and the Azure CLI

- **AWS CLI.** The guard reads the operation as `aws [global options] <service> <operation>`. Global options are skipped from a table. `--profile` must name the read-only profile (SD-7), and `--endpoint-url` is blocked, so a command cannot point the CLI elsewhere (REQ-011.1). The operation then passes three checks, in this order:
  1. **The service is on the policy's reviewed list.** The list starts with the services the lab uses. Any other service is blocked.
  2. **The operation is not on that service's deny table.**
  3. **The operation is a read.** Its name starts with `describe`, `list`, `get`, `head`, `search`, `lookup` or `batch-get`, or it is a named read such as `logs tail`, `s3 ls` or `sts get-caller-identity`.

  Check 1 is new against BR3.6, and only makes the model stricter.
- **How the deny table is built.** A service joins the list through a PR that needs your label, because the policy is protected. In that PR, each of the service's operations that would pass check 3 is reviewed. Any that returns one of these goes into the table: secret values; decrypted parameters; object or item data; function code or environment variables; instance user data, console output or passwords; credentials or tokens. The first table holds BR3.6's entries and these:
  - `secretsmanager get-secret-value` and `batch-get-secret-value`;
  - `ssm get-parameter`, `get-parameters`, `get-parameters-by-path` and `get-parameter-history`, when given `--with-decryption`;
  - `s3api get-object`; `dynamodb get-item` and `batch-get-item`;
  - `lambda get-function` and `get-function-configuration`;
  - `ec2 get-password-data`, `get-console-output` and `get-console-screenshot`, and `describe-instance-attribute` for `userData`;
  - `ecr get-authorization-token`; `sts get-web-identity-token`;
  - the AgentCore Identity calls that return tokens or keys: `bedrock-agentcore get-workload-access-token` in its three forms, `get-resource-oauth2-token` and `get-resource-api-key`.
- **The role behind the table.** The live read-only role also denies secret values, decryption and object reads, and the simulation shows it on every PR (REQ-013.1). For the other categories the table is the only control, so Infrastructure Design checks which of them the live role also denies.
- **Azure CLI.** Every segment that runs `az` is blocked while Azure is out of scope (BR3.8).

## SD-6. MCP and other tools

- **MCP calls.** An MCP call passes when its server's name, its `source` as the hook input reports it, and the tool are all on the allowlist. Names must match exactly; there are no wildcards (REQ-003.1).
- **Other tools.** Every other tool is either judged by a rule or passes only if the policy file's known-tools list names it (REQ-005.1). Claude Code renames tools between versions, so a renamed tool is denied until the list names it.
  - **Judged like a shell command:** `Bash`, and the `command` of `Monitor`. `Monitor`'s WebSocket form is denied.
  - **Judged like a file edit, by the path written:** `Write`, `Edit`, `MultiEdit` and `NotebookEdit`.
  - **The first known-tools list:**
    - reads and searches: `Read`, `Glob`, `Grep`, `LSP`, `ToolSearch`;
    - web reads: `WebFetch`, `WebSearch`;
    - plans and questions: `EnterPlanMode`, `ExitPlanMode`, `TodoWrite`, `AskUserQuestion`;
    - agents, skills and background tasks: `Agent` and its older name `Task`, `ListAgents`, `TaskStop`, `BashOutput`, `KillShell`, `Skill`.
  - **Remote agents.** Each subagent's own calls pass the guard again. A remote agent's calls never reach this guard, so an `Agent` call that asks to run remotely is denied.
  - **Denied until a reviewed PR adds them: everything else.** That includes the tools that publish or send content on your behalf (`Artifact` and its companions, `PushNotification`, `SendMessage`, `SendToProject`, `RemoteTrigger`), the tools that schedule work (`CronCreate`, `ScheduleWakeup`, `Workflow`), the tools that change the checkout outside the file-edit tools (`EnterWorktree`, `ExitWorktree`), and the MCP resource readers, which would reach servers around the MCP allowlist.
  - **Why the web reads are listed.** A URL or a search query can carry data out of the session. So can `curl` in the shell, which the guard does not block, so the web tools add no path out that the shell lacks.

## SD-7. Credentials and identities

- **Credential selection.** These forms are blocked when they set, export or unset a listed variable:
  - an assignment before a command (`VAR=x cmd`);
  - `export`, `declare -x`, `typeset -x` and `unset`;
  - `env VAR=x` and `env -u VAR`.

  So are an `aws --profile` with any value other than the read-only profile, `aws configure set`, `import` and `sso`, git's credential settings and helpers, and the Keychain read commands (REQ-012.2).
- **Identity checks.**
  - **Commands.** The guard runs `aws sts get-caller-identity` and `gh api user` by the absolute paths the policy names (SD-3), never through `PATH`, with the hook's environment, which is Claude Code's environment. Each has a 3-second timeout, and the output is parsed as JSON. A missing executable gives `none`.
  - **Matching AWS.** The caller is matched on the role-name prefix, and on the account the read-only profile names in `~/.aws/config`, read with `configparser`.
  - **Matching GitHub.** The login is matched against the agent's login, which the launch script exports.
  - **Timeouts.** A timeout or a network error is transient. Missing, expired or rejected credentials give `none` (REQ-012.1).
- **Verdict store.**
  - **Location and permissions.** `~/Library/Caches/sre-lab-guard/` on macOS, owner-only (0700). It holds one file per session and provider, created with exclusive create, at mode 0600.
  - **File names.** The session ID must match the UUID format before it becomes part of a file name; anything else blocks as `guard-input`.
  - **What a file holds.** The status, the time of the check, the latest change time of the watched credential files, and a reason code. Never an identity.
  - **Trust.** A file is trusted only if you own it, its mode is 0600 and its session ID matches.
  - **Rechecks.** A newer change time on a watched file sends the check round again. The new verdict replaces the old one by an atomic rename.
  - **Failures.** If the store cannot be written, the call blocks (REQ-012.1).

## SD-8. The launch script

`tools/claude-hooks/start-claude.sh` (bash 3.2, ShellCheck-clean) is the one way to start Claude Code for this project (REQ-014.1):
1. Clear every `UV_` variable, every AWS credential variable, `GH_TOKEN`, `GITHUB_TOKEN` and `GH_CONFIG_DIR`.
2. Export `AWS_PROFILE` as the read-only profile.
3. Read the agent's token from the macOS Keychain straight into `GH_TOKEN`, never echoing it, and export the agent's login.
4. Run `claude` in place of the script.

The coding agent cannot run the Keychain read itself (SD-7).

## SD-9. The audit log

- **Writing.** Each block appends one JSON line in a single write, under the size at which an append to a file stays atomic, with the file opened in append mode. The fields are the time, the tool type, the rule, and the MCP server and tool (REQ-006.1).
- **Failures.** If the log cannot be written, the call is still blocked and a note goes to the hook's error output.
- **In the repository.** The log stays tracked. As a protected path, it changes in a PR only with your label.

## SD-10. Settings wiring

- **The wiring.** `.claude/settings.json` holds one PreToolUse entry for the guard on the catch-all matcher, with `onFailure: block` and `timeout: 30`. Its command starts uv by its absolute path, `/opt/homebrew/bin/uv`, names the interpreter, and turns off project, configuration and downloads. It then runs the guard from `$CLAUDE_PROJECT_DIR` with `-I -S` (REQ-005.2).
- **No personal value in the public file.** The uv path is Homebrew's standard one, so the committed file and the shape check carry it as it is. If uv moves, the policy and the wiring change together, in one PR that needs your label.
- **Keeping it in shape.** The source copy lives in `tools/claude-hooks/settings.hooks.json`. You install it from a terminal outside Claude Code, as ADR-0004 describes. The CI settings check compares the PR's file against this shape, and rejects `disableAllHooks` (REQ-009.1).

## SD-11. The privileged CI workflow

- **Trigger.** `.github/workflows/guardrail-gate.yml` runs on `pull_request_target`: opened, reopened, edited, synchronised, labelled, unlabelled and ready for review.
- **Permissions.** It checks out only the base branch. It holds `contents: read` and `pull-requests: read`, and `id-token: write` only in the simulation job (REQ-008.1).
- **Data.** It reads the PR through the API with the read-only token: the changed files, the labels, the timeline's `labeled` events and their actors, and the PR's `.claude/settings.json` fetched at the head commit as text. PR text reaches the scripts only through environment variables.
- **Changed files.** The gate pages through the whole list, 100 files per page, and checks both names of every entry: `filename`, and `previous_filename` for a rename. Moving a protected file out of its path therefore still needs your label. The gate fails closed when:
  - a page cannot be read;
  - the list reaches GitHub's limit of 3,000 files;
  - the count it read differs from the PR's `changed_files`.

  Its tests (REQ-007.1) include a rename out of a protected path, a deletion and a list at the limit.
- **Jobs.**
  - `guardrail-paths`: the label's actor must be the repository owner (REQ-007.1).
  - `settings-wiring` (REQ-009.1).
  - `pr-evidence`: the existing PR description check, moved here.
  - `iam-simulation`: simulates the live read-only role (REQ-013.1) on every PR and in a daily scheduled run, through the simulation role below.
- **The simulation role.** It is kept apart from the Terraform plan role, which PR code can assume through `terraform.yml`.
  - **Environment.** `iam-simulation` runs in a GitHub environment, `guardrail-gate`, whose deployment branches are limited to `main`. GitHub names a job's environment in its OIDC subject, so the job presents `<repository>:environment:guardrail-gate`. A `pull_request_target` job runs on its base branch, `main`, so the environment admits it. Infrastructure Design confirms this on a test PR before the check becomes required.
  - **Role.** A new role, `sre-lab-ci-iam-simulation`, trusts that subject alone. Its one permission is `iam:SimulatePrincipalPolicy` on the live read-only role. Its ARN is the environment's secret, so only jobs in the environment read it, and the account ID stays out of logs.
  - **Why PR code cannot reach it.** A `pull_request` job runs on `refs/pull/<n>/merge`, which the environment rejects. The agent's token cannot change workflows or environments.
  - **What stays the same.** The plan role `sre-lab-ci-terraform-plan` gains nothing.
  - **What this refines.** BR6.8, REQ-013.1 and the tech-stack decision put the permission on the plan role; this design gives it its own role. GitHub does not document the subject a `pull_request_target` job presents without an environment, so nothing here depends on it.
- **Lint.** A self-test lints this workflow: no checkout of a PR ref, and no event text placed in a `run` script.

## SD-12. The unprivileged checks

These run on `pull_request`, against the PR's own code, with read-only permissions and no OIDC token:
- `guard-tests` (REQ-015.1), including the meta-test that every policy rule has both kinds of case;
- `quality`: Ruff, mypy in strict mode, the 80% coverage floor and ShellCheck (REQ-150.1);
- `pinning`: `check_pins.sh` extended to workflows, images and `.mcp.json` (REQ-112.1);
- `traceability`: `check_req_citations.py` with one list per unit (REQ-151.1);
- `oidc-only`: a workflow scan for static AWS keys and roles that are not read-only (REQ-152.1).

The Terraform plan from u1 (`terraform.yml`) is the one job that runs PR code with a cloud credential: the read-only plan role, to which u2 adds nothing.

## SD-13. The agent's identity and the ruleset

- **The machine user and its token.** The token is fine-grained and covers this repository only: contents and pull requests read and write, metadata read, no workflows, no administration, expiring within one year. You create it and store it in the Keychain from your own terminal (REQ-007.2).
- **The ruleset.** You apply it with `gh api` from your own terminal, after the machine user's first PR has merged. It requires the checks of SD-11 and SD-12 for every author and one approval, dismisses stale approvals, blocks force pushes and deletions, and has no bypass list. The repository setting that lets GitHub Actions approve pull requests stays off, so no workflow can supply that approval. A read of the ruleset and of that setting afterwards confirms each one (REQ-007.3, REQ-073.1).
- **The environment.** You also create `guardrail-gate` with `gh api`, with its deployment branches limited to `main` and the simulation role's ARN as its secret (SD-11).

## SD-14. Input validation at the guard's boundary

- **Size and shape.** Hook input above 1 MiB, JSON that does not parse, or missing fields all block.
- **Format checks.** Session IDs must match the UUID format. Tool and MCP names must use letters, digits, `_`, `-` and `.`. File paths are checked as text before they are normalised.
- **Process.** The guard never runs anything the input names. The only subprocesses it starts are the two identity commands, each by absolute path with a fixed argument list.

## SD-15. Time budget

| Step | Expected |
|---|---|
| Interpreter start through `uv run` | about 20 ms, measured |
| Policy load and validation | a few ms |
| Command analysis | under 5 ms for ordinary commands; bounded by the limits in SD-4 |
| Identity check | about 0.2 to 1 s, once per session and provider; cached in the verdict store |

So an ordinary call stays well under 100 ms at the 95th percentile (REQ-005.3). A benchmark test runs a fixed corpus of commands and fails above that target, or above three times it on CI runners.
