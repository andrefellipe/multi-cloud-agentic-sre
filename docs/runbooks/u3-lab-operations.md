# u3 runbook: lab operations

This runbook holds the steps that u3 (lab operations) needs outside Git. You run them from your own terminal, in the promotion order of u3's CI/CD design (`cicd-pipeline.md`, "Promotion"). The decisions behind them are in [ADR-0028](../adr/0028-lab-teardown-split-and-unattended-stop-job.md).

This first part comes with the settings file's pull request (`feat/REQ-131-lab-settings`, REQ-131). It covers:
- what u3 changes, and the order of its 19 pull requests;
- how you land a pull request's staged files, which five of them need;
- rollout step 1: the settings file joins the Terraform workflow's inputs.

Each later pull request that needs your steps adds its own part here.

Every step here is marked **(you)**, and you run it yourself, in a terminal outside Claude Code. The steps land protected files, approve and merge pull requests, and later apply Terraform and deploy code. The coding agent's guard refuses most of them, but not every block: a commit and a push pass it, for example. So never ask the agent to run a step of this runbook. The one exception is marked **(the coding agent)**: the live check of the guard's rule for the lab tool, in step 17, which only the agent's own session can run.

Run each block on its own, and read its result before you run the next one. No block holds a comment, so you can paste each one whole into zsh or bash. After each block, this runbook names the line it must print, and the one to send back, if there is one. Never paste a block's whole output into a chat, an issue or a file: an error from GitHub or Azure can carry an ID.

This file holds no IDs. Where a block needs the pull request's number, you type it once, in step 1.

## What u3 changes

- **The lab tool**, `tools/lab/labctl.py`: `status`, `teardown`, `full-teardown`, `start`, `keep`, and `rebuild` with its resume mode. Each writing command asks for your yes before it changes anything. The coding agent may run only `status`.
- **The hourly stop job**, a fifth function app, `labstop`, in the permanent layer. It stops a running lab whose lease has run out, and stops it at 03:00 UTC whatever the lease, unless a command is at work or an agent session is open. It can only list, read, stop and deallocate. It writes one run record an hour, and four alert rules mail you through `ag-ops` when it fails, stops running, is held back by the log cap, or has left the lab stopped for 48 hours.
- **The settings file**, `infra/azure/lab-operations.json`: every number the tool and the job use, and the names of the lab's groups, cluster and host. A change to it reaches the job when you apply the permanent root.
- **The budget** moves to a root of its own, `infra/azure/budget`, which no command of the tool plans. A US$1 test budget proves that its emails reach you, then goes.
- **CI and the guard**: two rules for the job's roles in the plan check, a second part of the daily drift run, and the guard's rule that keeps the coding agent to `status`.
- **The Rancher host's 03:00 shutdown** is removed once the job is live, which takes its place.
- **The Phase 1 gate**: its record, `docs/evidence/phase-1-gate.md`, and the `phase-1` tag.

## The order

The coding agent opens each pull request as the machine user. You approve it as code owner and merge it. The next pull request starts after you have merged the last one and run the steps it needs.

| PR | Branch | What it holds | What you do |
|---|---|---|---|
| 0 | `docs/adr-0028-lab-operations` | ADR-0028 | Merged as #103 |
| 1 | `feat/REQ-131-lab-settings` | The settings file and its model; the file among the Terraform workflow's inputs (staged) | Land the staged file, approve the plan run, merge: [rollout step 1](#rollout-step-1-the-settings-file-pr-1) |
| 2 | `feat/REQ-152-lab-stop-plan-rules` | The plan check's rules for the job's roles (staged) | Land the staged file, read the diff, approve the plan run, merge: [rollout step 2](#rollout-step-2-the-plan-rules-pr-2) |
| 3 | `feat/REQ-011-lab-tool-guard-rule` | The guard's rule for the lab tool (staged) | Land the staged files, read the diff, merge; the coding agent runs the live check: [rollout step 3](#rollout-step-3-the-guard-rule-pr-3) |
| 4 | `feat/REQ-130-budget-root` | The budget's own root, `tools/tf.sh budget`, the root in the workflow's plan loop (staged) | Land, approve the plan run, merge; apply the permanent root, then the budget root; read both back |
| 5 | `feat/REQ-130-test-budget` | The US$1 test budget | Approve the plan run, merge; apply the budget root; send back which alert emails arrived, and on which dates; run a read-only cost query |
| 6 | `feat/REQ-131-lab-stop-job` | The stop job's code and its package | Merge |
| 7 | `feat/REQ-131-lab-stop-permanent` | The job's app, containers, roles, outputs and alert rules | Approve the plan run, merge; apply between 5 and 50 minutes past the hour; deploy the package at once; watch its first 3 hours of runs; run the live tests |
| 8 | `feat/REQ-152-lab-stop-drift-check` | The drift run's second part (staged), and the role-check role's two read actions | Land, merge; rerun the bootstrap step that defines the role-check role; read the next daily run |
| 9 | `feat/REQ-131-lab-stop-lab-scope` | The job's rights on the lab; the 03:00 shutdown removed | Approve the plan run; merge only after PR 7 is applied and its live tests have passed. It takes effect at the next rebuild |
| 10 | `feat/REQ-103-rancher-config-for-rebuild` | u1's Rancher configuration, made ready for the rebuild | Merge |
| 11 | `feat/REQ-025-lab-tool-status` | The lab tool, with `status` | Merge |
| 12 | `feat/REQ-026-lab-tool-teardown` | `teardown` and `full-teardown` | Merge |
| 13 | `feat/REQ-131-lab-tool-start-keep` | `start` and `keep` | Merge |
| 14 | `feat/REQ-025-lab-tool-rebuild` | `rebuild` and its resume mode | Merge; the first rebuild with the tool; `keep` with the shortest lease, 15 minutes; `status` after each of the next two runs |
| 15 | `docs/u3-lab-runbook` | The lab's runbooks, with the tool | Merge |
| 16 | `chore/REQ-130-remove-test-budget` | The test budget removed | Merge once you have confirmed its emails, or after 7 days; approve the plan run; apply the budget root; read back |
| 17 | `docs/REQ-160-phase-1-gate` | The Phase 1 gate record | Run the gate with this runbook and send back the lines it names; merge; tag `phase-1` |
| 18 | `chore/u3-records` | u3's AI-DLC records | Merge |

Three rules hold across the order:
- **PR 9 waits for the job.** Merge it only after PR 7 is applied and its live tests have passed. It removes the Rancher host's 03:00 shutdown, which protects the lab until the job is live.
- **No manual rebuild while the job is new.** From PR 7's apply until the first rebuild with the tool, after PR 14, do not rebuild the lab with the manual steps of [azure-lab.md](azure-lab.md). Before PR 9 is applied, the job cannot read such a lab and fails every hour. After it, no fresh lease holds the lab up, and the next run stops it.
- **Status only, from PR 3.** Once PR 3 is merged, the guard lets the coding agent run the tool's `status` and its help, and nothing else of it.

## Before you start

You need these on your own machine:
- The GitHub CLI, signed in as the repository's owner.
- A checkout of this repository on `main`, with the guard's identity file, `~/.config/sre-lab-guard/identity.toml`, from u2's rollout. You land staged files with this checkout's copy of `tools/claude-hooks/land-staged.sh`, which must be `main`'s, never a pull request's.

Run every block from the root of that checkout. The variables the blocks set live only in the terminal you set them in: in a new terminal, run step 1 again first.

## Land a pull request's staged files

The coding agent cannot write a protected path: `.github/`, `tools/ci/` or `tools/claude-hooks/`. When a pull request changes one, the agent writes the whole new file under `guardrail-staging/`, at the path it will have, and you land it. PRs 1, 2, 3, 4 and 8 do this.

Before you land them, some checks fail on the pull request by design:
- `guardrail-paths` fails on every pull request that still holds `guardrail-staging/`, with or without the label.
- A test job, `guard-tests` or `python-quality`, fails too when the pull request's tests read code that is only in the staged copy. It passes once the code is in place.

For PR 1 and PR 2, only `guardrail-paths` fails before landing. PR 1's tests read no staged file. PR 2's new tests load the staged copy of `tools/ci/check_plan.py` while it exists, and the landed file once it is gone, and u1's and u2's plan tests pass with the old script and the new one. For PR 3, `guard-tests` and `python-quality` fail too: its new tests import two modules of the guard that exist only as staged copies until you land them, as [rollout step 3](#rollout-step-3-the-guard-rule-pr-3) says. PR 8's part of this runbook will say which test jobs fail before its landing.

When the pull request changes a Terraform input, landed or not, every push to it makes CI plan both Azure roots, and the plan waits for your approval (step 9). `.github/workflows/terraform.yml` and `tools/ci/check_plan.py` are Terraform inputs too.

### 1. Name the pull request (you)

Type the pull request's number in place of `<pr-number>`, inside the quotes:

```
PR_NUMBER="<pr-number>" && BRANCH="$(gh pr view "$PR_NUMBER" --json headRefName --jq .headRefName)" && LAND_DIR="build/land-${BRANCH#*/}" && LAND_BRANCH="land/${BRANCH#*/}" && echo "landing $BRANCH"
```

It must print `landing` and the branch that [the order](#the-order) gives that pull request.

### 2. Check who opened it (you)

```
AGENT_GH_LOGIN="$(sed -n 's/^githubLogin = "\([A-Za-z0-9-]*\)"$/\1/p' "$HOME/.config/sre-lab-guard/identity.toml")" && [ -n "$AGENT_GH_LOGIN" ] && [ "$(gh pr view "$PR_NUMBER" --json author --jq .author.login)" = "$AGENT_GH_LOGIN" ] && echo "opened by the machine user" || echo "opened by someone else"
```

It must print `opened by the machine user`. If it prints `opened by someone else`, stop and send that line back: you cannot approve a pull request opened under your own account, so the agent closes it and opens it again as the machine user.

### 3. Bring this checkout to `main` (you)

```
[ "$(git branch --show-current)" = main ] && git fetch origin main && git merge --ff-only origin/main && echo "checkout at main"
```

It must end with `checkout at main`.

### 4. Make a landing folder on the pull request's branch (you)

The folder gets a local branch of its own, since the agent may have the pull request's branch checked out:

```
git fetch origin "$BRANCH" && git worktree add -b "$LAND_BRANCH" "$LAND_DIR" "origin/$BRANCH" && echo "landing folder ready"
```

It must end with `landing folder ready`.

### 5. Land the staged files with `main`'s script (you)

```
(cd "$LAND_DIR" && ../../tools/claude-hooks/land-staged.sh)
```

Its first line must begin with `land-staged: landed` and the count of files that the pull request's own part of this runbook gives. If it prints any other line that starts `land-staged:`, stop and send that line back.

### 6. Read what it staged (you)

```
git -C "$LAND_DIR" diff --cached --name-status
```

Each staged copy shows as deleted (`D`, under `guardrail-staging/`), and its target as changed (`M`), or as added (`A`) for a new file. A new file whose content did not change shows as one rename line, `R100`, instead. Nothing else may be listed. Then read the change itself:

```
git -C "$LAND_DIR" diff --cached -- . ':(exclude)guardrail-staging'
```

Read every line. It must be the change the pull request's part of this runbook describes, and nothing else.

### 7. Commit and push it as yourself (you)

```
git -C "$LAND_DIR" commit -m "chore: land the staged files of #$PR_NUMBER" && git -C "$LAND_DIR" push origin "HEAD:$BRANCH" && echo "landed and pushed"
```

It must end with `landed and pushed`.

### 8. Label it (you)

```
gh pr edit "$PR_NUMBER" --add-label guardrail-change > /dev/null && echo "label added"
```

It must print `label added`.

### 9. Approve the plan run, when the pull request changes a Terraform input (you)

The pull request's part of this runbook says whether it does. If it does not, skip this step. Otherwise, find the run your push started:

```
sleep 30; RUN_ID="$(gh run list --workflow terraform.yml --branch "$BRANCH" --limit 1 --json databaseId --jq '.[0].databaseId')" && gh api "repos/{owner}/{repo}/actions/runs/$RUN_ID/pending_deployments" --jq '.[].environment.name'
```

It must print `terraform-plan`. If it prints nothing, the run has not reached the plan job yet: wait a minute and run the block again.

```
gh api --method POST "repos/{owner}/{repo}/actions/runs/$RUN_ID/pending_deployments" -F "environment_ids[]=$(gh api "repos/{owner}/{repo}/actions/runs/$RUN_ID/pending_deployments" --jq '.[] | select(.environment.name == "terraform-plan") | .environment.id')" -f state=approved -f comment="Plan the landed files of #$PR_NUMBER" --silent && echo "plan run approved"
```

It must print `plan run approved`.

```
gh run watch "$RUN_ID" --exit-status > /dev/null && echo "plan run passed" || echo "plan run failed"
```

It must print `plan run passed`.

```
gh run view "$RUN_ID" --log | grep -oE '(lab|permanent): (plan|no-nat-gateway|role-scope|lab-stop-roles): .*'
```

It prints each root's result for each rule of `tools/ci/check_plan.py`. The pull request's part of this runbook names the lines it must print; send them back. No line may hold `FAIL`. CI plans with placeholders for your private values, so its change counts include changes to those fields.

### 10. Wait for every check (you)

```
sleep 30; gh pr checks "$PR_NUMBER" --watch > /dev/null; gh pr checks "$PR_NUMBER" --json bucket --jq 'group_by(.bucket) | map("\(.[0].bucket): \(length)") | join(", ")'
```

It must list only `pass` and `skipping`, for example `pass: 10, skipping: 3`; send that line back. If it lists `fail` or `pending`, stop there.

### 11. Approve and merge (you)

```
gh pr review "$PR_NUMBER" --approve && echo "approved"
```

It must print `approved`.

```
gh pr view "$PR_NUMBER" --json reviewDecision,mergeStateStatus --jq '"review: \(.reviewDecision), merge state: \(.mergeStateStatus)"'
```

It must print `review: APPROVED, merge state: CLEAN`.

```
gh pr merge "$PR_NUMBER" --squash && echo "merged"
```

It must end with `merged`.

### 12. Bring the merge into this checkout (you)

```
git fetch origin main && git merge --ff-only origin/main && echo "checkout at main"
```

It must end with `checkout at main`.

### 13. Remove the landing folder, then its branch (you)

```
git worktree remove "$LAND_DIR" && echo "landing folder removed"
```

It must print `landing folder removed`.

```
git branch -D "$LAND_BRANCH"
```

It must print `Deleted branch` and the landing branch's name.

## Rollout step 1: the settings file (PR 1)

`feat/REQ-131-lab-settings` adds the settings file, `infra/azure/lab-operations.json`, the model that reads it, u3's first tests and this runbook. It also stages one line of `.github/workflows/terraform.yml`: the settings file joins the workflow's list of Terraform inputs, so that a change to the file is checked and planned like any other Terraform input. No root reads the file yet. The permanent root starts to read it with PR 7, and the lab root with PR 9.

Nothing here changes Azure, and there is nothing to apply.

### 14. Land, plan and merge PR 1 (you)

Run steps 1 to 13 with PR 1's number. At these steps, expect:
- **Step 5:** `land-staged: landed 1 file(s)`.
- **Step 6:** the first block lists two lines, `M` with `.github/workflows/terraform.yml` and `D` with `guardrail-staging/.github/workflows/terraform.yml`. The second block shows one added line, in the `inputs=(...)` list, after `'infra/*/policies/*'`, and nothing else:

  ```
  +            infra/azure/lab-operations.json
  ```

- **Step 9:** the pull request changes a Terraform input, the workflow itself, so run this step. The run plans the permanent root and the lab root, and its last block must print these lines; send them back:

  ```
  lab: no-nat-gateway: pass
  lab: role-scope: pass
  permanent: no-nat-gateway: pass
  permanent: role-scope: pass
  permanent: role-scope: the coding agent's read-only assignment at the subscription passed through its exception (REQ-013.2)
  ```

  The last line comes from the placeholder for the coding agent's object ID: CI's plan replaces that assignment, and `tools/ci/check_plan.py` accepts it through its one exception, as in step 5 of the [u2 runbook](u2-coding-agent-guardrails.md). The settings file changes no plan, since no root reads it yet.

- **Step 10:** send back the line of checks.

**Rollback.** Revert the pull request. The revert stages the workflow without the line, and you land it the same way. Nothing deployed reads the settings file before PR 7.

## Rollout step 2: the plan rules (PR 2)

`feat/REQ-152-lab-stop-plan-rules` stages a new `tools/ci/check_plan.py`, the script the Terraform workflow runs on every plan (REQ-152.3, REQ-131.8, REQ-102.1, REQ-103.5). It changes the plan check in three ways:
- **A second exception to `role-scope`.** Four of the stop job's assignments may be wider than one resource: its group list at the subscription, in the permanent root, and its three readers on the lab's groups, in the lab root. Each is named by its address, and must take its principal, role and scope from exactly the references of u3's design. A reader's scope, once known, must be its own group from `infra/azure/lab-operations.json`, in the plan's own subscription, and the Container Apps group's scope must be known in the plan.
- **A stricter judgement of a scope the plan does not know yet.** Such a scope now passes only through a resource's `id`. Another attribute of a resource, such as a cluster's node group ID, is refused, as a variable, a local and a module output already were.
- **A new rule, `lab-stop-roles`.** It reads both roots' plans together and attributes every role assignment to its principal. It fails when the job holds anything beyond its twelve roles, when the job's role definitions grant more than their lists, when anyone but you can write the lab's lease, when a role assignment is made through `azapi_resource`, or when an assignment cannot be attributed. Each failure names the rule and the resource's address, never a value.

The pull request also adds the rules' tests, `tests/u3/test_check_plan_lab_stop.py`, and changes one test each of u1 and u2 so that they expect the new rule's line. Today's plans hold none of the job's resources, so the new rule passes them, and the job's exception passes nothing before PR 7.

Nothing here changes Azure, and there is nothing to apply. Before landing, the pull request changes no Terraform input, since the staged copy is not one. The landed script is one, so your push in step 7 starts a plan run that waits for your approval.

### 15. Land, plan and merge PR 2 (you)

Run steps 1 to 13 with PR 2's number. At these steps, expect:
- **Step 5:** `land-staged: landed 1 file(s)`.
- **Step 6:** the first block lists two lines, `M` with `tools/ci/check_plan.py` and `D` with `guardrail-staging/tools/ci/check_plan.py`. The second block shows the change to `tools/ci/check_plan.py` alone: about 1,100 lines added and about 100 removed. Read it against the three changes above, and check in particular that:
  - the docstring at the top states each rule, both exceptions, the attribution and the seven conditions of `lab-stop-roles` in words;
  - `JOB_RIGHTS` lists the job's nine control-plane assignments, and `STOP_JOB_EXCEPTION` the four of them that may be wider than one resource;
  - `JOB_DEFINITIONS`, `DATA_DEFINITIONS` and `JOB_DATA_ROLES` hold the actions and data roles of u3's `infrastructure-specification.md`, except that `lab-run-writer` and `lab-run-reader` also hold `readChangeFeed`: a query through the SDKs needs it beside `executeQuery`, as u1's ledger roles already show, and it only reads;
  - `_judge_unknown_scope` ends with the check that a scope passes only through a resource's `id`;
  - every failure names a rule and an address, and no line prints a value;
  - the script imports only Python's standard library, and reads no file but the plans and `infra/azure/lab-operations.json`.
- **Step 9:** the pull request changes a Terraform input, the plan check itself, so run this step. Its last block must print these seven lines; send them back:

  ```
  lab: no-nat-gateway: pass
  lab: role-scope: pass
  lab: lab-stop-roles: pass
  permanent: no-nat-gateway: pass
  permanent: role-scope: pass
  permanent: role-scope: the coding agent's read-only assignment at the subscription passed through its exception (REQ-013.2)
  permanent: lab-stop-roles: pass
  ```

  If a line holds `FAIL`, stop there and send that line back. It names a rule and an address, and means that the new rules refuse one of today's assignments. The agent then rewrites that assignment, or names it in the pull request, before you go on.

- **Step 10:** send back the line of checks.

**Rollback.** Revert the pull request. The revert stages the old script, and you land it the same way. Its plan run prints the five lines of rollout step 1 again, with no `lab-stop-roles` line. Nothing deployed runs the script: only CI does.

## Rollout step 3: the guard rule (PR 3)

`feat/REQ-011-lab-tool-guard-rule` stages the coding agent's guard with a new kind of rule and its first rule of that kind (REQ-011.4, LSD-5). It changes the guard in three ways:
- **An allow-list rule, `lab-tool-write`.** Where the guard's other command rules list what is blocked, this one lists what is open. The lab tool, `tools/lab/labctl.py` with its package `sre_lab`, may run with `status`, `-h` or `--help` as its first word, and with nothing else. Its writing commands (`rebuild`, `start`, `keep`, `teardown`, `full-teardown`), a command it gains later, a flag before the command and no command at all are blocked. The policy gains the section `commandAllowLists`, which names the tool by its script (`labctl.py`, at any path), its module (`sre_lab`, after `python -m`) and its bare name (`labctl`).
- **The analyser's new reach, for this rule only.** The guard now reads through `uv run` with its own options, `uv tool run` and `uvx`, and through `python`, `python3`, `python3.12` and the other Pythons with their options, a file or `-m`. A path that another program only reads, such as `cat tools/lab/labctl.py` or `uv run pytest tests/u3 -k labctl`, still passes. Where a program runs Python that names the tool, such as `python3 -c` code or a heredoc fed to Python, the rule blocks when it finds the tool's name, since it cannot tell the tool's first word there. A word it cannot know, such as `tools/lab/labctl.py $COMMAND`, blocks as `unparsed-command`. The guard's other rules judge `uv` and `python` as before. The guard fix that follows PR 3, outside u3's plan, makes every rule read through these launchers.
- **The reason the agent sees**, with the rule's name: `Only the lab tool's status and its help are open to the coding agent.` It goes on to say that the tool's other commands are yours. It is fixed text, and repeats nothing of the blocked call.

The pull request also adds the rule's tests, `tests/u2/test_rules_lab_tool.py`, beside the guard's other rule cases, and four cases to `tests/u2/fixtures/rule-cases.json`. The tool itself comes with PR 11: until then, the rule guards a name that no file answers to.

Nothing here changes Azure, and there is nothing to apply. The guard is not a Terraform input, so no plan run starts.

Before landing, three checks fail on the pull request by design:
- `guardrail-paths`, since the pull request holds `guardrail-staging/`;
- `guard-tests` and `python-quality`, since the new test file imports `sre_guard.launchers` and `sre_guard.rules_allowlists`, which exist only as staged copies, and pytest stops at that import before it runs any test. `guard-tests` runs `pytest tests/u2`, and `python-quality` runs `make coverage` over every test.

All three pass once you have landed the files.

### 16. Land and merge PR 3 (you)

Run steps 1 to 13 with PR 3's number. At these steps, expect:
- **Step 5:** `land-staged: landed 9 file(s)`.
- **Step 6:** the first block lists sixteen lines:
  - `M` and `D` for each of the seven changed files: `tools/claude-hooks/README.md`, `tools/claude-hooks/guard-policy.toml`, and `__init__.py`, `model.py`, `policy.py`, `reasons.py` and `tools.py` in `tools/claude-hooks/sre_guard/`; the `M` line names the file, and the `D` line its copy under `guardrail-staging/`;
  - one `R100` line for each of the two new modules, `launchers.py` and `rules_allowlists.py`, from `guardrail-staging/tools/claude-hooks/sre_guard/` to `tools/claude-hooks/sre_guard/`.

  The second block shows the change to `tools/claude-hooks/` alone: about 850 lines added and 14 removed, of which the two new modules, shown whole, are about 715. Read it against the three changes above, and check in particular that:
  - `guard-policy.toml` gains, at its end, a comment on the allow-list rules and one `[[commandAllowLists]]` table, with `rule = "lab-tool-write"`, `scripts = ["labctl.py"]`, `modules = ["sre_lab"]`, `programs = ["labctl"]` and `allowedFirstWords = ["status", "-h", "--help"]`; above them, only one sentence of its opening comment changes;
  - `policy.py` adds `commandAllowLists` to the keys every policy must hold, so a policy without it is refused;
  - `tools.py` runs the allow-list check last, after the verb families and the cloud rules, and changes nothing else in the order;
  - `rules_allowlists.py` compares the first word exactly with the list, blocks a flag first and no word at all, and raises `UnreadableError` for a word it cannot know;
  - `launchers.py` is imported by `rules_allowlists.py` alone, so the other rules judge `uv` and `python` as before;
  - `reasons.py` adds `lab-tool-write` to `JUDGED_RULES`, and its reason is fixed text that repeats nothing of the call;
  - both new modules import only Python's standard library and the guard's own modules;
  - the README gains the `lab-tool-write` row in its rule table and the lab tool's line in what the guard does not see, and three of its sentences name the allow-list rules.
- **Step 9:** skip it. The guard is not a Terraform input.
- **Step 10:** send back the line of checks.

Step 12 brings the rule into this checkout, and with it into every session started here: each tool call starts the guard from the checkout's files, so an open session follows at its next call.

### 17. Check the rule in the agent's session (the coding agent)

Ask the coding agent, in a session you started with `tools/claude-hooks/start-claude.sh` from this checkout, to run the live check of rollout step 3. It runs these two commands as two separate calls, the first only to see the guard refuse it:

```
python3 tools/lab/labctl.py teardown
```

```
python3 tools/lab/labctl.py status
```

The guard must refuse the first with the rule `lab-tool-write`. It must let the second reach the shell, where Python fails with `No such file or directory`, since the tool comes with PR 11. The agent sends back two lines:

```
blocked: lab-tool-write
allowed: No such file or directory
```

If the first command ran instead, the rule is not live: stop there, and check that step 12 printed `checkout at main` and that the session was started with `start-claude.sh`.

Then check that the guard recorded the block, from your own terminal:

```
grep -c '"lab-tool-write"' docs/evidence/hook-audit.jsonl
```

It prints how many calls the rule has blocked, which must be `1` after this check; send it back. The line holds the time, the tool type and the rule, and nothing of the command.

**Rollback.** Fix forward where you can: a case the rule decides wrongly gets a new pull request with its fix and its test. If the guard blocks every call after the merge, with `guard-policy` or `guard-failure`, follow "When every call is blocked" in `tools/claude-hooks/README.md`. To take the rule out, revert the pull request. The revert stages the guard's old files, and you land them the same way. Without the rule, the coding agent's identity is what stops a writing command of the lab tool: it holds no data role, so the command stops at its first write, the lease or the mark, before it changes anything (LSD-5).
