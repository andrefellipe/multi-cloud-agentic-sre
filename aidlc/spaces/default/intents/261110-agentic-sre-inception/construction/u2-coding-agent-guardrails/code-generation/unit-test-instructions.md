# Unit test instructions: u2-coding-agent-guardrails

## Framework and configuration

- **Runner.** pytest 9 with pytest-cov, run through uv and configured in `pyproject.toml`: `testpaths`, `--import-mode=importlib` and strict markers. PR 1 adds `tools/claude-hooks` to pytest's `pythonpath`, so the tests import `sre_guard` directly.
- **Layout.** Tests live in `tests/u2/`, one file per component. Shared fixtures are in `tests/u2/conftest.py` and test data in `tests/u2/fixtures/`.
- **Interpreters.** The guard runs on the standard library only. Its tests run in the project's environment, on Python 3.13 from `.python-version`.

## Commands for this unit

Run each from the repository root.

The unit's tests, from PR 1 on, including the hook-process tests and the benchmark:

```bash
uv run pytest tests/u2 -q
```

The shell guard's assertion suite, until PR 6 removes it:

```bash
bash tools/claude-hooks/test-guard.sh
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

The launch script, from PR 6 on:

```bash
shellcheck tools/claude-hooks/start-claude.sh
```

The simulation role, from PR 3 on:

```bash
terraform -chdir=infra/aws/permanent fmt -check
```

```bash
terraform -chdir=infra/aws/permanent init -backend=false
```

```bash
terraform -chdir=infra/aws/permanent validate
```

## Expected coverage targets

- **The project floor.** 80% line coverage over `agents/` and `tools/` (`pyproject.toml`, REQ-150.1). Build and Test measures it on the full suite with `make coverage`. A unit-scoped run does not judge it, and the floor is never lowered.
- **u2's own modules.** At least 80% on each module under `tools/claude-hooks/` and on u2's scripts in `tools/ci/`. The full report shows this per file.
- **Rules.** Every rule in the policy has at least one blocked and one allowed case, or the meta-test fails (BR6.4).
- **Requirements.** Every requirement in `tests/u2/req-ids.txt` is cited by a test (REQ-151.1).

## Mocking and stubbing

- **No real cloud or GitHub call, ever (team practice).**
  - Identity checks use fake `aws` and `gh` executables written to a temporary folder, which a test policy names by absolute path.
  - The IAM simulation uses botocore's Stubber on the IAM client.
  - The GitHub API uses a fake opener in `gate_github.py`'s tests.
- **No override in production code.**
  - The guard reads only its own policy file. So the hook-process tests copy `guard.py`, the package and a test policy into a temporary folder and run that copy.
  - The launch script's tests source it in bash and swap in stub commands after it loads.
- **The filesystem.** `tmp_path` holds a fake home (`HOME`) and project root, and the tests make symbolic links and case variants there.
- **Time.** The deadline and benchmark tests use real time. The CI margin is selected by the `CI` variable that GitHub sets.

## Test data

- **Fixtures.** `tests/u2/fixtures/` holds hook inputs (JSON), pages of PR files and label events (JSON), settings files, and workflow files that each break one lint rule.
- **Rule cases.** Each test file keeps its rule cases in parametrized tables named by rule ID, so the meta-test can count them.
- **No personal values.** No fixture holds a real account ID, ARN, token, login or e-mail address. Each PR's files are scanned for personal values before they are committed.
