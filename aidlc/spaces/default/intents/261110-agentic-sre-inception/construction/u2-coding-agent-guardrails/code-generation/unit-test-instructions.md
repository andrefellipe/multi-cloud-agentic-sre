# Unit test instructions: u2-coding-agent-guardrails

## Framework and configuration

- **Runner.** pytest 9 with pytest-cov, run through uv and configured in `pyproject.toml`: `testpaths`, `--import-mode=importlib` and strict markers. PR 1 adds `tools/claude-hooks` to pytest's `pythonpath`, so the tests import `sre_guard` directly.
- **Layout.** Tests live in `tests/u2/`, one file per component. Shared fixtures are in `tests/u2/conftest.py` and test data in `tests/u2/fixtures/`.
- **Interpreters.** The guard runs on the standard library only, on uv-managed CPython 3.12. Its tests run in the project's environment, on Python 3.12 from `.python-version`.
- **Hook-process tests.** They need uv-managed CPython 3.12, so run `uv python install 3.12` once. Without it they skip. With `SRE_GUARD_REQUIRE_HOOK_PROCESS=1` set, a skip fails instead. The `guard-tests` CI job sets it and runs `uv sync --locked --managed-python --python 3.12`, then `uv run --managed-python --python 3.12 pytest tests/u2 -q`.

## Commands for this unit

Run each from the repository root.

The unit's tests, from PR 1 on, including the hook-process tests, the script tests and the benchmark:

```bash
uv run pytest tests/u2 -q
```

To run part of it, pass a test file's path or `-k` with a plain word such as a rule's group. Never put a command's text on the line: until PR 9, `guard-bash.sh` is the live hook and blocks a Bash line that names a guarded tool beside a write verb, even inside quotes. From PR 9 the new guard is the hook, and its rules apply to that line in the same way.

The shell guard's assertion suite ran until PR 9, which removes it with `guard-bash.sh`. From PR 2, `tests/u2/test_guard_bash_parity.py` holds every one of its cases (174 command checks and 7 other checks) and checks that the new guard decides each the same way, apart from the differences listed in that file. PR 9 checked the 174 against the suite once more before removing it, and from then on the file asserts that count, as the suite is no longer there to compare with.

The wiring, the launch script and the staging script, from PR 9 on. `test_settings_file.py` checks that the committed hook entry holds the confirmed uv flags, that the README's merge of it into a settings file passes the `settings-wiring` rules, and runs the entry's own command as a hook process in a temporary project, also with a planted `.venv` in that project and in a folder below it, where the guard must still judge the call. `test_start_claude.py` sources the launch script in bash with a stub `security` and a stub `claude` on `PATH`; the stubs record what they were given, the token is a made-up value with the classic token's prefix that does not look like a real one, and the tests check that it reaches `claude` and nothing else, under `bash -x` too, that any other kind of token stops the launch, and that the session has no SSH agent and `GIT_SSH_COMMAND` set to `/usr/bin/false`. `test_land_staged.py` runs the staging script in a temporary Git repository, with git's global and system settings kept out, and checks that it refuses to run inside Claude Code:

```bash
uv run pytest tests/u2/test_settings_file.py tests/u2/test_start_claude.py tests/u2/test_land_staged.py -q
```

Every requirement in u2's list is cited by a test (REQ-151.1):

```bash
uv run python tools/ci/check_req_citations.py --requirements tests/u2/req-ids.txt tests/u2
```

Lint, format and types on u2's paths:

```bash
uv run ruff check tools/claude-hooks tools/ci tests/u2
```

```bash
uv run ruff format --check tools/claude-hooks tools/ci tests/u2
```

```bash
uv run mypy tools/claude-hooks tools/ci
```

The bootstrap script, from PR 4 on:

```bash
shellcheck infra/azure/bootstrap.sh
```

The launch and staging scripts, from PR 9 on:

```bash
shellcheck tools/claude-hooks/start-claude.sh tools/claude-hooks/land-staged.sh
```

The pin check's own assertions, from PR 7 on:

```bash
bash tools/ci/test-check-pins.sh
```

The agent's read-only role, from PR 3 on:

```bash
terraform -chdir=infra/azure/permanent fmt -check
```

```bash
terraform -chdir=infra/azure/permanent init -backend=false
```

```bash
terraform -chdir=infra/azure/permanent validate
```

The plan check's exception for that role, also from PR 3 on. `tests/u2/test_check_plan_role_exception.py` does not read plan JSON from `tests/u2/fixtures/`: it builds each plan in the test, in the shape `terraform show -json` gives. Each refused case changes one field of the accepted plan, so its table, `ROLE_SCOPE_EXCEPTION_REFUSED`, shows the broken condition beside the finding it expects. u1's tests of the same script run beside it and must stay green:

```bash
uv run pytest tests/u2/test_check_plan_role_exception.py tests/u1/tools_ci/test_check_plan.py tests/u1/tools_ci/test_terraform_inputs.py -q
```

The bootstrap script's two CI identities, from PR 4 on. `tests/u2/test_bootstrap_identities.py` runs the real `infra/azure/bootstrap.sh` with fake `az`, `gh` and `sleep` first on `PATH`: small `/bin/sh` wrappers that run `tests/u2/bootstrap_fakes.py` on the test's interpreter. The fake answers from a JSON state file under `tmp_path`, records each call's arguments (and what `gh secret set` read on standard input) as a JSON line, and fails on a call it does not know or on a create of something that exists. The fake `gh` runs the script's own `--jq` expressions through the real `jq`, and the tests skip without it; the fake `az` recognises each `--query` the script sends rather than evaluating JMESPath. The fake `sleep` fails, so a test that reaches a retry stops at once. One first run is shared per module; the file takes about 70 seconds on a Mac, where the script runs under the system's bash 3.2. Where `shellcheck` is not installed, `uvx --from shellcheck-py shellcheck infra/azure/bootstrap.sh` runs it.

```bash
uv run pytest tests/u2/test_bootstrap_identities.py -q
```

The privileged gate's PR checks, from PR 5 on. `tests/u2/gate_fakes.py` holds one fake GitHub that stands in for urllib's opener: it answers from plain Python values, in pages with a `Link` header, and fails the test on any request it does not know. The tests build their pull requests, label events and settings files in code rather than from `tests/u2/fixtures/`, and each case changes one part of a sound one. `test_workflow_safety.py` lints the real `.github/workflows/guardrail-gate.yml`; its fixtures are that file with one edit each. The gate scripts are imported by name, because PR 5 adds `tools/ci` to pytest's `pythonpath`:

```bash
uv run pytest tests/u2/test_gate_github.py tests/u2/test_gate_paths.py tests/u2/test_gate_settings.py tests/u2/test_workflow_safety.py tests/u1/tools_ci/test_check_pr_body.py -q
```

The read-only role check and its issue, from PR 6 on. `test_check_read_only_role.py` starts from the repository's own `coding_agent_role.tf` and changes one part of it per case. Its fake `az rest` runner answers from a small made-up tenant, in pages, and fails the test on any call that is not a read it knows. `test_report_drift.py` has a fake GitHub that keeps a few issues and accepts the script's own requests only. `test_workflow_safety.py` now also covers the two new jobs, and runs `report-drift`'s script with a fake `gh` that hands it this checkout's two files:

```bash
uv run pytest tests/u2/test_check_read_only_role.py tests/u2/test_report_drift.py tests/u2/test_workflow_safety.py -q
```

The `oidc-only` scan of the workflows, from PR 7 on. `test_check_oidc_only.py` writes a small sound tree of four workflows under `tmp_path`, the three jobs that sign in to Azure among them, and each case changes one part of it. What looks like a credential is made up and put together from parts in the test, so that no file holds one. Its last tests read this repository's own workflows, so they fail when a change to one breaks a rule of the scan:

```bash
uv run pytest tests/u2/test_check_oidc_only.py -q
```

Claude's review of a pull request, from PR 8 on. `test_review_usage.py` builds the action's execution output in code, in the shape that the pinned action writes, with a marker in every text of it, so a test fails if any of that text reaches the job summary or the log. `test_review_workflow.py` lints the real `.github/workflows/claude-review.yml` against the list of what it may hold; its fixtures are that file with one edit each. It also works out the file's own expressions for made-up events, to show which runs review and which cancel another, and runs the job's scripts with a fake `gh`. No test calls a model or starts the action:

```bash
uv run pytest tests/u2/test_review_usage.py tests/u2/test_review_workflow.py -q
```

## Expected coverage targets

- **The project floor.** 80% line coverage over `agents/` and `tools/` (`pyproject.toml`, REQ-150.1). Build and Test measures it on the full suite with `make coverage`. A unit-scoped run does not judge it, and the floor is never lowered.
- **u2's own modules.** At least 80% on each module under `tools/claude-hooks/` and on u2's scripts in `tools/ci/`. The full report shows this per file.
- **Rules.** Every rule in the policy has at least one blocked and one allowed case, or the meta-test fails (BR6.4).
- **Requirements.** Every requirement in `tests/u2/req-ids.txt` is cited by a test (REQ-151.1).

## Mocking and stubbing

- **No real cloud or GitHub call, ever (team practice).**
  - Identity checks use fake `az`, `gh` and `aws` executables written to a temporary folder, which a test policy names by absolute path. The fake `az` prints a token the test builds from made-up claims. The fakes are `/bin/sh` scripts. One hook-process test uses a fake that sleeps past the 3-second check timeout, so that test takes about 5 seconds.
  - The benchmark's corpus includes Azure, GitHub and `git fetch` calls, so the identity gate's cost is measured, against the same fake CLIs.
  - The role check uses a fake runner in place of `az rest`, fed recorded-shape JSON.
  - The bootstrap script's tests put fake `az` and `gh` executables first on `PATH`; they record their arguments and change nothing.
  - The GitHub API uses a fake opener in the tests of `gate_github.py` and `report_drift.py`.
- **No override in production code.**
  - The guard reads only its own policy file. So the hook-process tests copy `guard.py`, the package and a test policy into a temporary folder and run that copy. The dormant AWS rules run under such a test policy with `awsEnabled` on.
  - The launch script's tests source it in bash and swap in stub commands after it loads.
  - The staging script's tests run it in a temporary Git repository.
- **The filesystem.** `tmp_path` holds a fake home (`HOME`), project root, identity file and shell startup files, and the tests make symbolic links and case variants there.
- **Time.** The deadline and benchmark tests use real time. The CI margin is selected by the `CI` variable that GitHub sets.

## Test data

- **Fixtures.** `tests/u2/fixtures/` holds hook inputs (JSON), pages of PR files and label events (JSON), settings files, the role's Terraform text in its accepted shape and in each refused shape, plan JSON for the plan-check exception, role and Graph answers (JSON), the review action's execution output, and workflow files that each break one lint rule.
- **Rule cases.** Each test file keeps its rule cases in parametrized tables named by rule ID, so the meta-test can count them.
- **No personal values.** No fixture holds a real tenant, subscription or object ID, token, login or e-mail address; GUIDs in fixtures are made up. Each PR's files are scanned for personal values before they are committed.
