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
| 4 | `feat/REQ-130-budget-root` | The budget's own root, `tools/tf.sh budget`, the root in the workflow's plan loop (staged) | Land, approve the plan run, merge; apply the permanent root, then the budget root; read both back: [rollout step 4](#rollout-step-4-the-budgets-own-root-pr-4) |
| 5 | `feat/REQ-130-test-budget` | The US$1 test budget; the budget root's `import` block removed | Approve the plan run, merge; apply the budget root; send back which alert emails arrived, and on which dates; run a read-only cost query: [rollout step 5](#rollout-step-5-the-test-budget-pr-5) |
| 6 | `feat/REQ-131-lab-stop-job` | The stop job's code and its package | Merge |
| 7 | `feat/REQ-131-lab-stop-permanent` | The job's app, containers, roles, outputs and alert rules | Approve the plan run, merge; apply between 5 and 50 minutes past the hour; deploy the package at once; watch its first 3 hours of runs; run the live tests: [rollout step 6](#rollout-step-6-the-jobs-permanent-resources-pr-7) |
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

When the pull request changes a Terraform input, landed or not, every push to it makes CI plan the Azure roots, and the plan waits for your approval (step 9). `.github/workflows/terraform.yml` and `tools/ci/check_plan.py` are Terraform inputs too.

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
gh run view "$RUN_ID" --log | grep -oE '(budget|lab|permanent): (plan|no-nat-gateway|role-scope|lab-stop-roles): .*'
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

## Rollout step 4: the budget's own root (PR 4)

`feat/REQ-130-budget-root` moves REQ-130's US$200 budget out of the permanent root into a root of its own, `infra/azure/budget`. No command of the lab tool plans that root, so no teardown can delete the budget, the full teardown included (BR6.1, REQ-026.2). The pull request changes four things:
- **A third root, `infra/azure/budget`.** It holds the budget, moved unchanged: the same address, name, amount, start date and four alerts. Its state is a third file, `budget.tfstate`, beside the other two. It pins the same Terraform and `azurerm` versions as the permanent root, and its lock file holds the same hashes. Its `import` block takes the budget over by an ID built from the subscription's data source, so no ID is written in Git. PR 5 removes that block once you have applied it.
- **The permanent root lets go of it.** Its `budget.tf` keeps only a `removed` block with `destroy = false`: Terraform forgets the budget and leaves it in Azure. The two budget variables leave the permanent root. `operator_email` stays there, for `ag-ops` and the gateway.
- **`tools/tf.sh budget`.** The script takes the third root, and each root now gets only the private values it declares: the budget root gets your email address alone, and only the lab root gets the state account's name. `init` still passes the state account to every root.
- **The workflow plans three roots** (staged). The plan loop of `.github/workflows/terraform.yml` gains `infra/azure/budget`, and its comments name the three roots, the settings file among the inputs, and today's rules of the plan check. No job and no required check is renamed.

The pull request also adds three test files: `tests/u3/test_budget_root_wiring.py`, `tests/u3/test_tf_sh.py`, and `tests/u3/test_check_plan_budget_move.py`, which shows how the plan check reads the move. `tools/ci/check_plan.py` does not change.

**Why the order matters.** You apply the permanent root first, then the budget root. In between, the budget is in Azure and in no state, so no Terraform command can delete it. The other order would leave it in both states for a while, and a destroy of the permanent root in that gap would delete it. Neither root's plan destroys it: the forget and the import are their only changes, and the import comes with an update that changes nothing in Azure, as step 21 explains.

**Neither move shows in a count.** Terraform's summary counts what it adds, changes and destroys, and so does the plan check's count line. A forget is in none of these counts: the permanent root's plan lists the budget, then prints `Plan: 0 to add, 0 to change, 0 to destroy.` Terraform's summary counts an import on its own, as `1 to import`; the plan check's count line does not show it.

Before landing, only `guardrail-paths` fails: the new tests read no staged file. Steps 19 to 22 also need the Azure CLI, signed in as yourself with `az login`, and Terraform 1.17.1, as in [azure-lab.md](azure-lab.md).

### 18. Land, plan and merge PR 4 (you)

Run steps 1 to 13 with PR 4's number, and run step 19 between steps 8 and 9. At these steps, expect:
- **Step 5:** `land-staged: landed 1 file(s)`.
- **Step 6:** the first block lists two lines, `M` with `.github/workflows/terraform.yml` and `D` with `guardrail-staging/.github/workflows/terraform.yml`. The second block shows the change to the workflow alone: 19 lines added and 13 removed. Read every line, and check in particular that:
  - the plan loop reads `for dir in infra/azure/permanent infra/azure/lab infra/azure/budget; do`, and the notice after it names the three roots;
  - the step that runs the plan check is now named `Change counts and guard rules (BR8.1, REQ-102.1, REQ-152.3, REQ-131.8)`, and its script does not change;
  - no job's `name:` changes: `terraform-fmt-validate`, `terraform-plan-azure` and `terraform-plan` stay as they are;
  - the `inputs=(...)` list and the `TF_VAR_` placeholders do not change: the budget root needs only `operator_email`, which has its placeholder already;
  - every other changed line is a comment.
- **Step 9:** run step 19 first. The pull request changes Terraform inputs, so run this step. Its last block must print these ten lines; send them back:

  ```
  budget: no-nat-gateway: pass
  budget: role-scope: pass
  budget: lab-stop-roles: pass
  lab: no-nat-gateway: pass
  lab: role-scope: pass
  lab: lab-stop-roles: pass
  permanent: no-nat-gateway: pass
  permanent: role-scope: pass
  permanent: role-scope: the coding agent's read-only assignment at the subscription passed through its exception (REQ-013.2)
  permanent: lab-stop-roles: pass
  ```

  Then read the count lines:

  ```
  gh run view "$RUN_ID" --log | grep -oE '(budget|lab|permanent): [0-9]+ to add, [0-9]+ to change, [0-9]+ to destroy\.'
  ```

  It prints one line for each root, in this form, where `<n>` stands for a count:

  ```
  budget: 0 to add, 1 to change, 0 to destroy.
  lab: <n> to add, <n> to change, <n> to destroy.
  permanent: <n> to add, <n> to change, <n> to destroy.
  ```

  Send back the `budget:` line. Its one change is the imported budget's update, which has two causes, and either alone makes it a change: CI's placeholder for your email address, and the sensitivity of the alerts that step 21 explains. The import itself is in no count. The `permanent:` line does not show the forget, and the budget is no longer among its changes. If the `budget:` line shows anything to add or to destroy, stop there and send it back.
- **Step 10:** send back the line of checks.

Step 13 removes the landing folder, and with it the `.terraform/` folder that step 19 makes in the landing folder's budget root.

### 19. Give the budget root its state file, before step 9 (you)

The CI plan identity is read-only, so it cannot create the budget root's first, empty state file, and its plan of the budget root fails without one, as step 4 of [azure-lab.md](azure-lab.md) says for the other two roots. You create it from the landing folder, with the pull request's `tools/tf.sh`, since `main`'s does not know the budget root yet. Read that script's change first:

```
git -C "$LAND_DIR" diff origin/main HEAD -- tools/tf.sh
```

Read every line. It must be the `tools/tf.sh budget` change above and nothing else: the usage line and the error name `budget`; a list of variables for each root; `takes` decides which of the store's keys a root gets; the state account's name is exported only where the root takes it. The five `az` calls and the two ways of running `terraform` do not change.

```
"$LAND_DIR/tools/tf.sh" budget init -lockfile=readonly
```

It must print `Terraform has been successfully initialized!`. It creates `budget.tfstate`, empty, in the state container, and changes nothing else: the budget is imported only when you apply, in step 21.

### 20. Let the permanent root forget the budget (you)

After step 13, this checkout is at `main`, with PR 4 merged. Plan the permanent root into a saved plan:

```
tools/tf.sh permanent plan -out=permanent.tfplan
```

Its summary, the line that begins with `Plan:`, must be this one; send it back:

```
Plan: 0 to add, 0 to change, 0 to destroy.
```

Above it, the plan lists one resource, `azurerm_consumption_budget_subscription.lab`, which `will no longer be managed by Terraform, but will not be destroyed`, with the note `(destroy = false is set in the configuration)`. Below it come where the plan was saved, and a warning: `Some objects will no longer be managed by Terraform`. If the plan lists any other resource, or its summary differs, stop there: do not apply, remove the saved plan with the block after next, and send back the summary.

```
tools/tf.sh permanent apply permanent.tfplan
```

It must print `Apply complete! Resources: 0 added, 0 changed, 0 destroyed.`, before the root's outputs; send that line back. The budget is now in Azure and in no state.

```
rm infra/azure/permanent/permanent.tfplan
```

### 21. Import the budget into its own root (you)

You ran this step on 2026-12-28. Its expected lines below are the ones it printed then; the first version of this step expected no change, and [why the import shows one change](#why-the-import-shows-one-change) says why there is one. PR 5 removes the `import` block, so the step cannot run again as it stands.

```
tools/tf.sh budget init -lockfile=readonly
```

It must print `Terraform has been successfully initialized!`. Its state is the file step 19 made, still empty.

```
tools/tf.sh budget plan -out=budget.tfplan
```

Its summary, the line that begins with `Plan:`, must be this one; send it back:

```
Plan: 1 to import, 0 to add, 1 to change, 0 to destroy.
```

Above it, the plan lists `azurerm_consumption_budget_subscription.lab`, which `will be updated in-place`. The line under that one says it is `imported from` the budget's ID, which holds the subscription's ID: do not copy it. Its name, amount, time grain and time period show unchanged. Each of its four `notification` blocks shows `~` with two notes and no contents: `Warning: this block will be marked as sensitive and will not display in UI output after applying this change.` and `At least one attribute in this block is (or was) sensitive, so its contents will not be displayed.` That is the one change, and it changes nothing in Azure. If the summary shows anything to add or to destroy, or the plan changes anything but the four `notification` blocks, stop there: do not apply, remove the saved plan with its block below, and send back the summary.

Check that neither the saved plan nor the providers that `init` downloaded can reach Git:

```
git status --short -- infra/azure
```

It must print nothing: `.gitignore` ignores `*.tfplan` and `.terraform/`.

```
tools/tf.sh budget apply budget.tfplan
```

It must print `Apply complete! Resources: 1 imported, 0 added, 1 changed, 0 destroyed.`; send that line back.

```
rm infra/azure/budget/budget.tfplan
```

#### Why the import shows one change

On 2026-12-28 the plan printed `1 to change` and the apply `1 changed`, beside the import. We checked why against Terraform's source at tag `v1.17.1`:
- **An imported budget carries no sensitivity.** After the import, Terraform reads the budget from Azure and marks it only with the marks of the state before it, which has none, and with the attributes the provider's schema calls sensitive (`internal/terraform/node_resource_abstract_instance.go`, lines 820 to 828: "New marks may appear when the prior state was from an import operation"). `azurerm` 5.15.0 calls no attribute of a budget sensitive.
- **The configuration does.** Each alert's `contact_emails` comes from `operator_email`, a sensitive variable. `notification` is a set (`internal/services/consumption/helpers/consumption_budget_base.go` in `azurerm` at `v5.15.0`, line 173), and a mark inside a set marks the whole set.
- **A change of sensitivity alone is an update.** Where the planned value equals the one before it but its marks differ, Terraform plans an update (`node_resource_abstract_instance.go`, lines 1366 to 1377: "If we plan to change the sensitivity on some portion of the value, this is an Update action even when the values are otherwise equal"). The plan prints each such block with the two notes above (`internal/command/jsonformat/structured/sensitive.go`, lines 78 to 88, and `internal/command/jsonformat/computed/renderers/sensitive_block.go`, lines 30 and 45).
- **The apply sends it to no one.** An update whose values are equal and whose marks alone differ is not sent to the provider: Terraform writes the marks into the state and does not call Azure (`node_resource_abstract_instance.go`, lines 2687 to 2691: "we should not communicate with the provider"). The budget in Azure did not change.

The state now records the marks, so the next plan shows no change. The same cause adds to CI's count in step 18.

### 22. Read both roots back (you)

```
tools/tf.sh budget plan
```

It must print `No changes. Your infrastructure matches the configuration.`; send that line back. It did on 2026-12-28. The `import` block stays in the root until PR 5, and Terraform skips it now that the budget is in the root's state.

```
tools/tf.sh permanent plan
```

It must print the same line: the `removed` block finds nothing left to forget.

This is a read:

```
az consumption budget list --query "[].name" --output tsv --only-show-errors
```

It must print `budget-sre-lab`, and no other line until PR 5 adds the test budget; send it back. It did on 2026-12-28.

**If something fails.**
- **The permanent root's plan or apply**, in step 20: nothing has moved yet, and the budget is still in the permanent root's state. Stop, and send back the summary, or the line that begins with `Error:` with any ID in it replaced by `<id>`.
- **The budget root's plan or apply**, in step 21, after the permanent root's apply: the budget stays in Azure, unmanaged, and nothing deletes it: no root holds it, and no teardown touches it. Its alerts still reach you, since they live in Azure, not in Terraform. Fix forward in the budget root: send back the line that begins with `Error:`, with any ID in it replaced by `<id>`; the coding agent opens a pull request that fixes the budget root, and you run step 21 again once it is merged.
- A saved plan you did not apply goes with its own `rm` block above. Terraform refuses to apply a saved plan once the state it was made from has changed.

**Rollback.**
- **Before step 20's apply:** revert the pull request. The revert stages the workflow's old file, and you land it the same way. The empty `budget.tfstate` from step 19 can stay: nothing reads it once the budget root is gone.
- **After the moves:** a plain revert would give the permanent root back a budget it holds no state for: its plan would show the budget as a resource to create, and the apply would stop because the budget exists. Move the budget back instead, in a pull request of its own: a `removed` block with `destroy = false` in the budget root, and an `import` block in the permanent root, applied in that order (ADR-0028).

## Rollout step 5: the test budget (PR 5)

`feat/REQ-130-test-budget` adds the US$1 test budget, `budget-sre-lab-test`, which proves that the budget's emails reach you (W8, BR6.3). It changes two things in `infra/azure/budget/budget.tf`:
- **The test budget.** A second subscription budget, at US$1 a month, the same as the US$200 budget in everything but its name and amount: the same subscription, time grain, start date, four alerts and recipient, and the same end date left to Azure. The two take their alerts from one list in the root's `locals`, so they cannot drift apart. The US$200 budget keeps its address and every value, so the plan adds one budget and changes none. A budget has no charge (REQ-130.4). PR 16 removes the test budget.
- **The `import` block goes.** Step 21 applied it, and in a subscription with no budget it would fail every plan, since Terraform cannot import an object that does not exist. Without it, the budget root creates the budget in such a subscription. Where the budget exists in Azure but in no state, the apply stops: the provider checks first, and says the budget exists and must be imported. Nothing is overwritten.

The comments that named the `import` block now say that it was removed, and step 4 of [azure-lab.md](azure-lab.md) says that the budget root creates the budget in an empty subscription. The pull request also changes `tests/u3/test_budget_root_wiring.py`: it checks the test budget against the US$200 budget attribute by attribute, except for the name and the amount, and that no `import` block is left. It also adds one case to `tests/u3/test_check_plan_budget_move.py`: the plan check's lines for CI's plan of this pull request.

Nothing is staged, so of the landing steps you run only 1, 2, 3, 9, 10, 11 and 12. Step 1 names the pull request, step 2 checks that the machine user opened it, step 3 brings this checkout to `main`, step 9 approves its plan run, step 10 waits for its checks, step 11 approves and merges it, and step 12 brings the merge into this checkout. Steps 4 to 8 and 13 make, fill, label and remove a landing folder, which a pull request with nothing staged has no use for.

**Apply it in December 2026.** The test budget starts on 2026-12-01, as the US$200 budget does, and Azure accepts a start date in the past only within the budget's current period, the month here ([Budgets - Create Or Update](https://learn.microsoft.com/en-us/rest/api/consumption/budgets/create-or-update)). So step 24's apply must run by 31 December, UTC. Later, it fails, as "If something fails" below says.

Steps 24 to 27 need the Azure CLI, signed in as yourself with `az login`, and Terraform 1.17.1, as in [azure-lab.md](azure-lab.md).

### 23. Plan and merge PR 5 (you)

Run steps 1, 2, 3, 9, 10, 11 and 12 with PR 5's number. At these steps, expect:
- **Step 1:** `landing feat/REQ-130-test-budget`. The landing folder that the step names is never made.
- **Steps 2 and 3:** `opened by the machine user`, then `checkout at main`.
- **Step 9:** the pull request changes Terraform inputs, the budget root and a comment in the permanent root, so run this step. Its last block must print the ten lines of step 18; send them back:

  ```
  budget: no-nat-gateway: pass
  budget: role-scope: pass
  budget: lab-stop-roles: pass
  lab: no-nat-gateway: pass
  lab: role-scope: pass
  lab: lab-stop-roles: pass
  permanent: no-nat-gateway: pass
  permanent: role-scope: pass
  permanent: role-scope: the coding agent's read-only assignment at the subscription passed through its exception (REQ-013.2)
  permanent: lab-stop-roles: pass
  ```

  Then read the count lines:

  ```
  gh run view "$RUN_ID" --log | grep -oE '(budget|lab|permanent): [0-9]+ to add, [0-9]+ to change, [0-9]+ to destroy\.'
  ```

  It prints one line for each root, in this form, where `<n>` stands for a count:

  ```
  budget: 1 to add, 1 to change, 0 to destroy.
  lab: <n> to add, <n> to change, <n> to destroy.
  permanent: <n> to add, <n> to change, <n> to destroy.
  ```

  Send back the `budget:` line. The one to add is the test budget. The one change is the US$200 budget, whose alerts get CI's placeholder for your email address; the sensitivity of step 21 is in the state now, and adds nothing. If the `budget:` line shows anything to destroy, or more than one to add or to change, stop there and send it back.
- **Step 10:** send back the line of checks.

### 24. Add the test budget (you)

After step 12, this checkout must hold PR 5's merge:

```
[ "$(git branch --show-current)" = main ] && git log -1 --format=%s
```

It must print the pull request's title, ending with its number, `(#<pr-number>)`. If it prints nothing, this checkout is not on `main`: stop there.

Plan the budget root into a saved plan:

```
tools/tf.sh budget plan -out=budget.tfplan
```

Its summary, the line that begins with `Plan:`, must be this one; send it back:

```
Plan: 1 to add, 0 to change, 0 to destroy.
```

Above it, the plan lists one resource, `azurerm_consumption_budget_subscription.test`, which `will be created`, with `name = "budget-sre-lab-test"`, `amount = 1` and `time_grain = "Monthly"`, and its `notification` blocks, whose contents the plan hides, since they hold your address. Its `subscription_id` line holds the subscription's ID: do not copy it. `azurerm_consumption_budget_subscription.lab` is not listed. If the plan lists anything else, or its summary differs, stop there: do not apply, remove the saved plan with the block after next, and send back the summary.

Check that neither the saved plan nor anything else of the root can reach Git:

```
git status --short -- infra/azure
```

It must print nothing.

```
tools/tf.sh budget apply budget.tfplan
```

It must print `Apply complete! Resources: 1 added, 0 changed, 0 destroyed.`; send that line back, with the date.

```
rm infra/azure/budget/budget.tfplan
```

### 25. Read the budget root back (you)

```
tools/tf.sh budget plan
```

It must print `No changes. Your infrastructure matches the configuration.`; send that line back.

This is a read:

```
az consumption budget list --query "sort([].name)" --output tsv --only-show-errors
```

It must print two lines, `budget-sre-lab` and then `budget-sre-lab-test`; send them back.

### 26. Wait for the test budget's emails (you)

**When they come.** Microsoft's tutorial [Create and manage budgets](https://learn.microsoft.com/en-us/azure/cost-management-billing/costs/tutorial-acm-create-budgets) says that cost and usage data is typically available within 8 to 24 hours, that budgets are evaluated against it every 24 hours, and that an email is normally sent within an hour of the evaluation that finds a threshold met. [Understand Cost Management data](https://learn.microsoft.com/en-us/azure/cost-management-billing/costs/understand-cost-mgt-data) gives the 8 to 24 hours for Microsoft Customer Agreement and Enterprise Agreement subscriptions, and up to 72 hours for pay-as-you-go ones. So expect the first emails within about two days of step 24's apply, or within about four on a pay-as-you-go subscription.

This month's spend is likely over US$1 already, so the first evaluation may find every threshold met, and the emails may come together: at 50%, 80% and 100% of actual spend, and for the forecast. The budget starts again on 1 January, and its alerts fire again as January's spend passes US$0.50, US$0.80 and US$1. The emails come from `azure-noreply@microsoft.com`: look in your junk mail folder before you count one as missing.

**What to send back.** For each email that names `budget-sre-lab-test`, one line in this form, with the threshold it reports, whether of actual spend or of the forecast, and the date it arrived:

```
budget-sre-lab-test: <threshold>% <actual|forecast>, <date>
```

Send nothing else: not the email, a screenshot, an address or a link from it. An email that names `budget-sre-lab`, the US$200 budget, gets a line in the same form: it means the month's spend has reached that share of US$200.

**When the proof fails.** If no email that names `budget-sre-lab-test` has arrived within 7 days of step 24's apply, the proof fails (BR6.3). Send back this line, and the agent raises it with you before the Phase 1 gate:

```
no test budget email within 7 days
```

### 27. Ask whether the Claude charges count in the subscription's spend (you)

This is a read of the subscription's cost (BR6.4, REQ-130.6). It asks Azure's Cost Management query API ([Query - Usage](https://learn.microsoft.com/en-us/rest/api/cost-management/query/usage), api-version 2026-06-01) for the month's actual cost, grouped by service name and by publisher type. The API takes the question as a `POST`, and changes nothing. The block runs it through `az rest`, a command of the Azure CLI itself, so it needs no extension. It takes the subscription from `az account show` inside the block, and `--query "properties.rows"` prints only the rows, since the rest of the answer holds the subscription's ID. The block was written from that page and has not been run before.

Run it after the first emails, in a month in which the lab has called Claude:

```
az rest --method post --url "https://management.azure.com/subscriptions/$(az account show --query id --output tsv)/providers/Microsoft.CostManagement/query?api-version=2026-06-01" --body '{"type":"ActualCost","timeframe":"MonthToDate","dataset":{"granularity":"None","aggregation":{"totalCost":{"name":"PreTaxCost","function":"Sum"}},"grouping":[{"type":"Dimension","name":"ServiceName"},{"type":"Dimension","name":"PublisherType"}]}}' --query "properties.rows" --output tsv --only-show-errors
```

It prints one line for each service and publisher type, its fields separated by tabs: the month's cost, then the service name and the publisher type, then the currency. No line holds an ID or an address.

If it is January and nothing has called Claude since 1 January, the month so far cannot show Claude charges. Run this block instead, which asks the same of December:

```
az rest --method post --url "https://management.azure.com/subscriptions/$(az account show --query id --output tsv)/providers/Microsoft.CostManagement/query?api-version=2026-06-01" --body '{"type":"ActualCost","timeframe":"TheLastMonth","dataset":{"granularity":"None","aggregation":{"totalCost":{"name":"PreTaxCost","function":"Sum"}},"grouping":[{"type":"Dimension","name":"ServiceName"},{"type":"Dimension","name":"PublisherType"}]}}' --query "properties.rows" --output tsv --only-show-errors
```

**Which lines to send back.** Claude on Microsoft Foundry is billed through Azure Marketplace, in Claude consumption units, and Cost Management puts the charges on the Foundry resource ([Billing concepts for Microsoft Foundry](https://learn.microsoft.com/en-us/azure/foundry/concepts/billing-concepts), [Claude consumption units (CCU) billing](https://learn.microsoft.com/en-us/azure/foundry/foundry-models/concepts/claude-models-billing)). Neither page names the service name the charges carry. [Group and filter options](https://learn.microsoft.com/en-us/azure/cost-management-billing/costs/group-filter) says that Marketplace usage may show no service name, or an unassigned one, and that the publisher type is what identifies Marketplace charges. So the Claude charges are the lines whose publisher type is `Marketplace`. Send back each such line whole. If there is none, send back this line:

```
no Marketplace line
```

**What the answer means.** A subscription budget evaluates the same costs, Marketplace ones included: the tutorial above tells you to filter on the publisher type to evaluate first-party costs only, and neither budget here has a filter. So a `Marketplace` line means the budget counts the Claude charges. If the lab has called Claude in the month you asked about and no `Marketplace` line comes back, the Claude charges are not in the subscription's spend, and the budget does not count them. That gap goes back to NFR Requirements, with a budget at a scope that sees the charges as the proposal (BR6.4, REQ-130.6): tell the agent, and it is never accepted silently.

### What comes next

- **PR 6**, `feat/REQ-131-lab-stop-job`, the stop job's code and package, needs only its merge (#111).
- **PR 7**, `feat/REQ-131-lab-stop-permanent`, gives the job its app, roles and alert rules: [rollout step 6](#rollout-step-6-the-jobs-permanent-resources-pr-7). Steps 26 and 27 above wait for Azure's emails and for a month with Claude charges; PR 7 does not need their answers.
- **PR 16**, `chore/REQ-130-remove-test-budget`, removes the test budget once you have sent back its emails, or 7 days after step 24's apply, whichever comes first (BR6.3). Its part of this runbook applies the budget root and reads back that only `budget-sre-lab` is left.
- **The gate record**, PR 17, takes the budget proof: the lines you sent back in steps 23 to 27.

**If something fails.**
- **Step 24's plan** lists the US$200 budget, a change, or anything to destroy: do not apply. Remove the saved plan with its `rm` block, and send back the summary.
- **Step 24's apply** stops with a line that begins with `Error:`: Azure created nothing. Remove the saved plan with its `rm` block, and send back that line, with any ID in it replaced by `<id>`. If it names the start date, the month has passed: the agent opens a pull request that gives the test budget the first of the current month, and you run step 24 again once it is merged.
- **Step 27** prints a line that begins with `ERROR:`: send back only the words between `ERROR:` and the first bracket, such as `Forbidden` or `Bad Request`. The rest of the line can carry an ID. If it is `Bad Request`, the billing account may name the cost column `Cost` rather than `PreTaxCost` (the API reference's own examples use `PreTaxCost`, at every scope); run this block, the first one with only that name changed, and send back its lines as step 27 says:

  ```
  az rest --method post --url "https://management.azure.com/subscriptions/$(az account show --query id --output tsv)/providers/Microsoft.CostManagement/query?api-version=2026-06-01" --body '{"type":"ActualCost","timeframe":"MonthToDate","dataset":{"granularity":"None","aggregation":{"totalCost":{"name":"Cost","function":"Sum"}},"grouping":[{"type":"Dimension","name":"ServiceName"},{"type":"Dimension","name":"PublisherType"}]}}' --query "properties.rows" --output tsv --only-show-errors
  ```
- **No email within 7 days:** step 26.

**Rollback.** Revert the pull request, in a pull request of its own that you approve and merge as in step 23. Then run steps 24 and 25 with the revert merged: the plan's summary is `Plan: 0 to add, 0 to change, 1 to destroy.`, the test budget, and nothing else; the apply prints `Apply complete! Resources: 0 added, 0 changed, 1 destroyed.`; and the read-back prints `budget-sre-lab` alone. The US$200 budget stays. The revert brings back the `import` block too, which Terraform skips while the budget is in the root's state.

## Rollout step 6: the job's permanent resources (PR 7)

`feat/REQ-131-lab-stop-permanent` gives the stop job of PR 6 its place in the permanent root, `infra/azure/permanent/`. The root starts to read the settings file, `infra/azure/lab-operations.json`. The pull request adds:
- **The job's app**, `func-sre-labstop-<suffix>`, a fifth entry of u1's function app module, tagged `unit = u3`: one instance at most, none kept warm. Its app settings are the settings file's `lab`, `mark` and `job` sections as one JSON value, `LAB_SETTINGS`, the timer's schedule, the subscription, and the ledger's endpoint, database and containers. They hold no secret: the job signs in with its own identity.
- **Two containers** in the ledger's database: `lab-lease`, which never expires, and `lab-stop-runs`, whose records expire after the settings file's 90 days.
- **Four data roles**, each on one container. The job reads the lease, writes and reads its run records, and reads the incident ledger through u1's `ledger-reader`. You write the lease and read the run records, which the lab tool needs from PR 11 on. No one else holds a role that writes the lease.
- **Four control-plane roles.** One lets the job list the subscription's resource groups, and is assigned to it at the subscription: this is the job's only right on Azure's control plane after this pull request, and it shows group names only. The other three let it read the lab, stop the cluster and deallocate the host; they are defined here, and PR 9 assigns them on the lab's own groups.
- **Four outputs** that PR 9's lab root reads: the job's principal and the three role IDs. They are marked sensitive, so `tools/tf.sh permanent output` hides them.
- **Four alert rules** on `log-sre-lab`, which notify `ag-ops`: `Lab stop job failed` (AR-1), `Lab stop job not running` (AR-2), `Lab notices held back - daily cap reached` (AR-3) and `Lab left stopped` (AR-4). Each email holds the rule's fixed text and no run data.
- **The notifier's second prefix.** u1's notifier now admits the log search rules of `rg-sre-lab` too, and drops them without posting to Slack, as it drops every notice but the dead-letter one.

The design estimates its cost at about US$2.10 a month, at Azure's list prices in US dollars: US$2.00 for the four rules, under US$0.10 for the job's host storage, under US$0.01 for the containers, and nothing for the runs, which stay within the plan's free grant. Your subscription is billed in reais.

Nothing is staged, so of the landing steps you run 1, 2, 3, 9, 10, 11 and 12, as for PR 5 in step 23. Steps 28 to 37 need the Azure CLI, signed in as yourself with `az login`, and Terraform 1.17.1, as in [azure-lab.md](azure-lab.md). Every time below is UTC. The lab stays absent until PR 14's first rebuild, as [the order](#the-order) says, and every live test here runs with it absent.

### 28. Plan and merge PR 7 (you)

Run steps 1, 2, 3, 9, 10, 11 and 12 with PR 7's number. At these steps, expect:
- **Step 1:** `landing feat/REQ-131-lab-stop-permanent`. The landing folder that the step names is never made.
- **Steps 2 and 3:** `opened by the machine user`, then `checkout at main`.
- **Step 9:** the pull request changes the permanent root, so run this step. Its last block must print these eleven lines; send them back:

  ```
  budget: no-nat-gateway: pass
  budget: role-scope: pass
  budget: lab-stop-roles: pass
  lab: no-nat-gateway: pass
  lab: role-scope: pass
  lab: lab-stop-roles: pass
  permanent: no-nat-gateway: pass
  permanent: role-scope: pass
  permanent: role-scope: the coding agent's read-only assignment at the subscription passed through its exception (REQ-013.2)
  permanent: role-scope: 1 of the stop job's assignments passed through its exception (REQ-152.3)
  permanent: lab-stop-roles: pass
  ```

  The tenth line is new: the job's group list at the subscription, which passes through the exception of PR 2. Then read the count lines with step 23's block:

  ```
  gh run view "$RUN_ID" --log | grep -oE '(budget|lab|permanent): [0-9]+ to add, [0-9]+ to change, [0-9]+ to destroy\.'
  ```

  Send back the three lines. The `permanent:` line is the one this pull request changes, and should be this one:

  ```
  permanent: 46 to add, 11 to change, 16 to destroy.
  ```

  That is PR 5's line, `permanent: 16 to add, 10 to change, 16 to destroy.`, with the 30 resources that step 30 lists to add, and one more change: the notifier's settings. The action group's change, the other one of step 30, is already among PR 5's ten: CI's placeholder for your email address changes it. These counts were worked out from the configuration before CI planned it. If the `permanent:` line differs, send it back and wait for the agent's answer before you merge.
- **Step 10:** send back the line of checks.

### 29. Check that the lab is absent (you)

This reads whether the lab's three resource groups exist:

```
for group in rg-sre-lab-env rg-sre-lab-aks-nodes rg-sre-lab-cae; do echo "$group $(az group exists --name "$group")"; done
```

It must print three lines, each ending with `false`; send them back. If one ends with `true`, the lab is up: stop there and send back the lines. The job would find it, and before PR 9 it cannot read it, so every run would fail.

### 30. Apply the permanent root between runs (you)

After step 12, this checkout must hold PR 7's merge:

```
[ "$(git branch --show-current)" = main ] && git log -1 --format=%s
```

It must print the pull request's title, ending with its number, `(#<pr-number>)`. If it prints nothing, this checkout is not on `main`: stop there.

Plan the permanent root into a saved plan:

```
tools/tf.sh permanent plan -out=permanent.tfplan
```

Its summary, the line that begins with `Plan:`, must be this one; send it back:

```
Plan: 30 to add, 2 to change, 0 to destroy.
```

This count is worked out from the configuration and from your state, whose plan showed `No changes.` after PR 5. Above the summary, the plan lists these 30 resources, which `will be created`:
- the nine of the job's app, under `module.function_app["labstop"]`: its identity, its host's storage account, the deployment container, the identity's two roles on that account, its plan, its site, and the two updates that turn basic publishing off, `["ftp"]` and `["scm"]`;
- `azurerm_role_assignment.function_publishes_telemetry["labstop"]`: the job's identity publishes to `appi-sre-lab`, as u1's apps do;
- `azurerm_cosmosdb_sql_container.lab_lease` and `azurerm_cosmosdb_sql_container.lab_stop_runs`;
- four `azurerm_cosmosdb_sql_role_definition`s: `lab_lease_reader`, `lab_run_writer`, `lab_lease_writer` and `lab_run_reader`;
- five `azurerm_cosmosdb_sql_role_assignment`s: `lab_stop_reads_lease`, `lab_stop_writes_runs`, `lab_stop_reads_ledger`, `operator_writes_lease` and `operator_reads_runs`;
- four `azurerm_role_definition`s: `lab_stop_group_list`, `lab_stop_reader`, `lab_stop_cluster` and `lab_stop_host`;
- `azurerm_role_assignment.lab_stop_lists_groups`;
- four `azurerm_monitor_scheduled_query_rules_alert_v2`s: `lab_stop_failed`, `lab_stop_not_running`, `lab_notices_held_back` and `lab_left_stopped`.

It lists these two, which `will be updated in-place`:
- `module.function_app["notifier"].azapi_resource.site`: its body's `ALERT_RULE_ID_PREFIXES` gains the second prefix. The plan may show the body as a sensitive value;
- `azurerm_monitor_action_group.ops`: its webhook's `service_uri` becomes `(known after apply)`. The notifier's address does not change: Terraform only learns it again after the notifier's update.

Several lines hold the subscription's ID, the role definitions' scopes for example: do not copy them. If the plan lists anything else, anything to destroy, or its summary differs, stop there: do not apply, remove the saved plan with the block after next, and send back the summary.

Check that neither the saved plan nor anything else of the root can reach Git:

```
git status --short -- infra/azure
```

It must print nothing.

**The notifier restarts.** Its site's update sends the whole list of its settings, so Azure then holds exactly the list that Terraform writes: the same values as now, with the second prefix, and without any setting added by hand. Microsoft's [site update strategies in Flex Consumption](https://learn.microsoft.com/en-us/azure/azure-functions/flex-consumption-site-updates) say that a settings change is a site update, and that the default strategy, `Recreate`, which u1's module keeps, restarts every instance and ends any execution in progress. The restart takes the notifier away for a moment. The only notice it posts to Slack is the dead-letter one, whose email still reaches you through `ag-ops`.

The job is new and runs nothing yet, but each later apply that changes its settings restarts it too, so apply between 5 and 50 minutes past the hour every time:

```
date -u +%M
```

It prints the minutes past the hour. Run the next block only if they are from 05 to 50; otherwise wait and run this one again.

```
tools/tf.sh permanent apply permanent.tfplan
```

It must print `Apply complete! Resources: 30 added, 2 changed, 0 destroyed.`; send that line back, with the date and time.

```
rm infra/azure/permanent/permanent.tfplan
```

### 31. Deploy the job's package at once (you)

Within 30 minutes of the apply, AR-2 sends you `Lab stop job not running`. Its query counts the job's runs over the last 2 hours, and a job that has not run yet has none. The email is expected, even when you deploy at once; send back the time it arrived. AR-2 resolves itself once the job has run, and a resolved notice follows. Deploy now, so that it resolves after the next hour's run:
- [tools/deploy/functions.md](../../tools/deploy/functions.md), step 2: build the packages. Send back the `labstop` line.
- The same page, step 3: deploy the `labstop` package alone, with its time check first. u1's four apps need no deployment: their packages changed with PR 6's code, but nothing of theirs calls it.
- The same page, step 4: the functions of the five apps, and the names of the job's settings. Send back the settings line.

### 32. Watch the job's first three runs (you)

The job runs on the hour. After the third run since the deployment, at 10 minutes past the hour or later, read the job's events in `log-sre-lab`. This is a read, and prints only each run's time and codes:

```
wid="$(az resource show --resource-group rg-sre-lab --name log-sre-lab --resource-type Microsoft.OperationalInsights/workspaces --query properties.customerId --output tsv)" && az rest --method post --url "https://api.loganalytics.io/v1/workspaces/$wid/query" --resource https://api.loganalytics.io --body '{"query":"AppTraces | where TimeGenerated > ago(4h) | where AppRoleName startswith \"func-sre-labstop-\" and Message == \"lab-stop-run\" | order by TimeGenerated asc | project runAt = format_datetime(TimeGenerated, \"yyyy-MM-dd HH:mm\"), decision = tostring(Properties.decision), labState = tostring(Properties.labState), errorCode = tostring(Properties.errorCode)"}' --query "tables[0].rows" --output tsv --only-show-errors
```

It prints one line for each run of the last 4 hours, its fields separated by tabs: the time the run's event was written, its decision, the lab's state and, for a failed run only, its error code. It must print three lines, each holding its time, then `lab-absent` and `absent`, and nothing after them; send them back. The block was written from the query of [azure-lab.md](azure-lab.md) and has not been run before.

During these 3 hours, after AR-2's resolved notice from step 31, no email may come from AR-1 or AR-2. If one comes, send back its rule's name and the time it arrived.

### 33. Live test: a failed run that writes its record (you)

For one run, the job's `AZURE_SUBSCRIPTION_ID` names a subscription that does not exist, all zeros. Its first read of Azure, the list of resource groups, then fails. The run records `failed`, with `lab-unreadable`, and the invocation fails, which AR-1 reads (REQ-131.15). A broken lease would prove nothing here: with the lab absent, a run never reads the lease.

A settings change restarts the job, so change it between 5 and 50 minutes past the hour:

```
date -u +%M
```

Run the next block only if the minutes are from 05 to 50.

```
az functionapp config appsettings set --resource-group rg-sre-lab --name "func-sre-labstop-$(tools/tf.sh permanent output -raw name_suffix)" --settings "AZURE_SUBSCRIPTION_ID=00000000-0000-0000-0000-000000000000" --output none --only-show-errors && echo "subscription setting changed"
```

It must print `subscription setting changed`.

The next run, on the hour, fails. AR-1's email, `Lab stop job failed`, must arrive within 30 minutes of that hour. Send back this line, with the hour of the run and the time the email arrived:

```
AR-1 after a failed read: run at <hh>:00, email at <hh:mm>
```

If no email has come by 30 minutes past the hour, send back `no AR-1 email within 30 minutes` instead. Either way, put the setting back before 50 past that hour, after the date check above. The block passes the subscription's ID from your sign-in straight into the setting, so it is never printed:

```
az functionapp config appsettings set --resource-group rg-sre-lab --name "func-sre-labstop-$(tools/tf.sh permanent output -raw name_suffix)" --settings "AZURE_SUBSCRIPTION_ID=$(az account show --query id --output tsv)" --output none --only-show-errors && echo "subscription setting restored"
```

It must print `subscription setting restored`. This compares the setting with your sign-in's subscription, and prints neither:

```
[ "$(az functionapp config appsettings list --resource-group rg-sre-lab --name "func-sre-labstop-$(tools/tf.sh permanent output -raw name_suffix)" --query "[?name=='AZURE_SUBSCRIPTION_ID'].value | [0]" --output tsv --only-show-errors)" = "$(az account show --query id --output tsv)" ] && echo "subscription setting matches" || echo "subscription setting differs"
```

It must print `subscription setting matches`; send that line back. If it prints `subscription setting differs`, run the restoring block again. Applying the permanent root would not put the setting back: u1's module sends the app's settings inside the app's own resource, and Azure leaves them out when it returns that resource, so Terraform sees no drift.

After the next run, at 10 minutes past the hour or later, run step 32's block. Its last two lines must be the failed run's, holding `failed`, `unknown` and `lab-unreadable`, then the next run's, holding `lab-absent` and `absent`; send back those two lines. AR-1 resolves itself after an hour with no failed run, and a resolved notice follows.

### 34. Live test: a run that fails before it writes (you)

For one run, the job's `COSMOS_ENDPOINT` names an address that does not answer: `192.0.2.1`, an address set aside for documentation, which no network routes. The job then cannot read its newest run record, its first read, nor write this run's. Its invocation fails, which AR-1 reads (REQ-131.15).

```
date -u +%M
```

Run the next block only if the minutes are from 05 to 50.

```
az functionapp config appsettings set --resource-group rg-sre-lab --name "func-sre-labstop-$(tools/tf.sh permanent output -raw name_suffix)" --settings "COSMOS_ENDPOINT=https://192.0.2.1/" --output none --only-show-errors && echo "ledger endpoint changed"
```

It must print `ledger endpoint changed`.

The next run, on the hour, fails, and AR-1's email must arrive within 30 minutes of that hour. Send back this line:

```
AR-1 after a failed write: run at <hh>:00, email at <hh:mm>
```

If no email has come by 30 minutes past the hour, send back `no AR-1 email within 30 minutes` instead. Either way, put the setting back before 50 past that hour, after the date check above. The block passes the ledger's endpoint from the permanent root's outputs straight into the setting:

```
az functionapp config appsettings set --resource-group rg-sre-lab --name "func-sre-labstop-$(tools/tf.sh permanent output -raw name_suffix)" --settings "COSMOS_ENDPOINT=$(tools/tf.sh permanent output -raw ledger_endpoint)" --output none --only-show-errors && echo "ledger endpoint restored"
```

It must print `ledger endpoint restored`.

```
[ "$(az functionapp config appsettings list --resource-group rg-sre-lab --name "func-sre-labstop-$(tools/tf.sh permanent output -raw name_suffix)" --query "[?name=='COSMOS_ENDPOINT'].value | [0]" --output tsv --only-show-errors)" = "$(tools/tf.sh permanent output -raw ledger_endpoint)" ] && echo "ledger endpoint matches" || echo "ledger endpoint differs"
```

It must print `ledger endpoint matches`; send that line back. If it prints `ledger endpoint differs`, run the restoring block again.

After the next run, at 10 minutes past the hour or later, run step 32's block. Its last two lines must be the failed run's, holding `failed`, `unknown` and `record-write-failed`, then the next run's, holding `lab-absent` and `absent`; send back those two lines. The failed run's event still reaches the workspace: the job writes it to Application Insights, not to the ledger.

### 35. Live test: a job that stops running (you)

The job's timer is turned off for at least 7 hours, while the lab is absent, with the app setting `AzureWebJobs.lab_stop.Disabled` ([How to disable functions in Azure Functions](https://learn.microsoft.com/en-us/azure/azure-functions/disable-function)). AR-2 must notice that the job has stopped running (REQ-131.16). Then a platform metric of the app is read, to learn whether it shows the hours without a run as zeros or as a gap.

Turn the timer off after a run, between 5 and 50 minutes past the hour:

```
date -u +%M
```

Run the next block only if the minutes are from 05 to 50.

```
az functionapp config appsettings set --resource-group rg-sre-lab --name "func-sre-labstop-$(tools/tf.sh permanent output -raw name_suffix)" --settings "AzureWebJobs.lab_stop.Disabled=true" --output none --only-show-errors && echo "timer off"
```

It must print `timer off`. The run at the top of this hour is the last one. AR-2's email, `Lab stop job not running`, must arrive within 2 hours 30 minutes of it. Send back this line, with the hour of the last run and the time the email arrived:

```
AR-2 after the timer was turned off: last run at <hh>:00, email at <hh:mm>
```

If none has come within 2 hours 30 minutes, send back `no AR-2 email within 2 hours 30 minutes` instead, and leave the timer off all the same.

At least 7 hours after the last run, between 5 and 50 minutes past the hour, turn the timer on again by removing the setting:

```
date -u +%M
```

Run the next block only if the minutes are from 05 to 50.

```
az functionapp config appsettings delete --resource-group rg-sre-lab --name "func-sre-labstop-$(tools/tf.sh permanent output -raw name_suffix)" --setting-names AzureWebJobs.lab_stop.Disabled --output none --only-show-errors && echo "timer setting removed"
```

It must print `timer setting removed`. This counts the job's settings whose names begin with `AzureWebJobs.`:

```
az functionapp config appsettings list --resource-group rg-sre-lab --name "func-sre-labstop-$(tools/tf.sh permanent output -raw name_suffix)" --query "length([?starts_with(name, 'AzureWebJobs.')])" --output tsv --only-show-errors
```

It must print `0`.

Then read the metric over the last 12 hours, one value an hour:

```
az monitor metrics list --resource "func-sre-labstop-$(tools/tf.sh permanent output -raw name_suffix)" --resource-group rg-sre-lab --resource-type Microsoft.Web/sites --metrics OnDemandFunctionExecutionCount --aggregation Total --interval 1h --offset 12h --query "value[0].timeseries[0].data[].[timeStamp, total]" --output tsv --only-show-errors
```

It prints one line for each hour, its start time, then the hour's count of executions. Send back the lines of the hours the timer was off. An hour with `0.0` after its time is a zero; an hour with nothing after its time is a gap. If those hours show zeros, the design adds a metric alert on this metric as a backstop to AR-2, in a pull request of its own, which the agent opens: AR-2 is held back while the workspace's daily cap holds, and a platform metric is not. If they show gaps, a metric alert could not tell them from a quiet hour, and no backstop is added. The block was written from the [az monitor metrics reference](https://learn.microsoft.com/en-us/cli/azure/monitor/metrics) and has not been run before.

After the next run, at 10 minutes past the hour or later, run step 32's block. Its last line must hold `lab-absent` and `absent`; send it back. AR-2 resolves itself, and a resolved notice follows.

### 36. Live test: AR-3's query (you)

AR-3 fires when the workspace reaches its daily cap. The cap is not forced here: this runs AR-3's query once, over the last day, to show that the workspace takes it (REQ-131.16). It is a read:

```
wid="$(az resource show --resource-group rg-sre-lab --name log-sre-lab --resource-type Microsoft.OperationalInsights/workspaces --query properties.customerId --output tsv)" && az rest --method post --url "https://api.loganalytics.io/v1/workspaces/$wid/query" --resource https://api.loganalytics.io --body '{"query":"_LogOperation | where TimeGenerated > ago(1d) | where Category =~ \"Ingestion\" | where Detail contains \"OverQuota\" | count"}' --query "tables[0].rows[0][0]" --output tsv --only-show-errors
```

It must print a number, `0` unless the cap was reached in the last day; send it back. A line that begins with `ERROR:` means the query failed: send back only the words between `ERROR:` and the first bracket.

### 37. Live test: AR-4's query over seeded events (you)

AR-4 reminds you of a lab left stopped: it fires when the job's newest event of the last 2 hours says the lab is stopped, and has been for 48 hours or more (REQ-130.5). With the lab absent, no real event says that, so this block runs AR-4's query on three seeded events in place of `AppTraces`: stopped for 47 hours, 30 minutes old; stopped for 48 hours, 30 minutes old; and stopped for 50 hours, but 3 hours old. Each is checked on its own. The query is the rule's, with the settings file's `notices.stopped_after_hours`, 48, written out, and `func-sre-labstop-seeded` in place of the app's name. The events are made with `print` rather than a `datatable`, which takes only fixed times, since the query compares each event's time with `ago(2h)`. It is a read, and writes nothing to the workspace:

```
wid="$(az resource show --resource-group rg-sre-lab --name log-sre-lab --resource-type Microsoft.OperationalInsights/workspaces --query properties.customerId --output tsv)" && az rest --method post --url "https://api.loganalytics.io/v1/workspaces/$wid/query" --resource https://api.loganalytics.io --body '{"query":"let ar4 = (T: (TimeGenerated: datetime, AppRoleName: string, Message: string, Properties: dynamic)) { T | where TimeGenerated > ago(2h) | where AppRoleName =~ \"func-sre-labstop-seeded\" and Message == \"lab-stop-run\" | top 1 by TimeGenerated desc | where tostring(Properties.labState) == \"stopped\" | where todouble(Properties.hoursStopped) >= 48 | count }; let seed = (age: timespan, hours: string) { print TimeGenerated = ago(age), AppRoleName = \"func-sre-labstop-seeded\", Message = \"lab-stop-run\", Properties = bag_pack(\"labState\", \"stopped\", \"hoursStopped\", hours) }; union (ar4(seed(30m, \"47.0\")) | extend seeded = \"47 hours, 30 minutes old\"), (ar4(seed(30m, \"48.0\")) | extend seeded = \"48 hours, 30 minutes old\"), (ar4(seed(3h, \"50.0\")) | extend seeded = \"50 hours, 3 hours old\") | project seeded, found = Count | order by seeded asc"}' --query "tables[0].rows" --output tsv --only-show-errors
```

It must print these three lines, each seeded event and the rows AR-4 finds for it, separated by a tab; send them back:

```
47 hours, 30 minutes old	0
48 hours, 30 minutes old	1
50 hours, 3 hours old	0
```

Only the 48-hour event makes AR-4 fire. Step 32 showed that the job's real events carry the attributes AR-4 reads, `labState` among them; `hoursStopped` is set only once the lab is stopped, and the first real reminder, after PR 14's first stop, shows it. The block was written from Microsoft's KQL reference and has not been run before. A line that begins with `ERROR:` means the query failed: send back only the words between `ERROR:` and the first bracket.

### What comes next

- **PR 8**, `feat/REQ-152-lab-stop-drift-check`, adds the job's roles to the daily drift run.
- **PR 9**, `feat/REQ-131-lab-stop-lab-scope`, assigns the job's three lab roles and removes the Rancher host's 03:00 shutdown. It waits until steps 33 to 37 have passed, as [the order](#the-order) says.
- **The gate record**, PR 17, takes the job's proof: the lines you sent back in steps 28 to 37.

**If something fails.**
- **Step 30's plan** lists anything to destroy, anything not listed there, or another summary: do not apply. Remove the saved plan with its `rm` block, and send back the summary.
- **Step 30's apply** stops with a line that begins with `Error:`: the resources Terraform made before it stay, and its state knows them. Remove the saved plan with its `rm` block, and send back that line, with any ID in it replaced by `<id>`. Once the fix is merged, run step 30 again: its plan then lists only what is left to make.
- **Step 31's deployment** ends with an error: AR-2 stays fired until the job runs. Send back the error's last line. Deploying again is safe.
- **Step 32** prints another code than `lab-absent` and `absent`, or fewer lines than runs: send back the lines. A line ending with an error code means that run failed, and AR-1 tells you too.
- **A live test's email** does not arrive in time: the proof fails. Send back the line its step names, and the agent raises it with you before PR 9. Put the setting back all the same.
- **A check prints `differs`:** run its restoring block again, and never print the setting's value to compare it by eye.
- **An alert rule that misfires** is turned off with `enabled = false` in a pull request, never by hand, which Terraform would not see.

**Rollback.** A plain revert does not work here: its apply would delete the two containers, which the ledger's delete lock refuses. So, on your word, the agent opens a pull request that removes the job's app, its rights, its rules, its outputs and the notifier's second prefix, and keeps the two containers and your two data roles, which cost nothing at rest. If PR 9 is merged, roll it back first: it brings back the 03:00 shutdown, and stops the lab root reading the job's outputs. You approve and merge the pull request as in step 28, and apply it as in step 30, between 5 and 50 minutes past the hour. Its plan's summary should be `Plan: 0 to add, 2 to change, 24 to destroy.`: the 30 resources of step 30 but the containers, your two data roles and their two assignments; and the notifier and the action group, changed back. That count is worked out from this configuration.
