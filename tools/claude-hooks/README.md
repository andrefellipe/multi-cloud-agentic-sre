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

`guard.py` is the guardrails unit's replacement for `guard-bash.sh` (u2, REQ-001 to REQ-006). Claude Code will start it once per tool call, for every tool, through one catch-all matcher. It judges the call against `guard-policy.toml` beside it. It prints Claude Code's JSON deny when the call is blocked; an allowed call prints nothing, so Claude Code's own permission rules still apply.

### What it blocks today

This first part covers paths, credential stores and tool types. The command rules (Terraform, kubectl, Helm, cloud CLIs, `gh`), the identity checks and the MCP allowlist come in the next pull request.

| Rule | Blocks |
|---|---|
| `protected-path` | `Write`, `Edit`, `MultiEdit` or `NotebookEdit` on a protected path, in any spelling: relative, absolute, `~`, another case, `..`, or through a link (REQ-001.1) |
| `protected-path-shell` | a shell command that names a protected path, or one of the settings keys `disableAllHooks` and `allowManagedHooksOnly`, unless it is a plain read on the policy's list (`cat`, `grep`, `ls`, `git diff` and the like); a write whose target the guard cannot work out before it runs (REQ-002.1) |
| `credential-store` | a shell command that names `~/.azure/`, the agent's Azure CLI folder, `~/.aws/credentials`, `~/.aws/sso/cache/` or `~/.config/gh/`, reads included; a `Read`, `Grep` or `Glob` inside one of them, and a `Grep` from a folder above one (REQ-002.1) |
| `unparsed-command` | a command the analyser cannot split with confidence: over 64 KiB, nested more than five levels, or a shell construct it does not model (`case`, functions, `$'...'`, a pipe into a shell) |
| `mcp-not-allowlisted` | every MCP tool, until the allowlist arrives |
| `unknown-tool` | a tool not on the policy's known-tools list |
| `remote-agent` | an `Agent` or `Task` call that asks to run remotely, where the guard would not see its calls |
| `monitor-not-command` | `Monitor` with a WebSocket instead of a command |

The guard itself blocks with `guard-runtime`, `guard-input`, `guard-policy`, `guard-deadline` or `guard-failure` when it cannot judge the call: the wrong interpreter, input it cannot read, a missing or invalid policy, more than 10 seconds, or any error (BR5.1, REQ-005.1). Each block appends one line to `docs/evidence/hook-audit.jsonl` with the time, the tool type, the rule, and for MCP the server and tool, nothing else (REQ-006.1).

The policy lists the protected paths, the reads allowed on them, the write commands, the analyser's limits and the tool types. It is itself a protected path, and nothing outside the guard's own folder can point the guard at another policy.

### How it runs

The guard uses the standard library only. It runs under uv-managed CPython 3.12, started with `-I` (isolated) and `-S` (no `site`), and checks that before it judges anything (REQ-005.2). The hook command the wiring PR will use is:

```bash
/opt/homebrew/bin/uv run --no-project --no-config --managed-python --no-python-downloads --python 3.12 python -I -S "${CLAUDE_PROJECT_DIR}/tools/claude-hooks/guard.py"
```

- `--no-project` and `--no-config` keep uv away from the project's environment and configuration files, which the agent can edit.
- `--managed-python` and `--no-python-downloads` use only an interpreter uv has already installed, from `~/.local/share/uv/python/`, which is a protected path.
- The hook entry will use the catch-all matcher, `"onFailure": "block"` and a 30-second timeout. The guard's own deadline is 10 seconds.

Before wiring, install the interpreter once with `uv python install 3.12`. Without it, every call is blocked as `guard-runtime`.

### Test

```bash
make test-u2
```

The tests in `tests/u2/` cover every rule with an allowed and a blocked case (BR6.4, REQ-015.1). Some tests run the real hook process: a copy of the guard in a temporary project, under the uv-managed interpreter, with a temporary home. Those skip when the tests do not run on uv-managed CPython 3.12. The `guard-tests` CI job sets `SRE_GUARD_REQUIRE_HOOK_PROCESS=1`, which makes such a skip a failure. The deadline test waits the full 10 seconds.

`tests/u2/test_benchmark.py` runs a fixed corpus of ordinary commands through the hook process and fails when the 95th percentile is above 100 ms, or above 300 ms on CI (REQ-005.3).

### What it does not see

Read-only credentials and the `main` ruleset stay the controls the project relies on. The guard reads the text of each call, so it does not see:

- what a script file, a `make` target or a program does once it runs, for example `ruff format .` rewriting files under a protected folder;
- which files exist in a credential store, when a `Glob` pattern's wildcard reaches into one: `Glob` returns names only, as `ls` does;
- copies of the project outside its root, such as worktrees under `build/`, because the project paths are protected relative to the guard's own checkout.

Inside a protected folder every relative word lies under it, so there only plain reads pass.
