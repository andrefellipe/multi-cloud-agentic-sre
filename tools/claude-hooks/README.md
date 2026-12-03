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
