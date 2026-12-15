# Claude Code guardrail hook

`guard-bash.sh` runs before every Bash command Claude Code wants to execute. It blocks commands that only a human may run in this project and logs each block to `docs/evidence/hook-audit.jsonl`, recording the rule but never the full command.

## What it is, and what it is not

The hook is a seatbelt, not a lock. It reads the text of a command, so it stops the ordinary forms of a forbidden command, including a slip by an agent that means well. It does not stop a caller who sets out to get past it: a command built from a variable, hidden in a script file, or encoded is not seen.

The control that the project relies on is elsewhere: Claude works with read-only cloud credentials, CI holds a read-only plan identity, and the `main` ruleset lets only the human merge. The hook is the second line behind those.

## What it blocks

| Tool | Blocked |
|---|---|
| `terraform`, `tofu`, `tools/tf.sh` | `apply`, `destroy`, `import`, `refresh`, `taint`, `untaint`, `test`, `force-unlock`, `state rm`/`mv`/`push`/`replace-provider`, `workspace new`/`delete` |
| `kubectl` | `apply`, `create`, `delete`, `replace`, `patch`, `edit`, `scale`, `autoscale`, `drain`, `cordon`, `uncordon`, `taint`, `label`, `annotate`, `set`, `expose`, `run`, `exec`, `cp`, `debug`, `certificate approve`/`deny`, `rollout restart`/`undo`/`pause`/`resume` |
| `helm` | `install`, `upgrade`, `uninstall`, `delete`, `rollback`, `test`, `push` |
| `git` | a forced push (`--force…`, `--mirror`, `-f` alone or among other short flags, `+refspec`), a push that deletes (`--delete`, `-d`, `:branch`), a push to `main`, `reset --hard` |
| `gh` | `pr merge`, `pr review --approve`, `--delete-branch`, `repo delete`/`archive`/`rename`/`edit`, `ruleset delete`, `release delete`, `secret` and `variable` `set`/`delete`, `workflow run`/`enable`/`disable`, and `api` with `PUT`, `PATCH` or `DELETE` |
| `az` | the common write verbs (`create`, `update`, `set`, `delete`, `purge`, `add`, `remove`, `enable`, `disable` and their hyphenated forms; `start`, `stop`, `invoke`, `register`, `move`, `upload`, `deploy` and the like), `login`, `logout`, `aks get-credentials`, and `rest` with `PUT`, `PATCH` or `DELETE` |
| `aws` | verbs that begin `create-`, `update-`, `put-`, `delete-`, `remove-`, `terminate-`, `stop-`, `start-`, `reboot-`, `modify-`, `attach-`, `detach-`, `associate-`, `disassociate-`, `run-`, `publish-`, `send-`, `tag-`, `untag-`; `invoke`; `s3 rb`, `rm`, `mv` |
| `rm` | a delete of `/`, `/*`, `~` or `$HOME` |

Changing the account or installing into the CLI is the human's too, so `az account set`, `az config set` and `az extension add` are blocked by the same verbs.

How it reads a command:

- The text is lower-cased and its quotes and backslashes are dropped, so `"kubectl" delete` and `--method PUT` read like their plain forms.
- It is cut into segments at `;`, `|`, `&&`, `||`, `$(`, backticks, a trailing `&`, line ends and comments; a line that ends in a backslash continues on the next. A segment is blocked when it holds a guarded tool and, later in the same segment, one of that tool's verbs as a whole word. Flags in between do not hide the verb: `terraform -chdir=infra/azure/lab apply` and `kubectl -n demo delete pod x` are blocked. `plan -out apply.tfplan` and `kubectl diff -f patch.yaml` are not.
- For `az`, only the command words before the first flag are read, so a flag's value such as `-n create-lab` is not taken for a verb.
- A `kubectl` or `helm` dry run passes only when `--dry-run`, `--dry-run=client` or `--dry-run=server` is in the same segment as the verb. `kubectl auth can-i` passes: it asks and changes nothing.
- It fails closed on text. A commit message or a heredoc that mentions a forbidden command is blocked too, and because several verbs are everyday words (`set`, `add`, `start`, `upgrade`), a sentence that holds a tool's name and such a word is blocked as well. Write such text to a file and pass the file (`git commit -F`, `--body-file`).
- It fails closed on itself. If its own text handling fails, the command is blocked with the rule `guard error`.
- The audit line holds the tool and, for `terraform`, `kubectl` and `helm`, the verb. Both are words fixed in the script, never part of the command.

Known gaps, left open until the guardrails unit (u2) replaces this list with deny-by-default rules:

- anything run through a script file, `make`, a variable or an encoded string;
- `az rest` and `gh api` with `POST`, which this project uses for read queries and which can also write, and GraphQL mutations;
- `az` verbs outside the list above (for example `generate-sas`), and `az` with a flag before its command words;
- `terraform init -migrate-state`, `helm repo add`, `git push --all`, `aws s3 sync --delete`;
- the words `--dry-run` inside a quoted value on a `kubectl` or `helm` write, which pass as a dry run.

The hook fails closed: `settings.hooks.json` sets `"onFailure": "block"`, so Claude Code also blocks the command when the script can't start, times out, or exits with a code other than 0 or 2. If every Bash command is suddenly blocked, check that `guard-bash.sh` exists and is executable, then run its tests.

## Install

AI-DLC's installer writes its own `.claude/settings.json`, so add this hook after running `aidlc config --harness claude`, and again after any later run that rewrites the file. AI-DLC doesn't let Claude Code edit `.claude/settings.json`, so run these steps yourself, in a terminal outside Claude Code, from the repository root. They need `jq`.

1. Build the merged settings and review the change:

   ```bash
   merged="$(mktemp)"
   jq --slurpfile add tools/claude-hooks/settings.hooks.json '
     reduce ($add[0].hooks | to_entries[]) as $event (.;
       .hooks[$event.key] = [(.hooks[$event.key] // [])[]
                             | select(tostring | contains("tools/claude-hooks/") | not)]
                            + $event.value)
   ' .claude/settings.json > "$merged"
   diff -u .claude/settings.json "$merged"
   ```

   In the diff, only the `guard-bash.sh` group at the end of `PreToolUse` may change; every AI-DLC hook and permission stays. The filter first drops any group that already runs a script from `tools/claude-hooks/`, so running it again, for example after `settings.hooks.json` changes, doesn't add a duplicate.

2. Install it, in the same terminal:

   ```bash
   cp "$merged" .claude/settings.json && rm "$merged"
   ```

3. Restart Claude Code, then ask it to run `terraform apply`. The command must be blocked, and a line must appear in `docs/evidence/hook-audit.jsonl`.

## Test

```bash
bash tools/claude-hooks/test-guard.sh
```

CI runs the same tests on every pull request. To change a rule, change the script and its tests in the same PR.

## The coding agent's guard, `guard.py` (not wired yet)

> **Not wired yet.** Nothing runs `guard.py` today: `settings.hooks.json` and `.claude/settings.json` still run only `guard-bash.sh`, which stays the live hook. A later u2 pull request wires the new guard in and retires `guard-bash.sh`. Until then, the guard is code and tests only.

`guard.py` is the guardrails unit's replacement for `guard-bash.sh` (u2, REQ-001 to REQ-006, REQ-010 to REQ-012). Claude Code will start it once per tool call, for every tool, through one catch-all matcher. It judges the call against `guard-policy.toml` beside it. It prints Claude Code's JSON deny when the call is blocked; an allowed call prints nothing, so Claude Code's own permission rules still apply.

### What it blocks today

Paths, credential stores and tool types, the command rules, the MCP allowlist and the identity checks. A shell command is read by the analyser into the segments it runs, nested ones included. The path rules go first, then the credential rule over every segment, then the nested-agent check, then the persistence check, then the live-checkout check, then the verb families and the cloud CLI rules segment by segment; the first rule that blocks names the block. The identity checks run last, and only for a call every rule allowed.

The protected paths include the places where code the agent planted would run later without the guard, in your terminal with your sign-ins, in an AI-DLC hook or in another Claude Code session (REQ-014.1):

- in the project, all of `.git/` (its hooks run on your commits and pushes; a worktree's git folder is under `.git/worktrees/`) and all of `.claude/` (Claude Code's settings, and AI-DLC's hook and tool sources, which its hooks run on every tool call);
- in your home, what Claude Code 2.1.347 loads or runs at user level, from its `.claude` directory reference: `~/.claude/settings.json`, `CLAUDE.md`, `rules/`, `skills/`, `commands/`, `agents/`, `agent-memory/`, `output-styles/`, `workflows/`, `plugins/`, `hooks/`, `dev-mods/`, `remote-settings.json`, `remote-settings-consent.json`, `shell-snapshots/` (the Bash tool sources them), `session-env/`, `tasks/`, `jobs/` and `daemon/`, plus `~/.claude.json`; `~/.claude/projects/` and `~/.claude/plans/` stay writable for the session's own memory and plan files;
- git's `~/.gitconfig` and `~/.config/git/` (configuration, attributes and ignore files), all of `~/.local/bin/`, where AI-DLC's hooks find `aidlc`, all of `/opt/homebrew/`, and `~/Library/LaunchAgents/`.

| Rule | Blocks |
|---|---|
| `protected-path` | `Write`, `Edit`, `MultiEdit` or `NotebookEdit` on a protected path, in any spelling: relative, absolute, `~`, another case, `..`, through a link to it, or through a link inside a protected folder, wherever that link points (REQ-001.1) |
| `protected-path-shell` | a shell command that names a protected path, or one of the settings keys `disableAllHooks` and `allowManagedHooksOnly`, unless it is a plain read on the policy's list (`cat`, `grep`, `ls`, `git diff`, `jq`, `yq` without `-i`/`--inplace`/`-s` and the like). A word that is one path is judged by where it resolves: an absolute or `~` path exactly, a relative one from the folder the command runs in, so `~/.claude/projects/x` or another repository's `.git` is not the project's `.claude/` or `.git/`. Text the guard cannot resolve that way (inline code, a heredoc, a list such as `a,.claude/x`, a flag with its value stuck on, a relative path after a `cd` it cannot follow) is searched for the protected paths' names as well; a credential store's name counts in any text. Also blocked: a write whose target the guard cannot work out before it runs. A program run from a protected path by a relative, `./`, absolute or linked path, behind `env`, `exec`, `command`, `nohup`, `time`, `timeout`, `nice`, `xargs` or `find -exec`, through `source` or `.`, or through a shell or interpreter, unless the deepest protected path that holds it is marked `runnable`: the scripts under `tools/claude-hooks/` and `tools/ci/`, anything in `~/.local/bin/` (Claude Code's launcher, `aidlc`) and `~/.local/share/claude/`, anything in `/opt/homebrew/` but uv, `az`, `gh` and `aws`, a git hook; a bare name, when the command changed `PATH` and runs in a protected folder; a program by a relative path from a folder the guard cannot work out. A command the policy's `writtenBy` lists as writing a protected path without naming it: `uv python install`/`uninstall`/`upgrade`, `uv tool install`/`uninstall`/`upgrade`, `uv cache clean`/`prune` and `uv self update` (REQ-002.1, REQ-005.2) |
| `credential-store` | a shell command that names `~/.azure/`, the agent's Azure CLI folder, `~/.aws/credentials`, `~/.aws/sso/cache/`, `~/.config/gh/`, `~/.ssh/`, uv's `~/.local/share/uv/credentials/` or Claude Code's `~/.claude/.credentials.json`, reads included; a `Read`, `Grep` or `Glob` inside one of them, and a `Grep` from a folder above one (REQ-002.1) |
| `credential-switch` | a command that picks other credentials, another CLI folder or another sign-in: setting, exporting, unsetting or reading into a listed variable (`AZURE_*` and `ARM_*` but the reviewed `allowedCloudVariables`, the AWS profile and key variables, `GH_TOKEN`, `GITHUB_TOKEN`, `GH_CONFIG_DIR`, git's `GIT_CONFIG_*` and `GIT_ASKPASS`, and `GIT_SSH`, `GIT_SSH_COMMAND`, `GIT_SSH_VARIANT`, `GIT_PROXY_COMMAND`, `SSH_ASKPASS`, `SSH_ASKPASS_REQUIRE` and `SSH_AUTH_SOCK`) in any form; `env -i` and `exec -c`; `az login`, `az account set`, `gh auth login`, `aws configure` and the rest of the selector list; the credential flags; git's credential settings and helpers. SSH, which signs in with your key rather than the agent's token: `ssh`, `scp`, `sftp`, `ssh-add`, `ssh-agent`, `ssh-keygen` and `ssh-copy-id`; `rsync` to a `host:path` or `rsync://` remote, or with `-e`/`--rsh`; a git command with an SSH remote where git takes a repository (`user@host:path`, `host.domain:path` or `host:path`): the repository operand of `push`, `pull`, `fetch`, `clone`, `ls-remote`, `fetch-pack`, `send-pack` and `request-pull`, the URLs of `remote add`, `remote set-url` and `submodule add`, `push --repo` and `archive --remote`; any git word that starts with `ssh://`, `git+ssh://` or `ext::`. A message, a `rev:path` or a refspec shaped like `host:path` is not a remote; the git settings `remote.*`, `url.*`, `core.sshCommand`, `core.gitProxy` and `core.askPass` through `-c`, `--config-env` or any `git config` but a read. The Keychain's `security`, in any form. A heredoc body that does one of these counts too (REQ-012.2, REQ-014.1) |
| `nested-agent` | Claude Code started from the shell, with settings and hooks its command line would choose: the program `claude` bare, by path or behind a wrapper, and the package `@anthropic-ai/claude-code` (or `claude`) through `npx`, `bunx`, `pnpx`, `npm exec`, `pnpm dlx`, `yarn dlx`, `bun x` or `node` (REQ-014.1) |
| `persistence` | a command that leaves code to run later outside this session without naming where. git's configuration: `git config` in any scope (`--local`, `--global`, `--system`, `--worktree`, `--file`/`-f`, `--blob`) and any form but a read (`--add`, `--replace-all`, `--unset`, `--rename-section`, `--remove-section`, `--edit`, the bare `key value` and `key` forms, `set` and `unset`); reads pass: `--get`, `--get-all`, `--get-regexp`, `--list`/`-l`, `get` and `list`, with `--show-origin` or `--show-scope`. `git maintenance start`/`stop`/`register`/`unregister`, `git lfs install`/`uninstall`/`update`, `git init` or `clone` with `--template`, `git clone` with `-c`/`--config`, `init.templateDir`, and setting or exporting `GIT_TEMPLATE_DIR`. Installs into a folder on `PATH`: `brew` but `list`, `info`, `--prefix`, `--version`, `config` and `doctor`; `npm`, `pnpm`, `yarn`, `bun` and `deno` global installs and removals, `link`, `yarn global`, `pnpm setup`, the self-updates and `config` writes; `corepack enable`/`disable`; `pip` or `python -m pip` `install`/`uninstall` with `--user`, or by any pip but a virtual environment's own (`<venv>/bin/pip` beside a `pyvenv.cfg`), and `pip config` writes; `uv pip` with `--system` or `--break-system-packages`; `uv tool update-shell` and `uv python update-shell`; `pipx` but `list` and `--version`; `cargo install`/`uninstall`/`binstall`, `go install`, `gem install`/`update`/`uninstall`. Jobs macOS starts later: `launchctl`, `crontab` but `crontab -l`, `at`, `batch` and `osascript`, in every form. `uv sync`, `uv add`, `uv run` and a project's own `npm install` pass (REQ-014.1, REQ-002.1) |
| `live-checkout` | a command that would switch the project checkout's branch or rewrite its files without naming a path, and so could replace `.claude/settings.json`, `tools/claude-hooks/` or `.github/` with another copy. git run in the project checkout (the session's folder or `git -C` lands in the project but not in a worktree or repository of its own under `build/`), or in a folder the guard cannot know: `checkout`, `switch`, `reset`, `merge`, `pull`, `rebase`, `cherry-pick`, `revert`, `am`, `restore`, `read-tree`, `checkout-index`, `clean`, `bisect` and `sparse-checkout` in every form, `apply` but with `--check`, `--stat`, `--numstat` or `--summary`, `stash` but `list` and `show` (the stash stack is shared by every worktree), and `submodule update`; any of these with `--git-dir`, `--work-tree`, `-c core.worktree` or a `GIT_DIR`, `GIT_WORK_TREE`, `GIT_INDEX_FILE` or `GIT_COMMON_DIR` variable, and setting or exporting one of those; any git command with a `-c` or `--config-env` that defines an alias or that the guard cannot read. `git worktree add` or `move` to a place in the project outside `build/`. `patch`, and archive extraction (`tar`/`bsdtar` `-x`/`--extract`, `unzip`, `ditto -x`, `cpio -i`/`-p`), into the project outside `build/`, into or above a protected path, or into a folder the guard cannot know, by the working folder, `-C`, `-d`, `-D`, `--directory` or the destination operand. The same commands pass in a worktree under `build/`; the analyser keeps the folder before a `cd` as well, so use `git -C build/wt-<name>` there (REQ-002.1, REQ-014.1) |
| `terraform-write` | `terraform`, `tofu` and `tools/tf.sh` writes: `apply`, `destroy`, `import`, `refresh`, `taint`, `untaint`, `force-unlock`, `test`, `state rm`/`mv`/`push`/`replace-provider`, `workspace new`/`delete` (REQ-010.1) |
| `kubectl-write` | every `kubectl` verb that changes a cluster or reaches into a pod, unless it is a dry run: every `--dry-run` among its own words is bare, `client` or `server` (REQ-010.1) |
| `helm-write` | `helm install`, `upgrade`, `uninstall` (and `delete`, `del`, `un`), `rollback`, `push`, `test`, with the same dry-run rule (REQ-010.1) |
| `git-remote-write` | a forced or mirror push, a push that deletes a branch, a push to `main`, `git reset --hard` (anywhere, worktrees under `build/` included: it comes from `guard-bash.sh`'s list, which `test-guard.sh` and the parity tests hold the new guard to), and a change to the checkout's remotes: `git remote add`, `set-url`, `rename`, `remove`/`rm` and `git submodule set-url` (REQ-011.1) |
| `github-write` | `gh pr merge`, approving a review, deleting a branch on close, repository, release, ruleset, secret, variable and workflow changes; `gh api` with a method other than GET, or with a field, except a GraphQL query with no mutation (REQ-011.1) |
| `infra-tool-write` | `deploy`, `destroy`, `up`, `publish` and the other write verbs of `cdk`, `sam`, `pulumi`, `eksctl`, `serverless`, `copilot`, `azd` and `func` (REQ-011.1) |
| `cloud-cli-not-read` | an `az` command that is not a read, or that reads a secret: the `secretReads` list (tokens, Key Vault, storage keys and contents, cluster and registry credentials, app settings) and any command word holding `keys`, `secret`, `credential`, `connection-string`, `appsettings`, `sas` or `token`; `--debug`; `az rest` but a GET on Azure Resource Manager with its few flags (REQ-011.2) |
| `aws-not-in-scope` | every `aws` command, and every MCP tool marked as calling AWS, while the policy's `awsEnabled` is off, until Phase 5 (REQ-011.3) |
| `unparsed-command` | a command the analyser cannot split with confidence: over 64 KiB, nested more than five levels, or a shell construct it does not model (`case`, functions, `$'...'`, a pipe into a shell); and a word the guard cannot know (a variable, a command substitution, words xargs adds) where it could change a command rule's decision |
| `mcp-not-allowlisted` | an MCP tool whose server, source and name are not all on the allowlist: today only `context7`'s `resolve-library-id` and `query-docs`, from the project's `.mcp.json` (REQ-003.1). `ListMcpResourcesTool` and `ReadMcpResourceTool` count as calls of the server their `server` field names, under their own names, so they pass only when that server's resource tool is on the allowlist, and none is today; with no server they reach every server, and are blocked |
| `unknown-tool` | a tool not on the policy's known-tools list. Left off after a review of Claude Code's tools at 2.1.347: `SendMessage`, `EnterWorktree`, `ExitWorktree`, `Workflow`, the cron and wake-up tools, `RemoteTrigger`, `REPL`, `PowerShell`, and the tools that reach claude.ai or a phone; the policy's comment gives each reason |
| `remote-agent` | an `Agent` or `Task` call that asks to run remotely, where the guard would not see its calls |
| `monitor-not-command` | `Monitor` with a WebSocket instead of a command |
| `identity-not-read-only` | an Azure read when the session's Azure CLI is signed in as anyone but the agent's read-only user, in its own folder (REQ-012.1) |
| `github-identity` | a `gh` call, or a git command that talks to the remote, when `GH_TOKEN` is not the agent's machine user (REQ-012.1) |
| `identity-check-failed` | an identity check that cannot finish: a timeout, a network error, a CLI that is missing, or a verdict that cannot be stored (REQ-012.1) |

The guard itself blocks with `guard-runtime`, `guard-input`, `guard-policy`, `guard-deadline` or `guard-failure` when it cannot judge the call: the wrong interpreter, input it cannot read, a missing or invalid policy, more than 10 seconds, or any error (BR5.1, REQ-005.1). Each block appends one line to `docs/evidence/hook-audit.jsonl` with the time, the tool type, the rule, and for MCP the server and tool, nothing else (REQ-006.1).

The policy lists the protected paths, which of them hold programs the agent may run (`runnable`: the Homebrew CLIs uv, `az`, `gh` and `aws` inside `/opt/homebrew/`, uv's Pythons, tools and cache; the deepest entry that holds a program decides) and the commands that write them without naming them (`writtenBy`), the reads allowed on them, the write commands, the analyser's limits and the tool types; the verb families, the Azure read model and the dormant AWS one; the credential selectors and the startup files; the identity settings; and the MCP allowlist. Every key is required. It is itself a protected path, and nothing outside the guard's own folder can point the guard at another policy.

### The identity checks

Before the first Azure read of a session, and before the first GitHub use, the guard checks who the CLI is signed in as (SD-7, BR4.1 to BR4.5):

- **Azure.** `AZURE_CONFIG_DIR` must be the agent's own folder. The guard runs `az account get-access-token --output json`, decodes the token in memory and compares its object ID, tenant and delegated scope with the identity file. The token and any error text are dropped at once.
- **GitHub.** `gh api user --jq .login` must print the agent's machine user.
- **First, both.** The guard's environment and the shell startup files (`~/.zshenv`, `~/.zprofile`, `~/.zshrc`, `~/.zlogin`, `~/.bash_profile`, `~/.bashrc`, `~/.profile`) must not set a listed variable, other than the two the launch command sets.

The CLIs run by the absolute paths in the policy's `[identityCommands]`, each a protected path, with a fixed argument list and a 3-second timeout. The verdict is kept per session and provider in `~/Library/Caches/sre-lab-guard/` (folder 0700, files 0600), holding the status, the times and a reason code, never an ID, a login or a token. A later call reuses it until one of the watched files changes: the identity file, the agent's Azure folder files, `~/.config/gh/` and the startup files.

The checks read the local identity file, `~/.config/sre-lab-guard/identity.toml`, which you write once; it must be yours and mode 0600. It holds four keys and no secret: `azureConfigDir` (the agent's Azure CLI folder), `azureObjectId` and `azureTenantId` (the read-only user's GUIDs), and `githubLogin` (the machine user). Until it exists, every Azure read and every `gh` call is blocked as `identity-not-read-only` or `github-identity`.

### How it runs

The guard uses the standard library only. It runs under uv-managed CPython 3.12, started with `-I` (isolated) and `-S` (no `site`), and checks that before it judges anything (REQ-005.2). The hook command the wiring PR will use is:

```bash
/opt/homebrew/bin/uv run --no-project --no-config --managed-python --no-python-downloads --python 3.12 python -I -S "${CLAUDE_PROJECT_DIR}/tools/claude-hooks/guard.py"
```

- `--no-project` and `--no-config` keep uv away from the project's environment and configuration files, which the agent can edit.
- `--managed-python` and `--no-python-downloads` use only an interpreter uv has already installed, from `~/.local/share/uv/python/`. That folder, the rest of `~/.local/share/uv/` and `~/.cache/uv/` are protected paths: the agent may run what is in them, but not write there, nor run `uv python install`, `uv tool install`, `uv cache clean` or `uv self update`.
- The hook entry will use the catch-all matcher, `"onFailure": "block"` and a 30-second timeout. The guard's own deadline is 10 seconds.

Before wiring, install the interpreter once in your own terminal with `uv python install 3.12`; the guard blocks that command for the agent. Without the interpreter, every call is blocked as `guard-runtime`.

### Test

```bash
make test-u2
```

The tests in `tests/u2/` cover every rule with an allowed and a blocked case (BR6.4, REQ-015.1). Some tests run the real hook process: a copy of the guard in a temporary project, under the uv-managed interpreter, with a temporary home. Those skip when the tests do not run on uv-managed CPython 3.12. The `guard-tests` CI job sets `SRE_GUARD_REQUIRE_HOOK_PROCESS=1`, which makes such a skip a failure. The deadline test waits the full 10 seconds.

No test runs a real `az`, `gh` or `aws`. The identity tests write small fake CLIs under a temporary folder and point a test policy's `[identityCommands]` at them; the fake `az` prints a token built from made-up claims. `tests/u2/test_guard_bash_parity.py` holds every case of `test-guard.sh` and checks that the new guard decides it the same way, apart from a listed few where it is stricter or reads quotes as data.

`tests/u2/test_benchmark.py` runs a fixed corpus of ordinary commands, gated Azure and GitHub reads among them, through the hook process and fails when the 95th percentile is above 100 ms, or above 300 ms on CI (REQ-005.3).

### What it does not see

Read-only credentials and the `main` ruleset stay the controls the project relies on. The guard reads the text of each call, so it does not see:

- what a script file, a `make` target or a program does once it runs, for example `ruff format .` rewriting files under a protected folder;
- commands that an interpreter's inline code starts, such as `python3 -c` calling `subprocess`, `claude` or `ssh`: the command rules judge shell segments, and inline code counts only for the path rules (BR1.3, BR3.1);
- a remote or submodule URL already in the checkout's git configuration or `.gitmodules`, which a plain `git fetch` or `git submodule update` follows: the guard judges the words of the command, not the configuration git reads;
- a git alias already in your git configuration (`git co` for `checkout`, say), which the `live-checkout` rule does not expand; the agent cannot add one, since `git config` writes, `-c alias.*`, `.git/` and `~/.gitconfig` are all blocked;
- the file names inside a patch or an archive unpacked under `build/`: the `live-checkout` rule judges where the command unpacks, not names inside it that climb out with `..`, are absolute or pass through a link the archive carries (it does block tar's `-P`/`--absolute-names`);
- a program that writes a protected path without naming it, other than the uv commands in the policy's `writtenBy` and the installers of the `persistence` rule: a script or a build that copies into `~/.local/bin/`, for example;
- a bare program name that a sourced file or a startup file finds on a changed `PATH`;
- other configuration that makes a program run later: `~/.kube/` exec plugins, `~/.docker/` credential helpers, `~/.npmrc` and `~/.config/uv/`, an editor's or a shell plugin's folder, and the managed settings under `/Library/Application Support/ClaudeCode/`, which only an administrator can write;
- `open` on a `.command` file or an app, which macOS runs outside the session, and the commands `git submodule foreach` or a git transport option such as `--upload-pack` runs;
- which files exist in a credential store, when a `Glob` pattern's wildcard reaches into one: `Glob` returns names only, as `ls` does;
- copies of the project outside its root, such as worktrees under `build/`, because the project paths are protected relative to the guard's own checkout;
- where an MCP server was configured. Claude Code's hook input does not say, so the guard works it out: a `claude_ai_` name is a claude.ai connector, a `plugin_` name a plugin, a server the project's `.mcp.json` declares a project server, and any other a user server. A local server in `~/.claude.json` with a project server's name would pass as that server, so that file is a protected path the agent cannot edit;
- a cloud write a read-only identity cannot make anyway: the command rules are a second line behind the read-only role and the machine user's token.

From now on, the owner brings merged changes into the project checkout from their own terminal, as runbook step 43 does: the agent can no longer switch, reset, pull or merge there.

The guard covers what runs inside the session. The remaining class is code the agent leaves in the checkout itself: anything you run from a checkout that holds agent changes outside `aidlc/`, such as `make check` or a script, runs the agent's code with your sign-ins, and so does an editor or `direnv` that runs a file from the checkout when you open it (`.envrc`, `.vscode/tasks.json`). So run nothing from a checkout whose `git status` shows changes outside `aidlc/` you have not read. The instruction files your own sessions load from a checkout (`CLAUDE.md`, `CLAUDE.local.md`, `AGENTS.md`, and the AI-DLC memory files under `aidlc/spaces/*/memory/` that `.claude/rules/aidlc.md` imports) are not code, but they steer an unguarded session: read their changes before you start one there.

Inside a protected folder every relative word lies under it, so there only plain reads pass.
