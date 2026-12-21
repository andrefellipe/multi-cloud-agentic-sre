# Code summary: u2-coding-agent-guardrails

The coding agent's guardrails on Azure, built from the approved 54-step plan in 12 pull requests, plus six fix pull requests the plan did not list. Every plan step is ticked. The guard went live on 2026-12-20 (runbook step 45), and the new `main` ruleset the same day (steps 47 to 50).

## Files

`source-manifest.json` lists the 115 paths this unit changed since u1's records merged (3245e19): 93 added, 20 changed and 2 removed, the AI-DLC records left out.

| Pull request | Plan | What it added or changed |
|---|---|---|
| #81 | PR 0, Step 1 | `docs/adr/0025-coding-agent-identities-and-merge-gate.md`, and the ADR index |
| #82 | PR 1, Steps 2 to 13 | The guard core, not yet wired: `tools/claude-hooks/guard.py`, `sre_guard/` (model, policy, audit, paths, shell, hookio, selfcheck, tools, main, `rules_paths.py`), `guard-policy.toml`, and the `guard-tests` job in `methodology-checks.yml` |
| #83 | PR 2, Steps 14 to 19 | The command rules (`commands.py`, `rules_verbs.py`, `rules_azure.py`, `rules_aws.py`, `rules_credentials.py`, `rules_mcp.py`), the identity checks (`identity.py`, `identity_file.py`, `verdicts.py`, `environment.py`) and the MCP allowlist |
| #84 | PR 3, Steps 20 to 24 | The agent's read-only Azure role (`infra/azure/permanent/coding_agent_role.tf`, `variables.tf`), `check_plan.py`'s role-scope exception, `tools/tf.sh`, and the runbook `docs/runbooks/u2-coding-agent-guardrails.md` |
| #85 | PR 4, Steps 25 to 27 | The CI role-check and review identities in `infra/azure/bootstrap.sh`, the review's own Foundry resource (`foundry_review.tf`), and ADR-0026 |
| #86 | PR 5, Steps 28 to 33 | The guardrail gate: `.github/workflows/guardrail-gate.yml`, `tools/ci/gate_github.py`, `gate_paths.py`, `gate_settings.py` |
| #87 | outside the plan | The role-check identity may also read the subscription's own record |
| #88 | PR 6, Steps 34 to 38 | `tools/ci/check_read_only_role.py` and `report_drift.py`, the `read-only-role` job and the daily drift run |
| #89 | PR 7, Steps 39 to 41 | `tools/ci/check_oidc_only.py`, and the prerelease rule and new cases in `check_pins.sh` |
| #90 | PR 8, Steps 42 to 47 | Claude's advisory review: `.github/workflows/claude-review.yml`, `.github/claude-review/prompt.md`, `tools/ci/review_usage.py` |
| #91 | outside the plan | `bootstrap.sh` waits for a new role that Azure lists only now and then |
| #94 | outside the plan | The guard's gaps closed before wiring: `rules_agents.py`, `rules_persistence.py`, `rules_checkout.py`, more protected paths, and ADR-0027 |
| #96 | outside the plan | Claude's review gets 20 turns |
| #95 | PR 9, Steps 48 to 52 | The wiring: `settings.hooks.json`, `.claude/settings.json`, `start-claude.sh`, `land-staged.sh`; `guard-bash.sh` and `test-guard.sh` removed |
| #97 | PR 10, Step 53 | `.github/CODEOWNERS`, the machine user's first pull request, landed by the owner from `guardrail-staging/` |
| #98 | PR 11, Step 54 | u2's AI-DLC records and the guard's log `docs/evidence/hook-audit.jsonl` |
| #99 | outside the plan | Runbook, ADR-0025, `phase-0.md` and `tools/github-setup/README.md` corrected after the rollout |
| #100 | outside the plan | The guard's first false positive since going live (`cut -d/`), fixed in `rules_paths.py` |

The tests are 40 files under `tests/u2/`, with helpers (`support.py`, `conftest.py`, `bootstrap_fakes.py`, `gate_fakes.py`), the fixtures `rule-cases.json` and `benchmark-commands.txt`, and the requirement list `req-ids.txt`.

## Key implementation decisions

- **The guard is one Python program on the standard library.** It runs on uv's managed Python 3.12, checks at start that every module it loads comes from the standard library or its own folder, and blocks every call when anything fails: a crash, a timeout, malformed hook input or an unreadable policy (BR5.1).
- **Commands are read by a quote-aware shell parser of its own,** not `shlex`, which loses the quoting the rules need. A command it cannot split with confidence is blocked as `unparsed-command` (BR5.2).
- **Rules.** The protected paths (`protected-path`, `protected-path-shell`), the credential stores (`credential-store`, also for Read, Grep and Glob), sign-in switches (`credential-switch`), blocked verbs and cloud writes, the MCP allowlist, the identity checks, and three rules ADR-0027 added before wiring: `nested-agent`, `persistence` and `live-checkout`. Each rule has allowed and blocked cases in `rule-cases.json`, and a test fails when one is missing (BR6.4).
- **Identity.** Cloud tools run only when the Azure CLI is signed in as the agent's read-only Entra user, and `gh` and git only as the agent's GitHub machine user (BR4.1 to BR4.8).
- **The agent's Azure role** grants reads only, excludes the secret reads on the policy's list, and holds no data action. `check_plan.py` allows only its one assignment. CI checks the role and everything the user holds on every pull request, and daily from `main` (BR6.8).
- **The guardrail gate** runs from `main`'s copy on `pull_request_target`. A change to a protected path needs your `guardrail-change` label, and the committed settings must keep the guard's wiring (BR6.2, BR6.3).
- **CI reaches Azure only through GitHub OIDC,** with three identities bound to three environments, and no client secret (BR6.9). Actions are pinned, and prereleases fail (BR6.5).
- **Claude's review** is advisory and comments only. It runs on a Foundry resource of its own (ADR-0026), with the review identity's own sign-in, 20 turns, and no shell.
- **Changes to the guard's own files** reach `main` through `guardrail-staging/`: the agent stages them, and you land them with `land-staged.sh`, label and approve (ADR-0025 point 7, BR7.4).
- **The machine user holds a classic token with the `public_repo` scope only,** since a fine-grained token cannot act as a collaborator on a personal repository (settled by message b13160a4, ADR-0025 amended in #95). With no `workflow` scope, GitHub refuses workflow changes pushed with it.
- **The `main` ruleset** requires one approval from the code owner, dismisses stale approvals, and requires 10 checks, with no bypass (BR7.2). `.github/CODEOWNERS` names you for every path.
- **Branch work happens only in worktrees under `build/`,** and you bring merged changes into the project checkout from your own terminal (`live-checkout`, ADR-0027).

## Tests

- **`make check` with #100's change,** the same content `main` holds at 6da2577: 4241 passed and 1 skipped, with line coverage 95.35% against the 80% floor (`pyproject.toml`). Ruff and mypy are clean, and the pin check's own tests pass (14).
- **The `guard-tests` job** ran 3889 tests on #100's landed commit, with `SRE_GUARD_REQUIRE_HOOK_PROCESS` set, so the hook-process tests run and do not skip.
- **Every requirement in `tests/u2/req-ids.txt` is cited by a test** (the methodology check, BR6.7).
- **`test_guard_bash_parity.py`** carries every case of the retired `test-guard.sh`: 174 command checks and 7 other checks. The new guard decides five of them differently, each by design.
- **Live checks, from the runbook:**
  - You ran every step but 13, 25 and 30 to 34. Step 37, which turns the review off, was not needed.
  - The guard refused a protected edit and a Key Vault secret read in the new session, and allowed an Azure list (step 45).
  - A pull request's job was refused the `guardrail-checks` environment (step 28).
  - A planted hook and `CLAUDE.md` rule had no effect on Claude's review (step 36).
  - On 2026-12-21, after #100, `cut -d/` ran in the live session, and `cut -d/ -f1 ~` was still refused.

## Tests written but not executed in this stage

- **Runbook steps 13, 25 and 30 to 34 have not been run.** You run them from your own terminal with your owner sign-in:
  - Step 13 times the guard's Azure identity check after a token refresh (SD-7, SD-15).
  - Steps 30 to 33 plant a role at the management group, a role at a resource group and a group membership. They show that the daily role check fails on each, and then passes once each is removed.
  - Steps 25 and 34 sign your login out.
  - The CI tests cover the role check's logic with fakes (`test_check_read_only_role.py`). The live failures on planted violations are shown only by those steps.
- **One u1 test was skipped:** `tests/u1/platform_bundles/test_platform_bundles.py` needs `promtool`, which is not installed on this machine.
- **The AWS parts wait for Phase 5:**
  - the AWS read-only role's own denials (AC1.4.5, BR6.8);
  - the dormant AWS identity's profile and role names in `guard-policy.toml`.
  The guard's AWS rules are built and tested in `test_rules_aws.py`.

## Deviations from the plan

- **The machine user's token** is a classic `public_repo` token, not the fine-grained token the design names. ADR-0025 is amended, but `functional-design/rules.md` (BR7.1), the functional spec and SD still say fine-grained.
- **Rule names the design does not list:**
  - `nested-agent`, `persistence` and `live-checkout` (#94, ADR-0027);
  - `unknown-tool`, `remote-agent`, `monitor-not-command` and `identity-check-failed`;
  - two more tool types, `other` and `unknown`.
  `rules.md` does not have them yet.
- **Claude's review has 20 turns, not the design's 10** (#96, ADR-0025). The review also posts inline comments only, because the pinned action has no tool for a summary comment, so a review with nothing to report leaves no comment.
- **The role-check identity's role has a third action,** `Microsoft.Resources/subscriptions/read` (#87, your approval in message 36b99400, ADR-0025). REQ-013.3 and SD-17 still name two. Its management-group read is a Resource Graph query (a POST), not a GET.
- **The review's Foundry resource is its own,** not the lab's shared resource (SD-16 changed at your decision, message 93e811c0, ADR-0026).
- **Six fix pull requests outside the twelve:** #87, #91, #94, #96, #99 and #100. #94 closed gaps the design did not cover, all stricter than the design:
  - a protected script run by path;
  - a nested `claude`;
  - SSH and Keychain use;
  - uv's folders;
  - code planted to run later.
- **Stricter than the design, all tested:**
  - Read, Grep and Glob are blocked inside a credential store (your choice, message 70d72baf).
  - A write that names a parent folder of a protected path counts as naming it.
  - The plain reads are narrower than the design's list.
  - PR 2 blocks more verbs.
  - The gate's checks are stricter.
  - The `oidc-only` scan treats secrets as an allowlist.
  - The review runs restricted.
- **Steps the runbook gained that the plan does not list:**
  - step 26, the Actions policy for `pull_request_target`, which GitHub blocks by default in public repositories since 2026-12-02;
  - step 28's throwaway pull request;
  - the zsh-safe `[^...]` pattern.
- **`unit-test-instructions.md` changed after its approval.** It gained what PR 1 introduced: the hook-process tests' prerequisite (`uv python install 3.12`), the `SRE_GUARD_REQUIRE_HOOK_PROCESS` switch and the `guard-tests` job's commands. The test command itself is unchanged.
- **`aidlc/spaces/default/memory/project.md`'s Forbidden line on `terraform apply`** still says the rule is enforced by `tools/claude-hooks/guard-bash.sh`, which #95 removed; `guard.py` enforces it now.
- **`team.md` is out of date in two places:**
  - "The ruleset requires 0 approvals": it now requires your code-owner approval.
  - "Shell guardrail scripts keep their assertion suite (`test-guard.sh`)": that suite is now `tests/u2`.

## Open for the Unit checkpoint

- Your runbook steps 13, 25 and 30 to 34.
- The design records and memory lines named above, which still describe the design rather than what was built.
- **ADR status:** ADR-0025, ADR-0026 and ADR-0027 are still Proposed, as is ADR-0023 from u1.
- **The guard is a seatbelt, not a lock.** It runs from files in the project checkout, which the agent's user owns. A guard outside the agent's reach (managed settings, or the Bash sandbox) is ADR-0027's deferred decision.
- **Two gaps in what the role check covers:**
  - It does not cover Azure roles the agent's user could activate through Privileged Identity Management.
  - `report-drift` reads `main`'s scripts without a token, which works only while the repository is public.
- **The pin check's scope:** REQ-112.1 also names `infra/`, `tools/` and the Python dependency files, which CI does not give to `check_pins.sh`.
- **Squash-only merging is not enforced:** the ruleset allows all three merge methods (ADR-0025 point 6).
