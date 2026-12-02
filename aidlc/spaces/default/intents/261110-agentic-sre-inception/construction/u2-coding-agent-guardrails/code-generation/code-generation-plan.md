# Code generation plan: u2-coding-agent-guardrails

## Summary

- Builds: the coding agent's guard (a Python hook that judges every tool call against one policy file), the CI gate that protects it, the IAM simulation role and its check, and the launch script.
- Touches: `tools/claude-hooks/`, `tools/ci/`, `.github/workflows/`, `infra/aws/permanent/ci.tf`, `tests/u2/`, `pyproject.toml`, `Makefile`, `docs/runbooks/`, `docs/adr/`.
- Tests: about 200 pytest tests (unit tests per component, blocked and allowed cases for every rule, hook-process integration tests and a timing benchmark), plus Terraform `fmt` and `validate`.

## Inputs

This plan builds what these files designed for u2:
- `construction/u2-coding-agent-guardrails/functional-design/`: `functional-spec.md`, `rules.md` (BR1.1 to BR8.1) and `entities.md`;
- `construction/u2-coding-agent-guardrails/nfr-requirements/` and `nfr-design/`: `security-design.md` (SD-1 to SD-15) and `logical-components.md` (GC1 to GC14);
- `construction/u2-coding-agent-guardrails/infrastructure-design/cicd-pipeline.md`, whose rollout order this plan follows;
- `inception/units-generation/unit-of-work.md`, `inception/contract-design/contract-summary.md` (C11) and `inception/requirements-analysis/requirements.md`.

## How it is delivered

- **Eight PRs, in the rollout order of `cicd-pipeline.md` section 5.** Each is on its own branch from an up-to-date `main`, built in a worktree under `build/` (team practice).
- **The build stops at each PR boundary.** I show you what the PR holds, and I commit, push and open it only when you say so. The next PR starts after you merge the last one and run any steps it needs.
- **I apply and install nothing.** You run the Terraform apply, the GitHub settings commands, the settings install and the machine-user setup from your own terminal, with the runbook's commands.
- **PR 0 to PR 6 land before the switch to the agent's identity.** They change workflows or the guard, which the agent's token and the live guard will not allow later. Until then I push with today's credentials.
- **The new guard is not wired until PR 6.** Until you install its settings, `guard-bash.sh` stays the hook, unchanged.
- **Files that were already here.** u2 owns several of them, so it changes them:
  - `tools/claude-hooks/settings.hooks.json` and `tools/claude-hooks/README.md` change.
  - `tools/claude-hooks/guard-bash.sh` and `tools/claude-hooks/test-guard.sh` are removed in PR 6, after their 26 cases move to the new tests in PR 2.
  - `.github/workflows/methodology-checks.yml` changes in PR 1 and PR 5.
  - `tools/ci/check_pr_body.py` comes under Ruff, mypy and coverage in PR 4, with at most formatting changes.
  - `pyproject.toml`, `Makefile`, `.github/workflows/platform-render.yml` and `infra/aws/permanent/ci.tf` gain u2's entries.
  - `.claude/settings.json` changes only when you install the new wiring in PR 6.

  All other files are left as they are.

## Testing Contract

```json
{
  "version": 1,
  "methodology": "test-after",
  "source": "team",
  "ordering": "For each testable layer, we implement the layer first, then write and run its tests before the pull request is opened.",
  "scope": "classic",
  "test_strategy": "standard",
  "project_type": "brownfield",
  "applicable_notes": [
    {
      "layer": "org",
      "text": "We treat tests as a first-class deliverable in every Bolt. The specific\nmethodology (TDD, BDD, ATDD, or classic test-after) is affirmed at\npractices-discovery and recorded in `team.md` under this heading with explicit\n`Methodology` and `Ordering` fields; Code Generation resolves those fields\nindependently from coverage, tooling, and scope notes.\n\nWhen no posture has been affirmed, our default per scope is:\n- **Methodology**: test-after\n- **Ordering**: implement each applicable testable layer, then write and run\n  that layer's tests.\n- `mvp`, `enterprise`, `feature`, `infra`, `classic` add an 80% line-coverage\n  floor and CI execution before merge.\n- `bugfix`, `security-patch` add a targeted regression for the specific\n  bug/vulnerability and require the existing suite to remain green.\n- `express` uses the Minimal strategy: requirement-driven unit tests (one per\n  requirement, with a happy-path floor per component); existing tests remain\n  green.\n- `poc`, `refactor`, `workshop` add no extra new-test floor and require the\n  existing suite to remain green.\n\nThe active `Test Strategy` still applies in every scope and determines test\nvolume/types. Scope floors are additive; they never reduce or replace the\nselected strategy.\n\nBuild and Test verifies defined coverage floors and affirmed quality targets;\nthey may not be weakened to make a step pass.\n\nAffirm a stricter posture in `team.md` if the team commits to one."
    },
    {
      "layer": "team",
      "text": "- **Methodology**: test-after\n- **Methodology evidence**: The team chose test-after in the practices interview (Q7). It matches the history: the only tested code today (`tools/claude-hooks/guard-bash.sh`) has a separate assertion script (`test-guard.sh`, 26 assertions) that CI runs on every PR, and nothing shows tests written first.\n- **Ordering**: For each testable layer, we implement the layer first, then write and run its tests before the pull request is opened.\n- Coverage: 80% line coverage on all Python code, measured and enforced in CI before merge. The floor is never lowered to make a build pass.\n- Python tests use `pytest`, run through `uv`, with type hints on all agent and tool code.\n- All tests run in CI on every PR and must pass before merge; `pr-evidence` is already a required check.\n- Shell guardrail scripts keep their assertion suite (`test-guard.sh`), extended whenever the guard changes.\n- Infrastructure and manifests are verified without applying: `terraform fmt`, `terraform validate` and `terraform plan` for Terraform; `kustomize build` and `kubectl diff` for Fleet bundles.\n- Agent behaviour is tested with evaluation scenarios that cite REQ IDs: a smoke tier (5 scenarios, replay) on every agent PR, a full tier nightly when agent code changed, and a live tier weekly and before a release (from `docs/plan.md`).\n- Tests never call real cloud write APIs; they use fixtures, recorded replays or read-only credentials."
    }
  ],
  "obligations": {
    "strategy": "standard",
    "strategy_volume": [
      "Five to eight tests per component.",
      "Unit tests plus integration tests for key boundaries.",
      "Add E2E, performance, or security tests when requirements demand them."
    ],
    "scope_floor": [
      "Keep the existing test suite green.",
      "This scope adds no extra new-test floor beyond the selected test strategy."
    ],
    "combination_rule": "Apply every selected-strategy obligation and every scope-floor obligation; neither replaces the other, and a targeted scope regression may add the narrowest necessary test type beyond the strategy default."
  },
  "plan_profile": {
    "methodology": "test-after",
    "runner_step": "Verify the existing test runner/configuration and record the exact unit-scoped command.",
    "runner_ready_before_first_test": true,
    "testable_layers": [
      "Data model / database behavior",
      "Repository / data access",
      "Business logic",
      "API / endpoint",
      "Frontend behavior"
    ],
    "steps": [
      "Project structure and production configuration skeleton.",
      "Verify the existing test runner/configuration and record the exact unit-scoped command.",
      "Data model / database behavior - implement.",
      "Data model / database behavior - write and run its tests after implementation.",
      "Repository / data access - implement.",
      "Repository / data access - write and run its tests after implementation.",
      "Business logic - implement.",
      "Business logic - write and run its tests after implementation.",
      "API / endpoint - implement.",
      "API / endpoint - write and run its tests after implementation.",
      "Frontend behavior - implement.",
      "Frontend behavior - write and run its tests after implementation.",
      "Environment/build configuration.",
      "Documentation and traceability."
    ]
  },
  "input_sha256": "sha256:1e4017d93da090b50e7e123b777ded383519a8101fa3a2ff5df40615ce9858de",
  "contract_sha256": "sha256:d43807167d21b40cae8e17efea6bfa8eb643b9f63984c7bc0386fa33df4dc303"
}
```

The layers map onto u2 as follows. There is no frontend layer, because u2 has no user interface.
- **Data model:** the guard's entities and policy types.
- **Data access:** the policy loader, the audit writer, the verdict store, the identity command runner and the GitHub API client.
- **Business logic:** path protection, the shell analyser, the rules, and the gate's checks.
- **Endpoint:** the hook process, the CI scripts' entry points, the workflows and the launch script.

## Steps

### PR 0: `docs/adr-0011-coding-agent-identity`

Requirements: REQ-007, REQ-073. Decisions Q1, Q6 and Q7.

- [ ] **Step 1. Documentation: ADR-0011,** from `docs/adr/0000-template.md`, with Context, Decision, Consequences and Alternatives Rejected. It records:
  - the coding agent's own GitHub identity: a machine user with a fine-grained token;
  - the one-approval ruleset with no bypass, with every PR opened by the machine user;
  - the flow for changes you make yourself (`cicd-pipeline.md` section 8);
  - C11's new check set (open question 2 of `functional-spec.md`, and `cicd-pipeline.md` section 1);
  - the residual risk of scripts that choose credentials in their own code.

  Rejected: a GitHub App, a bypass list, and keeping 0 approvals.

### PR 1: `feat/REQ-001-guard-core`

The guard's skeleton, its policy, path protection and the shell analyser. Not wired into Claude Code. Requirements: REQ-001, REQ-002, REQ-004, REQ-005, REQ-006, REQ-015, REQ-150, REQ-151. Stories: US1.1, US1.2.

- [ ] **Step 2. Project structure and production configuration skeleton.**
  - `tools/claude-hooks/guard.py`, the entry point. It puts its own folder first on the import path and calls the package.
  - `tools/claude-hooks/sre_guard/`, the package, on the standard library only.
  - `tools/claude-hooks/guard-policy.toml`, the first policy. It holds:
    - the limits;
    - the protected paths: BR1.2's, plus the tools the guard runs (SD-3);
    - the read list and the settings keys;
    - the tool types and the known-tools list: SD-6's, plus Claude Code's task-list tools, which only track work.
  - `pyproject.toml`: pytest's `pythonpath` gains `tools/claude-hooks`, so tests import `sre_guard`.
  - `Makefile`: `tools/claude-hooks` joins `PYTHON_SOURCES`, so Ruff and mypy cover it. A `test-u2` target runs `uv run pytest tests/u2 -q`.
  - `tests/u2/`, with `conftest.py` (a temporary home, project root and policy) and `req-ids.txt`.
- [ ] **Step 3. Verify the test runner and record the exact unit-scoped command.** `uv run pytest tests/u2 -q` runs and collects the folder. The command goes in `unit-test-instructions.md`.
- [ ] **Step 4. Data model, implement.** `sre_guard/model.py` holds frozen dataclasses for the entities in `entities.md`:
  - ToolCallRequest, CommandSegment, GuardDecision, GuardAuditRecord and SessionIdentityVerdict;
  - the policy types: GuardPolicy, PathPattern, McpToolRef, VerbFamily, CloudCliReadModel, CredentialSelector, ReadOnlyIdentityRef and AgentIdentityRef.
- [ ] **Step 5. Data model, write and run its tests.** `tests/u2/test_model.py`: construction, immutability and validation of each type.
- [ ] **Step 6. Data access, implement.**
  - **`sre_guard/policy.py`** loads `guard-policy.toml` with `tomllib`. It rejects unknown keys, wrong types, missing sections, and paths that are neither absolute nor `~`-relative.
  - **`sre_guard/audit.py`** writes one JSON line per block in a single append-mode write. The line holds the time, the tool type, the rule, and the MCP server and tool, nothing else (BR5.3, SD-9). A failed write leaves the block standing and notes it on standard error.
- [ ] **Step 7. Data access, write and run its tests.** `test_policy.py` and `test_audit.py` cover:
  - a valid policy, and each kind of invalid policy;
  - the line's shape, with no arguments or content in it;
  - a failed write.
- [ ] **Step 8. Business logic, implement.**
  - **`sre_guard/paths.py`** applies SD-3's normalisation to both sides of every comparison: `~`, the working directory, `.` and `..`, links, the nearest existing parent, and case folding.
  - **`sre_guard/shell.py`** is SD-4's analyser.
    - It tokenises with `shlex`, punctuation characters on.
    - A state machine handles `$(...)`, backticks, `sh -c`, `bash -c`, `zsh -c` and `eval`; heredocs and here-strings; the wrappers; `cd`, `pushd` and `popd`; assignments earlier in the command; and globs.
    - Nesting deeper than 5, input over 64 KiB, or a construct it does not model gives `unparsed-command` (BR5.2).
  - **`sre_guard/rules_paths.py`** blocks:
    - file-edit calls on protected paths (BR1.1);
    - shell segments that name a protected path, unless they are a known read (BR1.3);
    - the settings keys `disableAllHooks` and `allowManagedHooksOnly`.
  - **`sre_guard/tools.py`** dispatches by tool type (SD-6).
    - Shell: `Bash`, and `Monitor`'s `command`.
    - File edit: `Write`, `Edit`, `MultiEdit` and `NotebookEdit`.
    - MCP: any `mcp__` name.
    - Any other tool must be on the known-tools list.
    - Denied outright: an `Agent` call that asks for a remote run, and `Monitor`'s WebSocket form.
- [ ] **Step 9. Business logic, write and run its tests.**
  - `test_paths.py`, `test_shell.py`, `test_rules_paths.py` and `test_tools.py` hold the blocked and allowed cases of their rules, including:
    - every spelling of a protected path;
    - writes reached through `cd`, variables and globs;
    - heredocs fed to a shell, and interpreter inline code;
    - the parser's limits.
  - `test_rule_coverage.py`, the meta-test: every rule the policy names has at least one blocked and one allowed case (BR6.4).
- [ ] **Step 10. Endpoint, implement.**
  - **`sre_guard/hookio.py`** reads at most 1 MiB of standard input, parses the JSON and checks its fields (SD-14). It writes the JSON deny with the rule's fixed reason and the way forward (BR5.4).
  - **`sre_guard/selfcheck.py`** requires uv-managed CPython 3.13, started with `-I` and `-S` (REQ-005.2).
  - **`sre_guard/main.py`** runs SD-2's sequence: the 10-second deadline, the self-check, the input, the policy, dispatch and audit. Any exception gives a deny (BR5.1), and an allow prints nothing.
- [ ] **Step 11. Endpoint, write and run its tests.**
  - `test_hookio.py` and `test_selfcheck.py`.
  - **`test_main.py`** runs the hook process for real. It copies `guard.py`, the package and a test policy into a temporary folder and feeds that copy hook inputs: an allow, each kind of block, bad input, a broken policy and the deadline. No setting outside the guard's files can point it at another policy.
  - **`test_benchmark.py`** runs a fixed corpus of ordinary commands through the hook process. It fails above 100 ms at the 95th percentile, or above 300 ms on CI runners (REQ-005.3).
- [ ] **Step 12. Environment and build configuration.** `methodology-checks.yml` gains a `guard-tests` job beside today's `pr-evidence` job.
  - It installs uv with the same pinned action, version and checksum as `python-quality.yml`.
  - It runs `uv run pytest tests/u2 -q` and `test-guard.sh`.
  - It has `contents: read`, no cloud access, and actions pinned by commit SHA.
- [ ] **Step 13. Documentation and traceability.** A section on the new guard goes in `tools/claude-hooks/README.md`, marked as not yet wired. `tests/u2/req-ids.txt` lists the requirements this PR's tests cite.

### PR 2: `feat/REQ-010-guard-command-rules`

The command rules, the identity checks and the MCP allowlist. Still not wired. Requirements: REQ-003, REQ-010, REQ-011, REQ-012. Stories: US1.2, US1.4, US1.5.

- [ ] **Step 14. Data access, implement.**
  - **`sre_guard/verdicts.py`** is SD-7's verdict store.
    - Files live in `~/Library/Caches/sre-lab-guard/`, at mode 0700, one per session and provider, each created exclusively at 0600.
    - A file is trusted only when you own it, its mode is 0600 and its session ID matches.
    - It holds the status, the time, the credential files' latest change time and a reason code, and is replaced by an atomic rename (BR4.7, BR4.8).
  - **`sre_guard/identity.py`** runs `aws sts get-caller-identity` and `gh api user` by the absolute paths the policy names, each with a 3-second timeout.
    - A timeout or a network error is transient.
    - Missing, expired or rejected credentials give `none` (BR4.1, BR4.2, BR4.5).
- [ ] **Step 15. Data access, write and run its tests.** `test_verdicts.py` and `test_identity.py`. The fake CLIs are executables in a temporary folder that a test policy names by absolute path, so nothing reaches AWS or GitHub. The tests cover:
  - confirmed, none and transient verdicts, and a timeout;
  - a store that cannot be written;
  - a planted verdict file with the wrong owner, mode or session;
  - a re-check after a credential file changes.
- [ ] **Step 16. Business logic, implement.**
  - **`sre_guard/rules_verbs.py`** holds the verb families of BR3.1 to BR3.5 and BR3.7, skipping each family's global flags from a table. It applies SD-4's dry-run rule: a segment is exempt only when every `--dry-run` among its own flags is bare, `client` or `server`.
  - **`sre_guard/rules_aws.py`** applies SD-5's three checks: a reviewed service, not on the deny table, and a read operation. `--profile` must be the read-only profile and `--endpoint-url` is blocked (BR3.6). Every `az` segment is blocked (BR3.8).
  - **`sre_guard/rules_credentials.py`** blocks SD-7's credential selection, GitHub identity switching, git credential settings and helpers, and Keychain reads (BR4.4, BR4.6).
  - **`sre_guard/rules_mcp.py`** requires the server, its source and the tool all to be on the allowlist, by exact name (BR2.1, BR2.2). AWS MCP tools also need the read-only identity (BR2.3).
  - **`main.py`** gates every AWS or GitHub use on the session's verdict (BR4.1, BR4.3, BR4.5).
  - **The policy gains:**
    - the verb families;
    - the AWS service list and deny table;
    - the credential selectors;
    - the first MCP allowlist, with the project's read tools only, which this PR's review checks one by one.
- [ ] **Step 17. Business logic, write and run its tests.**
  - `test_rules_verbs.py`, `test_rules_aws.py`, `test_rules_credentials.py` and `test_rules_mcp.py` hold blocked and allowed cases for every rule. They include one case for each bypass form of REQ-010.1: global flags, chains, nesting, wrappers, heredocs fed to a shell, and each dry-run form.
  - `test_guard_bash_parity.py` holds `test-guard.sh`'s 26 cases. The new guard must decide them the same way, except where the design is stricter, as with `--dry-run` values.
  - The meta-test now covers every rule.
- [ ] **Step 18. Endpoint, write and run its tests.** `test_main.py` gains identity-gated calls through the hook process, using the fake CLIs.
- [ ] **Step 19. Documentation and traceability.** The README section and `req-ids.txt` grow to match.

### PR 3: `feat/REQ-013-iam-simulation-role`

The simulation role and its check. Requirements: REQ-013, REQ-152. Story: US1.4.

- [ ] **Step 20. Environment and build configuration: the role.** `infra/aws/permanent/ci.tf` gains `sre-lab-ci-iam-simulation` (`cicd-pipeline.md` section 4).
  - It trusts the existing OIDC provider for the `guardrail-gate` environment's subject only.
  - Its one permission is `iam:SimulatePrincipalPolicy` on the live read-only role, matched by path and name prefix, never `*`.
  - The plan role is unchanged.
  - `terraform fmt` and `validate` pass, and CI's plan shows one role and its policy.
- [ ] **Step 21. Business logic, implement.** `tools/ci/iam_simulation.py`, with its cases in `tools/ci/iam-simulation-cases.toml`.
  - Expected allows: list and describe actions.
  - Expected denies: secret values, decryption of parameters, KMS decrypt and S3 object reads (BR6.8).
  - It calls the IAM policy simulator through boto3 and fails unless every case matches. It prints no account ID.
- [ ] **Step 22. Business logic, write and run its tests.** `test_iam_simulation.py` uses botocore's Stubber, so no call reaches AWS. It covers every case matching, an allow that is denied, a deny that is allowed, an API error and a missing role ARN.
- [ ] **Step 23. Documentation.** `docs/runbooks/u2-coding-agent-guardrails.md` holds paste-safe commands for your admin terminal:
  - the apply;
  - the `guardrail-gate` environment and its two secrets, created with `gh api`;
  - the `guardrail-change` label;
  - read-backs that name the exact line to send back.

### PR 4: `feat/REQ-007-guardrail-gate`

The privileged gate. Requirements: REQ-007, REQ-008, REQ-009, REQ-013. Stories: US1.3, US1.4.

- [ ] **Step 24. Data access, implement.** `tools/ci/gate_github.py`: a small GitHub REST client on the standard library. It reads the token from the environment, sets timeouts, pages through results and keeps PR text out of logs.
- [ ] **Step 25. Data access, write and run its tests.** `test_gate_github.py` uses a fake opener to cover paging, an error page and a timeout.
- [ ] **Step 26. Business logic, implement.**
  - **`tools/ci/gate_paths.py`** is the `guardrail-paths` check (SD-11).
    - It reads `main`'s protected paths and checks both names of every changed file.
    - It fails closed on a page it cannot read, on a list of 3,000 files, or on a count that differs from `changed_files`.
    - The label counts only when its latest `labeled` event is the owner's (BR6.2).
  - **`tools/ci/gate_settings.py`** is the `settings-wiring` check (`cicd-pipeline.md` section 2). It holds the fixed properties in its own code. It compares the guard command with `main`'s wiring, or with the PR's own when the PR carries your label (BR6.3).
  - **`tools/ci/check_pr_body.py`** comes under Ruff, mypy and coverage, and its excludes leave `pyproject.toml`.
- [ ] **Step 27. Business logic, write and run its tests.**
  - `test_gate_paths.py`:
    - no protected path changed;
    - a protected change without the label;
    - the label added by the agent, and by you;
    - the label removed;
    - a rename out of a protected path, and a deletion;
    - a list at the limit, a count mismatch, and a failed page.
  - `test_gate_settings.py`: REQ-009.1's six fixtures, plus a labelled wiring change.
  - `test_check_pr_body.py`.
- [ ] **Step 28. Endpoint, implement.** `.github/workflows/guardrail-gate.yml` (`cicd-pipeline.md` section 2) has four jobs: `pr-evidence`, `guardrail-paths`, `settings-wiring` and `iam-simulation`.
  - It runs on `pull_request_target` and a daily schedule, and checks out the base branch only.
  - Permissions start at `{}`. Only `iam-simulation` gets `id-token: write`, and only it runs in the environment.
  - Actions are pinned by commit SHA, and runs are grouped per PR.
- [ ] **Step 29. Endpoint, write and run its tests.** `test_workflow_safety.py` lints the real workflow and fixtures that each break one rule:
  - no checkout of a PR ref;
  - no event text inside a `run` script;
  - `id-token: write` on `iam-simulation` only.

### PR 5: `chore/REQ-152-ci-checks-and-pins`

Requirements: REQ-015, REQ-112, REQ-152. Story: US5.2.

- [ ] **Step 30. Business logic, implement.** `tools/ci/check_oidc_only.py` is the `oidc-only` scan of `.github/workflows/` (`cicd-pipeline.md` section 3).
- [ ] **Step 31. Business logic, write and run its tests.** `test_check_oidc_only.py`: a clean tree, a static key as an input, a static key as a variable, a role from an unknown secret, and the two allowed roles.
- [ ] **Step 32. Environment and build configuration.**
  - `methodology-checks.yml` loses its old `pr-evidence` job, which the gate now reports, and gains `oidc-only`. Its checkout is pinned by commit SHA, and it runs on `ubuntu-24.04`.
  - The pin check in `platform-render.yml` stops skipping `methodology-checks.yml`.

### PR 6: `feat/REQ-014-guard-wiring`

The switch-over. Requirements: REQ-005, REQ-009, REQ-014. Stories: US1.1, US1.4.

- [ ] **Step 33. Environment and build configuration: the wiring.** `tools/claude-hooks/settings.hooks.json` gets one catch-all PreToolUse entry with `onFailure: block` and `timeout: 30`.
  - The command starts `/opt/homebrew/bin/uv`.
  - uv runs uv-managed CPython 3.13 with downloads, the project and configuration turned off.
  - It runs `guard.py` with `-I -S` from `$CLAUDE_PROJECT_DIR`.

  This step confirms uv's exact flags (REQ-005.2).
- [ ] **Step 34. Endpoint, implement: the launch script.** `tools/claude-hooks/start-claude.sh`, for bash 3.2 and clean under ShellCheck (SD-8):
  1. It clears the `UV_`, AWS credential and GitHub token variables.
  2. It exports the read-only profile.
  3. It reads the agent's token from the Keychain without echoing it, and exports the agent's login.
  4. It replaces itself with `claude`.
- [ ] **Step 35. Endpoint, write and run its tests.**
  - **`test_start_claude.py`** sources the script in bash with stub commands. It checks what the script exports and clears, that the token never reaches output, and that a failed Keychain read stops the launch.
  - **`test_settings_file.py`** checks the committed `settings.hooks.json` against the fixed properties in `gate_settings.py`.
- [ ] **Step 36. Environment and build configuration: retire the shell guard.**
  - `guard-bash.sh` and `test-guard.sh` are removed. Their cases live on in `test_guard_bash_parity.py`, and `guard-tests` stops running the shell suite.
  - The ShellCheck list in `platform-render.yml` gains `tools/claude-hooks/*.sh`.
- [ ] **Step 37. Documentation.**
  - `tools/claude-hooks/README.md` is rewritten for the new guard.
  - The runbook gains paste-safe commands for your own terminal:
    - the settings install, built in the PR's worktree so that I can commit it with the PR;
    - the machine user, its token, the Keychain entry and git's credential helper (W9);
    - the first launch, and a check that a blocked command is refused and logged;
    - saving the old ruleset and applying the new one;
    - the Actions approval setting, and the read-backs;
    - the check of the schedule's state;
    - W10's recovery and break-glass.

### PR 7: `chore/u2-records`

- [ ] **Step 38. The first PR from the machine user.** It holds u2's AI-DLC records, copied into a worktree byte for byte and scanned, as the records flow does, and merges under today's ruleset (W9 step 6).
  - After it merges, you apply the new ruleset with the runbook's commands (rollout step 9).
  - Then I offer the change to the team practice on approvals. It is written only through AI-DLC's learning step, and only with your yes.

## Traceability to stories

| Story | Acceptance criteria and what they cover | Steps |
|---|---|---|
| US1.1 | AC1.1.1 to AC1.1.5: protected paths, failing closed, the audit line, rule tests | 2, 4 to 13, 33, 36 |
| US1.2 | AC1.2.1 to AC1.2.3: the MCP allowlist and where it lives | 2, 8, 16, 17 |
| US1.3 | AC1.3.1 to AC1.3.4: the label gate, privileged checks from `main`, the settings check | 24 to 29 |
| US1.4 | AC1.4.1 to AC1.4.4: identity checks, the IAM simulation, the launch shell | 14 to 18, 20 to 23, 28, 34, 35, 37, 38 |
| US1.5 | AC1.5.1 to AC1.5.3: blocked verbs, dry runs, AWS reads, the Azure CLI | 16, 17 |
| US5.1 | AC5.1.1: requirements cited by tests | 13, 19 |
| US5.2 | AC5.2.1 to AC5.2.3: coverage and linters, pins, OIDC only | 2, 12, 26, 30 to 32, 36 |

REQ-073 (required checks for every author) and BR7.1 to BR7.3 (the agent's identity and your approval) are met by the ADR (Step 1), the runbook (Steps 23 and 37) and the ruleset you apply after Step 38.
