# Code generation plan: u2-coding-agent-guardrails

## Summary

- Builds: the coding agent's guard (a Python hook that judges every tool call against one policy file, with the Azure CLI on reads only and AWS blocked), the agent's Azure read-only role, the CI gate and its daily role check, the review action on Foundry, the launch and staging scripts, and the CI identities' setup.
- Touches: `tools/claude-hooks/`, `tools/ci/`, `.github/workflows/`, `.github/claude-review/`, `infra/azure/permanent/`, `infra/azure/bootstrap.sh`, `tests/u2/`, `pyproject.toml`, `Makefile`, `docs/runbooks/`, `docs/adr/`.
- Tests: about 250 pytest tests (unit tests per component, blocked and allowed cases for every rule, hook-process and script integration tests, workflow lint tests and a timing benchmark), plus ShellCheck and Terraform `fmt` and `validate`.

## Inputs

This plan builds what these files designed for u2, in their Azure versions of 2026-12-09 and 2026-12-10 (ADR-0013):
- `construction/u2-coding-agent-guardrails/functional-design/`: `functional-spec.md` (W1 to W12), `rules.md` and `entities.md`;
- `construction/u2-coding-agent-guardrails/nfr-requirements/` and `nfr-design/`: `security-design.md` (SD-1 to SD-17) and `logical-components.md` (GC1 to GC17);
- `construction/u2-coding-agent-guardrails/infrastructure-design/cicd-pipeline.md`, whose rollout order (section 6) this plan follows;
- `inception/units-generation/unit-of-work.md`, `inception/contract-design/contract-summary.md` (C11) and `inception/requirements-analysis/requirements.md`.

It replaces the plan of 2026-11-21, which was written for AWS.

## How it is delivered

- **Twelve PRs, in the rollout order of `cicd-pipeline.md` section 6.** Each is on its own branch from an up-to-date `main`, built in a worktree under `build/` (team practice).
- **The build stops at each PR boundary.** I show you what the PR holds, and I commit, push and open it only when you say so. The next PR starts after you merge the last one and run the steps it needs.
- **I apply and install nothing.** You run the Terraform apply, the Entra and GitHub settings commands, the bootstrap script, the settings install and the machine-user setup from your own terminal, with the runbook's commands.
- **PR 0 to PR 9 land before the switch to the agent's identities.** They change workflows, CI scripts or the guard, which the agent's token and the live guard will not allow later. Until then I push with today's credentials. From PR 7 on, `guardrail-paths` is live, so each PR that touches a protected path needs your `guardrail-change` label.
- **The new guard is not wired until PR 9.** Until you install its settings, `guard-bash.sh` stays the hook, unchanged.
- **One change of order from `cicd-pipeline.md`.** The agent's Entra user (rollout step 2) is created after the role's PR (PR 3) merges and before you apply it, because the runbook that creates the user arrives with that PR. The apply still needs the user's object ID, as the design says.
- **Files that were already here.** u2 owns or extends several of them, so it changes them:
  - `tools/claude-hooks/settings.hooks.json` and `tools/claude-hooks/README.md` change.
  - `tools/claude-hooks/guard-bash.sh` and `tools/claude-hooks/test-guard.sh` are removed in PR 9, after their 26 cases move to the new tests in PR 2.
  - `.github/workflows/methodology-checks.yml` changes in PR 1 and PR 7.
  - `tools/ci/check_pr_body.py` comes under Ruff, mypy and coverage in PR 5, with at most formatting changes.
  - `tools/ci/check_plan.py` gains one reviewed exception in PR 3, and `.github/workflows/terraform.yml` one placeholder variable.
  - `infra/azure/permanent/variables.tf` gains one variable in PR 3, and `infra/azure/bootstrap.sh` the two CI identities in PR 4.
  - `tools/ci/check_pins.sh` and `tools/ci/test-check-pins.sh` gain the new workflows and the review action in PR 7.
  - `pyproject.toml` and `Makefile` gain u2's entries.
  - `.claude/settings.json` changes only when you install the new wiring after PR 9.
  - `.mcp.json` stays as it is. The guard denies every MCP tool that is not on its allowlist, so the four AWS servers' tools are all denied while AWS is out of scope (SD-6).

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
- **Data access:** the policy loader, the audit writer, the identity file, the verdict store, the identity command runner, the startup-file scan and the GitHub API client.
- **Business logic:** path protection, the shell analyser, the rules, the plan-check exception and the CI checks.
- **Endpoint:** the hook process, the CI scripts' entry points, the workflows, the launch script and the staging script.

## Steps

### PR 0: `docs/adr-0025-coding-agent-identities`

Requirements: REQ-007, REQ-012, REQ-013, REQ-073, REQ-074. Decisions Q1, Q6, Q7, Q8, Q9 and Q10 of the functional design.

- [x] **Step 1. Documentation: ADR-0025,** from `docs/adr/0000-template.md`, with Context, Decision, Consequences and Alternatives Rejected. It records:
  - the coding agent's two identities: a GitHub machine user with a fine-grained token, and its own Entra user, signed in through its own Azure CLI folder, with a custom read-only role at the subscription;
  - the AWS CLI blocked until Phase 5, and the review action reaching Claude on Foundry through OIDC;
  - the one-approval ruleset with no bypass, the code-owner rule, and every PR opened by the machine user;
  - the staging flow for protected paths (`cicd-pipeline.md` section 9);
  - C11's new check set (open question 2 of `functional-spec.md`, and `cicd-pipeline.md` section 1);
  - the residual risks: scripts that choose credentials in their own code, and a replaced CLI binary, bounded by the read-only identity.

  Rejected: a GitHub App, a bypass list, keeping 0 approvals, the agent using your own Azure sign-in, and wider Graph permissions at the subscription.

### PR 1: `feat/REQ-001-guard-core`

The guard's skeleton, its policy, path protection and the shell analyser. Not wired into Claude Code. Requirements: REQ-001, REQ-002, REQ-004, REQ-005, REQ-006, REQ-015, REQ-150, REQ-151. Stories: US1.1, US1.2.

- [x] **Step 2. Project structure and production configuration skeleton.**
  - `tools/claude-hooks/guard.py`, the entry point. It puts its own folder first on the import path and calls the package.
  - `tools/claude-hooks/sre_guard/`, the package, on the standard library only.
  - `tools/claude-hooks/guard-policy.toml`, the first policy. It holds:
    - the limits;
    - the protected paths: BR1.2's, `guardrail-staging/`'s targets, and the tools the guard runs with their Homebrew folders and uv's managed Python folder (SD-3);
    - the credential stores: `~/.azure/`, the agent's default folder `~/.config/sre-lab-agent/`, `~/.aws/credentials`, `~/.aws/sso/cache/` and `~/.config/gh/`;
    - the read list and the settings keys;
    - the tool types and the known-tools list of SD-6.
  - `pyproject.toml`: pytest's `pythonpath` gains `tools/claude-hooks`, so tests import `sre_guard`.
  - `Makefile`: `tools/claude-hooks` joins `PYTHON_SOURCES`, so Ruff and mypy cover it. A `test-u2` target runs `uv run pytest tests/u2 -q`.
  - `tests/u2/`, with `conftest.py` (a temporary home, project root and policy) and `req-ids.txt`.
- [x] **Step 3. Verify the test runner and record the exact unit-scoped command.** `uv run pytest tests/u2 -q` runs and collects the folder. The command goes in `unit-test-instructions.md`.
- [x] **Step 4. Data model, implement.** `sre_guard/model.py` holds frozen dataclasses for the guard's entities in `entities.md`:
  - ToolCallRequest, CommandSegment, GuardDecision, GuardAuditRecord and SessionIdentityVerdict;
  - the policy types: GuardPolicy, PathPattern, McpToolRef, VerbFamily, CloudCliReadModel, SecretReadRef, CredentialSelector, ReadOnlyIdentityRef and AgentIdentityRef.

  The CI-side entities live with the CI scripts in PR 5 and PR 6.
- [x] **Step 5. Data model, write and run its tests.** `tests/u2/test_model.py`: construction, immutability and validation of each type.
- [x] **Step 6. Data access, implement.**
  - **`sre_guard/policy.py`** loads `guard-policy.toml` with `tomllib`. It rejects unknown keys, wrong types, missing sections, and paths that are neither absolute nor `~`-relative.
  - **`sre_guard/audit.py`** writes one JSON line per block in a single append-mode write. The line holds the time, the tool type, the rule, and the MCP server and tool, nothing else (SD-9). A failed write leaves the block standing and notes it on standard error.
- [x] **Step 7. Data access, write and run its tests.** `test_policy.py` and `test_audit.py` cover:
  - a valid policy, and each kind of invalid policy;
  - the line's shape, with no arguments or content in it;
  - a failed write.
- [x] **Step 8. Business logic, implement.**
  - **`sre_guard/paths.py`** applies SD-3's normalisation to both sides of every comparison: `~`, the working directory, `.` and `..`, links, the nearest existing parent, and case folding.
  - **`sre_guard/shell.py`** is SD-4's analyser.
    - It tokenises with `shlex`, punctuation characters on.
    - A state machine handles `$(...)`, backticks, `sh -c`, `bash -c`, `zsh -c` and `eval`; heredocs and here-strings; the wrappers; `cd`, `pushd` and `popd`; assignments earlier in the command; and globs.
    - Nesting deeper than 5, input over 64 KiB, or a construct it does not model gives `unparsed-command` (BR5.2).
  - **`sre_guard/rules_paths.py`** blocks:
    - file-edit calls on protected paths (BR1.1);
    - shell segments that name a protected path, unless they are a known read (BR1.3);
    - any segment that names a credential store, known reads included (BR1.5, REQ-002.1);
    - the settings keys `disableAllHooks` and `allowManagedHooksOnly`.
  - **`sre_guard/tools.py`** dispatches by tool type (SD-6).
    - Shell: `Bash`, and `Monitor`'s `command`.
    - File edit: `Write`, `Edit`, `MultiEdit` and `NotebookEdit`.
    - MCP: any `mcp__` name.
    - Any other tool must be on the known-tools list.
    - Denied outright: an `Agent` call that asks for a remote run, and `Monitor`'s WebSocket form.
- [x] **Step 9. Business logic, write and run its tests.**
  - `test_paths.py`, `test_shell.py`, `test_rules_paths.py` and `test_tools.py` hold the blocked and allowed cases of their rules, including:
    - every spelling of a protected path and of a credential store;
    - writes reached through `cd`, variables and globs;
    - heredocs fed to a shell, and interpreter inline code;
    - the parser's limits.
  - `test_rule_coverage.py`, the meta-test: every rule the policy names has at least one blocked and one allowed case (BR6.4).
- [x] **Step 10. Endpoint, implement.**
  - **`sre_guard/hookio.py`** reads at most 1 MiB of standard input, parses the JSON and checks its fields (SD-14). It writes the JSON deny with the rule's fixed reason and the way forward (BR5.4).
  - **`sre_guard/selfcheck.py`** requires uv-managed CPython 3.12, started with `-I` and `-S` (REQ-005.2).
  - **`sre_guard/main.py`** runs SD-2's sequence: the 10-second deadline, the self-check, the input, the policy, dispatch and audit. Any exception gives a deny (BR5.1), and an allow prints nothing.
- [x] **Step 11. Endpoint, write and run its tests.**
  - `test_hookio.py` and `test_selfcheck.py`.
  - **`test_main.py`** runs the hook process for real. It copies `guard.py`, the package and a test policy into a temporary folder and feeds that copy hook inputs: an allow, each kind of block, bad input, a broken policy and the deadline. No setting outside the guard's files can point it at another policy.
  - **`test_benchmark.py`** runs a fixed corpus of ordinary commands through the hook process. It fails above 100 ms at the 95th percentile, or above 300 ms on CI runners (REQ-005.3).
- [x] **Step 12. Environment and build configuration.** `methodology-checks.yml` gains a `guard-tests` job beside today's `pr-evidence` job.
  - It installs uv with the same pinned action, version and checksum as `python-quality.yml`, and CPython 3.12.
  - It runs `uv run pytest tests/u2 -q` and `test-guard.sh`.
  - It has `contents: read`, no cloud access, actions pinned by commit SHA, and runs on `ubuntu-24.04`.
- [x] **Step 13. Documentation and traceability.** A section on the new guard goes in `tools/claude-hooks/README.md`, marked as not yet wired. `tests/u2/req-ids.txt` lists the requirements this PR's tests cite.

### PR 2: `feat/REQ-010-guard-command-rules`

The command rules, the identity checks and the MCP allowlist. Still not wired. Requirements: REQ-003, REQ-010, REQ-011, REQ-012. Stories: US1.2, US1.4, US1.5.

- [x] **Step 14. Data access, implement.**
  - **`sre_guard/identity_file.py`** reads `~/.config/sre-lab-guard/identity.toml`. It trusts the file only when you own it, its mode is 0600, and its values have the expected shapes: an absolute folder path, two GUIDs and a GitHub login (SD-7). Otherwise it reports `identity-file`.
  - **`sre_guard/verdicts.py`** is SD-7's verdict store.
    - Files live in `~/Library/Caches/sre-lab-guard/`, at mode 0700, one per session and provider, each created exclusively at 0600.
    - A file is trusted only when you own it, its mode is 0600 and its session ID matches.
    - It holds the status, the time, the watched files' latest change time and a reason code, never an identity, an ID or a token. It is replaced by an atomic rename (BR4.7, BR4.8).
  - **`sre_guard/environment.py`** reads the shell startup files as text and the guard's own environment, and reports `startup-file-selector` or `env-selector` when a listed variable appears (SD-7, REQ-012.3).
  - **`sre_guard/identity.py`** runs the identity commands by the absolute paths the policy names, with a fixed argument list and a 3-second timeout each.
    - **Azure.** It first compares `AZURE_CONFIG_DIR`, resolved, with the identity file's folder. It then runs `az account get-access-token --output json` with `AZURE_CORE_COLLECT_TELEMETRY=no` and `AZURE_CORE_ONLY_SHOW_ERRORS=yes` added. It decodes the token's payload in memory (base64url, then JSON) and keeps only the result of comparing `oid`, `tid` and the delegated-scope claim with the identity file. The token and the error text are dropped at once; only the exit status and a classification of the error output are kept.
    - **GitHub.** `gh api user --jq .login`, compared with the identity file's login.
    - **AWS.** `aws sts get-caller-identity`, dormant while the policy's `awsEnabled` switch is off.
    - A timeout, a network error, throttling or a service error is transient. Missing, expired or refused credentials give `none` (BR4.1, BR4.2, BR4.5).
- [x] **Step 15. Data access, write and run its tests.** `test_identity_file.py`, `test_verdicts.py`, `test_environment.py` and `test_identity.py`. The fake CLIs are executables in a temporary folder that a test policy names by absolute path, so nothing reaches Azure, AWS or GitHub. A fake `az` prints a token that the test builds from made-up claims. The tests cover:
  - confirmed, other, none and transient verdicts, and a timeout;
  - a service principal's token, a wrong object ID, a wrong tenant and a wrong folder;
  - a token or error text that never reaches a verdict file, the audit line or the hook's output;
  - an identity file with the wrong owner, mode or shape;
  - a store that cannot be written, and a planted verdict file with the wrong owner, mode or session;
  - a startup file that names a listed variable, and one that names it only in a comment;
  - a re-check after a watched file changes.
- [x] **Step 16. Business logic, implement.**
  - **`sre_guard/rules_verbs.py`** holds the verb families of BR3.1 to BR3.5 and BR3.7, skipping each family's global flags from a table. It applies SD-4's dry-run rule: a segment is exempt only when every `--dry-run` among its own flags is bare, `client` or `server`.
  - **`sre_guard/rules_azure.py`** is SD-5's read model: the command words up to the first flag; a flag before them, an unresolved expansion, a response file or `--debug` blocks; then the three checks in order, not a secret read, a read, and `az rest` only as an ARM GET with its few allowed flags (BR3.8, REQ-011.2).
  - **`sre_guard/rules_aws.py`** blocks every `aws` segment as `aws-not-in-scope` while `awsEnabled` is off (BR3.9, REQ-011.3). The read model of 2026-11-21 stays behind the switch.
  - **`sre_guard/rules_credentials.py`** blocks SD-7's credential selection: the listed variables in every form that sets, exports or unsets them; the Azure, AWS and GitHub sign-in commands and credential flags; git's credential settings and helpers; and the Keychain reads (BR4.4, BR4.6).
  - **`sre_guard/rules_mcp.py`** requires the server, its source and the tool all to be on the allowlist, by exact name. A tool marked as calling AWS is blocked while AWS is off; one marked as calling Azure passes only after the Azure identity check (BR2.1 to BR2.3).
  - **`main.py`** gates the first Azure read and every GitHub use of a session on that provider's verdict (BR4.1, BR4.3, BR4.5).
  - **The policy gains:**
    - the verb families;
    - the Azure read model: the `secretReads` list, the secret words, the read verbs, the named reads and the `az rest` flags;
    - the dormant AWS service list and deny table, and `awsEnabled = false`;
    - the credential selectors, the reviewed `allowedCloudVariables` and the startup files;
    - the first MCP allowlist: `context7`'s two documentation tools, which call no cloud. This PR's review checks the list one by one.
- [x] **Step 17. Business logic, write and run its tests.**
  - `test_rules_verbs.py`, `test_rules_azure.py`, `test_rules_aws.py`, `test_rules_credentials.py` and `test_rules_mcp.py` hold blocked and allowed cases for every rule. They include:
    - one case for each bypass form of REQ-010.1: global flags, chains, nesting, wrappers, heredocs fed to a shell, and each dry-run form;
    - every `secretReads` entry, each secret word inside a longer word, `--debug`, a flag before the command words, and each `az rest` form;
    - the dormant AWS rules, run against a test policy that switches `awsEnabled` on (REQ-015.1).
  - `test_guard_bash_parity.py` holds `test-guard.sh`'s 26 cases. The new guard must decide them the same way, except where the design is stricter: `--dry-run` values, and every `aws` command now that AWS is out of scope.
  - The meta-test now covers every rule.
- [x] **Step 18. Endpoint, write and run its tests.** `test_main.py` gains identity-gated calls through the hook process, using the fake CLIs: an Azure read before and after a confirmed verdict, a GitHub call with another login, and a recheck after a watched file changes.
- [x] **Step 19. Documentation and traceability.** The README section and `req-ids.txt` grow to match.

### PR 3: `feat/REQ-013-agent-read-only-role`

The agent's read-only role, its assignment and the plan-check exception. Requirements: REQ-013, REQ-102, REQ-152. Story: US1.4.

- [x] **Step 20. Confirm the operation names.** For each Azure operation in `cicd-pipeline.md` section 5's table, a read of its provider's operations (`az provider operation show`) confirms the name. A name that does not exist is dropped. The PR lists the result. If this session has no Azure sign-in for that read, the runbook gives you the command and the PR waits for the lines it prints.
- [x] **Step 21. Environment and build configuration: the role.**
  - `infra/azure/permanent/coding_agent_role.tf` holds `azurerm_role_definition.coding_agent_read_only`, named `sre-lab-coding-agent-read-only`: `actions = ["*/read"]`, `not_actions` from the confirmed table, no data actions, and the subscription as its only assignable scope. It also holds `azurerm_role_assignment.coding_agent_read_only` at the subscription, with principal type `User` and the principal ID from `var.coding_agent_object_id`. The file keeps the fixed, literal shape that `read-only-role`'s parser expects (SD-11 step 1).
  - `infra/azure/permanent/variables.tf` gains `coding_agent_object_id`, with no default and a GUID validation.
  - `.github/workflows/terraform.yml` gains `TF_VAR_coding_agent_object_id` with the zero GUID, beside the other placeholders.
  - `terraform fmt -check` and `validate` pass, and CI's plan shows one role definition and one assignment.
- [x] **Step 22. Business logic, implement.** `tools/ci/check_plan.py`'s `role-scope` rule gains the one exception of `cicd-pipeline.md` section 5, written in the rule's own code. It accepts the subscription-wide assignment only when all of these hold: the address and root, the subscription scope, the role definition reference, that definition's actions all ending in `/read` with no data actions and the subscription as its only assignable scope, and principal type `User`.
- [x] **Step 23. Business logic, write and run its tests.** `tests/u2/test_check_plan_role_exception.py` builds plan JSON fixtures: the exact accepted case, then each condition failing on its own, another wide assignment, and the same address in another root. u1's `test_check_plan.py` and `test_terraform_inputs.py` stay green.
- [x] **Step 24. Documentation.** `docs/runbooks/u2-coding-agent-guardrails.md` begins, with paste-safe commands for your own terminal and read-backs that name the exact line to send back:
  - rollout step 2: the agent's Entra user, its first password into your Keychain, its MFA, and a read-back that it is a member user in no group and with no directory role;
  - rollout step 3: approving the PR's plan run, and the apply from `infra/azure/permanent` with `TF_VAR_coding_agent_object_id` read from Entra into the environment, never printed;
  - rollout step 4: the agent's Azure CLI folder at 0700, its device-code sign-in with `AZURE_CONFIG_DIR` set for that command only, the identity file at 0600, and AC1.4.3's checks: a lab list works, and a Key Vault secret read and a blob read with `--auth-mode login` are refused by Azure;
  - one run of the guard's Azure identity check from your terminal, printing only the verdict, whether the delegated-scope claim was present and the time taken, with the token cached and after a refresh (SD-7, SD-15).

### PR 4: `feat/REQ-013-ci-identities`

The role-check and review identities. Requirements: REQ-013, REQ-074, REQ-152. Stories: US1.4, US4.10.

- [x] **Step 25. Environment and build configuration.** `infra/azure/bootstrap.sh` gains the two identities of SD-17, in the same way as the plan identity, for bash 3.2 and clean under ShellCheck:
  - it checks the `guardrail-checks` environment (deployment branches limited to `main`) and the `claude-review` environment first, and stops with a message when one is wrong;
  - it creates each app and service principal with no secret and no certificate, and one federated credential for its environment;
  - it creates the custom role `sre-lab-ci-role-check-reader` with the two Authorization reads, and assigns it at the management group above the subscription. If that group is the tenant's root and the assignment is refused, it stops and names the one-time elevation;
  - it grants the role-check identity Graph's `GroupMember.Read.All` and `RoleManagement.Read.Directory`, for your admin consent, and the review identity Cognitive Services User on the Foundry resource;
  - it stores the three IDs in each environment's secrets with `gh secret set --env`, and `ANTHROPIC_FOUNDRY_RESOURCE` in `claude-review`'s;
  - a re-run repairs a missing credential or role and changes nothing else.
- [x] **Step 26. Endpoint, write and run its tests.** `tests/u2/test_bootstrap_identities.py` runs the script with fake `az` and `gh` executables first on `PATH`, which record their arguments. It covers the order of the calls, a stop on each wrong environment, the root-group refusal, a re-run that creates nothing twice, and no secret or certificate ever requested.
- [x] **Step 27. Documentation.** The runbook gains rollout step 5:
  - the two environments and the three labels, created with `gh api` and `gh label create`;
  - the run of `bootstrap.sh`, then a read-back of both environments and their secret names;
  - the one-time elevation, only if the script asks for it, then its removal and a read-back at the root scope that shows no User Access Administrator assignment for you;
  - a read-back of what the Foundry resource holds. If it holds anything beyond the Claude deployments, the step stops there, because Cognitive Services User would reach it too (SD-16), and you decide on the narrower role first.

### PR 5: `feat/REQ-007-guardrail-gate`

The privileged gate's PR checks. Requirements: REQ-007, REQ-008, REQ-009. Story: US1.3.

- [x] **Step 28. Data access, implement.** `tools/ci/gate_github.py`: a small GitHub REST client on the standard library. It reads the token from the environment, sets timeouts, pages through results and keeps PR text out of logs. PullRequestFacts, LabelEvent and CheckOutcome are its data types.
- [x] **Step 29. Data access, write and run its tests.** `test_gate_github.py` uses a fake opener to cover paging, an error page and a timeout.
- [x] **Step 30. Business logic, implement.**
  - **`tools/ci/gate_paths.py`** is the `guardrail-paths` check (SD-11).
    - It reads `main`'s protected paths and checks both names of every changed file.
    - It fails closed on a page it cannot read, on a list of 3,000 files, or on a count that differs from `changed_files`.
    - The label counts only when its latest `labeled` event is the owner's (BR6.2).
    - It fails while the PR holds `guardrail-staging/` (SD-13).
  - **`tools/ci/gate_settings.py`** is the `settings-wiring` check (`cicd-pipeline.md` section 2). It holds the fixed properties in its own code. It compares the guard command with `main`'s wiring, or with the PR's own when the PR carries your label (BR6.3).
  - **`tools/ci/check_pr_body.py`** comes under Ruff, mypy and coverage, and its excludes leave `pyproject.toml`.
- [x] **Step 31. Business logic, write and run its tests.**
  - `test_gate_paths.py`:
    - no protected path changed;
    - a protected change without the label;
    - the label added by the agent, and by you;
    - the label removed;
    - a rename out of a protected path, and a deletion;
    - a PR still holding `guardrail-staging/`;
    - a list at the limit, a count mismatch, and a failed page.
  - `test_gate_settings.py`: REQ-009.1's six fixtures, plus a labelled wiring change.
  - u1's `test_check_pr_body.py` stays green.
- [x] **Step 32. Endpoint, implement.** `.github/workflows/guardrail-gate.yml` (`cicd-pipeline.md` section 2) with three jobs: `pr-evidence`, `guardrail-paths` and `settings-wiring`.
  - It runs on `pull_request_target` and checks out the base branch only, with `persist-credentials: false`.
  - Permissions start at `{}`; each job asks for `contents: read` and `pull-requests: read`.
  - Actions are pinned by commit SHA, runs are grouped per PR, and PR data reaches the scripts only through environment variables.
- [x] **Step 33. Endpoint, write and run its tests.** `test_workflow_safety.py` lints the real workflow and fixtures that each break one rule:
  - no checkout of a PR ref;
  - no event text inside a `run` script;
  - no permission beyond what each job needs.

### PR 6: `feat/REQ-013-read-only-role-check`

The daily role check and the drift issue. With your label. Requirements: REQ-013, REQ-152. Story: US1.4.

- [x] **Step 34. Business logic, implement.**
  - **`tools/ci/check_read_only_role.py`** is SD-11's `read-only-role`. ReadOnlyRoleFacts and RoleAssignmentFact are its data types.
    - Step 1: a narrow parser of the role's Terraform text, which fails as `role-text-unreadable` on any other shape, then the role checks, including every `secretReads` operation in `not_actions`.
    - Step 3: the live reads through `az rest` GET calls with a fixed argument list: the definition, the assignments at the subscription and below, those at each management group above, the user's group memberships, its directory roles and its eligible directory roles. Only Graph's licence error counts as "no eligible roles can exist", and the output says so; any other error fails.
    - It prints pass or findings from the fixed vocabulary only, never an ID, a name or PR text, and writes the findings to the job's output.
  - **`tools/ci/report_drift.py`** opens, comments on or closes the one issue labelled `guardrail-drift`, through `gate_github.py`, with text built only from the date, the vocabulary and the run's link.
- [x] **Step 35. Business logic, write and run its tests.** `test_check_read_only_role.py` uses Terraform text fixtures and a fake `az rest` runner to cover each finding, the licence answer, another Graph error, a missing environment secret and a pass. `test_report_drift.py` uses a fake opener to cover opening, commenting, closing, a cancelled role check, and a finding outside the vocabulary.
- [x] **Step 36. Endpoint, implement.** `guardrail-gate.yml` gains:
  - `read-only-role` in the `guardrail-checks` environment, with `id-token: write`, signing in with `azure/login` pinned by SHA;
  - `report-drift`, which needs it, runs whatever its result on the schedule and on a manual run, with `issues: write` alone and no checkout;
  - a daily `schedule` and `workflow_dispatch`, on which the PR jobs skip.
- [x] **Step 37. Endpoint, write and run its tests.** `test_workflow_safety.py` grows: `id-token: write` on `read-only-role` only, `issues: write` on `report-drift` only, and only `read-only-role` in an environment.
- [x] **Step 38. Documentation.** The runbook gains rollout step 6: the manual run, and the three planted violations, an assignment at the management group, one at a resource group and a group membership, each added, checked with a manual run, and removed, with a last manual run that passes and closes the issue.

### PR 7: `chore/REQ-152-ci-checks-and-pins`

With your label. Requirements: REQ-015, REQ-112, REQ-152. Story: US5.2.

- [x] **Step 39. Business logic, implement.** `tools/ci/check_oidc_only.py` is the `oidc-only` scan of `.github/workflows/` (SD-12): the secret credentials it refuses, `azure/login` outside the three environments, and a job whose environment does not match its purpose.
- [x] **Step 40. Business logic, write and run its tests.** `test_check_oidc_only.py`: a clean tree, each refused credential form, `azure/login` without an environment, `guardrail-checks` on another job, and the three allowed jobs.
- [x] **Step 41. Environment and build configuration.**
  - `methodology-checks.yml` loses its old `pr-evidence` job, which the gate now reports, and gains `oidc-only`. Its checkout is pinned by commit SHA, and it runs on `ubuntu-24.04`.
  - `check_pins.sh` covers the new workflows and stops skipping `methodology-checks.yml`; `test-check-pins.sh` gains a case for each.

### PR 8: `feat/REQ-074-claude-review`

The review action. With your label. Requirements: REQ-073, REQ-074, REQ-112, REQ-130. Story: US4.10.

- [x] **Step 42. Confirm the action's interface.** At the pinned commit of `anthropics/claude-code-action`, its `action.yml` gives the exact inputs for Foundry, the model, the token, the tools and the turn cap, and the CLI option that turns off project settings. Read from GitHub, not guessed.
- [x] **Step 43. Business logic, implement.** `tools/ci/review_usage.py` reads the action's execution output and writes to the job summary only the turns and the input, output and cache tokens (SD-16). ReviewActionPolicy's values sit in the workflow and are checked by Step 46.
- [x] **Step 44. Business logic, write and run its tests.** `test_review_usage.py`: a normal output, a missing file, a run that failed, and an output that holds prompt text, which never reaches the summary.
- [x] **Step 45. Endpoint, implement.**
  - `.github/workflows/claude-review.yml` (`cicd-pipeline.md` section 4): the triggers and condition, the concurrency group, `timeout-minutes: 10`, the `claude-review` environment and its three permissions; a checkout of the PR's base commit with `persist-credentials: false`; a step that writes the PR's diff and changed files with `gh pr diff` to the runner's temporary folder; `azure/login` and the action, both pinned by SHA, with the settings Step 42 confirmed, project settings off, `--max-turns 10` and no allowed bots; and the usage step, run whatever the result.
  - `.github/claude-review/prompt.md`: the fixed review instructions, which point the reviewer at the diff files and ask for comments only. If the prompt is missing from `main`'s checkout, the job stops with that message.
- [x] **Step 46. Endpoint, write and run its tests.** `test_review_workflow.py` lints the real workflow: no checkout of the PR head, the base commit checked out, the diff written outside the workspace, project settings off, the exact permissions, the environment, the concurrency, the timeout, the turn cap, the model and the empty bot list.
- [x] **Step 47. Documentation.** The runbook gains rollout step 8: the first real review on the next PR, the throwaway PR with a planted hook and `CLAUDE.md` line that must show in neither the log nor the comment, the read of the job summary's tokens, and `gh workflow disable claude-review.yml` for rollback.

### PR 9: `feat/REQ-014-guard-wiring`

The switch-over. With your label. Requirements: REQ-005, REQ-007, REQ-009, REQ-012, REQ-014. Stories: US1.1, US1.3, US1.4.

- [x] **Step 48. Environment and build configuration: the wiring.** `tools/claude-hooks/settings.hooks.json` gets one catch-all PreToolUse entry with `onFailure: block` and `timeout: 30` (SD-10).
  - The command starts `/opt/homebrew/bin/uv`.
  - uv runs uv-managed CPython 3.12 with downloads, the project and configuration turned off.
  - It runs `guard.py` with `-I -S` from `$CLAUDE_PROJECT_DIR`.

  This step confirms uv's exact flags (REQ-005.2).
- [x] **Step 49. Endpoint, implement: the two scripts,** for bash 3.2 and clean under ShellCheck.
  - **`tools/claude-hooks/start-claude.sh`** (SD-8):
    1. It clears every `UV_`, AWS, `AZURE_` and `ARM_` variable, and `GH_TOKEN`, `GITHUB_TOKEN` and `GH_CONFIG_DIR`.
    2. It reads the agent's Azure CLI folder from the identity file, stops if the file or the folder is missing, not yours, or readable by others, and exports it as `AZURE_CONFIG_DIR`.
    3. It reads the agent's GitHub token from the Keychain, under the fixed service name, straight into `GH_TOKEN`, without echoing it.
    4. It replaces itself with `claude`.
  - **`tools/claude-hooks/land-staged.sh`** (SD-13): on the PR's branch, it copies each file under `guardrail-staging/` to the same relative path, removes the staging folder, and shows what changed. It refuses a path that leaves the repository, and stops when there is nothing staged.
- [x] **Step 50. Endpoint, write and run its tests.**
  - **`test_start_claude.py`** sources the script in bash with stub commands. It checks what the script exports and clears, that the token never reaches output, and that a missing or insecure identity file or folder, or a failed Keychain read, stops the launch.
  - **`test_land_staged.py`** runs the script in a temporary Git repository: files land in place, the staging folder goes, an escaping path is refused, and an empty staging folder stops it.
  - **`test_settings_file.py`** checks the committed `settings.hooks.json` against the fixed properties in `gate_settings.py`.
- [x] **Step 51. Environment and build configuration: retire the shell guard.**
  - `guard-bash.sh` and `test-guard.sh` are removed. Their cases live on in `test_guard_bash_parity.py`; `guard-tests` and the Makefile's `shell-test` stop running the shell suite.
  - ShellCheck already covers every tracked `.sh` file, the two new scripts included.
- [x] **Step 52. Documentation.**
  - `tools/claude-hooks/README.md` is rewritten for the new guard.
  - The runbook gains, as paste-safe commands for your own terminal:
    - rollout step 9: the machine user, its token, the Keychain entry and git's credential helper (W9), with a read-back of the login;
    - rollout step 10: finding and removing listed variables from your shell startup files, the settings install, the first launch with `start-claude.sh`, and the checks: a blocked command refused and logged, `az group list` as the agent, and `az keyvault secret show` refused by the guard;
    - rollout step 12: saving the current ruleset, applying the new one, the Actions approval setting, and the read-backs;
    - `gh workflow enable guardrail-gate.yml` after a 60-day pause, W10's recovery, the break-glass, and the rollback table of `cicd-pipeline.md` section 7.

### PR 10: `chore/codeowners`

The machine user's first PR. Requirements: REQ-007. Stories: US1.3, US1.4.

- [x] **Step 53. The first PR from the machine user.** The agent writes `guardrail-staging/.github/CODEOWNERS`, naming you for every path, and opens the PR as the machine user. You land it with `land-staged.sh`, push, label and merge under today's ruleset. Then you apply the new ruleset and the Actions setting with the runbook's commands (rollout step 12).

### PR 11: `chore/u2-records`

- [x] **Step 54. u2's AI-DLC records,** copied into a worktree byte for byte and scanned, as the records flow does. It is the first PR under the new ruleset, so it needs your approval as code owner.
  - After it merges, I offer the change to the team practice on approvals. It is written only through AI-DLC's learning step, and only with your yes.

## Traceability to stories

| Story | Acceptance criteria and what they cover | Steps |
|---|---|---|
| US1.1 | AC1.1.1 to AC1.1.5: protected paths, credential stores, failing closed, the audit line, rule tests | 2, 4 to 13, 48 to 51 |
| US1.2 | AC1.2.1 to AC1.2.3: the MCP allowlist and where it lives | 2, 8, 16, 17 |
| US1.3 | AC1.3.1 to AC1.3.4: the label gate, privileged checks from `main`, the settings check, the staging flow | 28 to 33, 49, 50, 53 |
| US1.4 | AC1.4.1 to AC1.4.4: the identity checks, the read-only role and its daily check, the launch script | 14 to 18, 20 to 27, 34 to 38, 49, 50, 52 |
| US1.5 | AC1.5.1 to AC1.5.3: blocked verbs, dry runs, Azure reads, AWS blocked | 16, 17 |
| US4.10 | AC4.10.1: the review action reaches Claude on Foundry through OIDC, with no model secret | 25 to 27, 42 to 47 |
| US5.1 | AC5.1.1: requirements cited by tests | 13, 19 |
| US5.2 | AC5.2.1 to AC5.2.3: coverage and linters, pins, OIDC only | 2, 12, 30, 39 to 41, 51 |

REQ-073 (required checks for every author) and BR7.1 to BR7.3 (the agent's identities and your approval) are met by the ADR (Step 1), the runbook (Steps 24, 27, 38, 47 and 52), the code owners file (Step 53) and the ruleset you apply after it.
