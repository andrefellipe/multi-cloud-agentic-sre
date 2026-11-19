# Unit test instructions: u1-walking-skeleton

How to set up and run this unit's tests. They follow the Testing Contract in `code-generation-plan.md`: test-after, Standard strategy.

## Framework and configuration

- **Runner.** pytest through `uv`. `pyproject.toml` (plan Step 1) holds the pytest, pytest-cov, Ruff and mypy settings.
- **Location.** All u1 tests live under `tests/u1/`, one folder per component:
  - `contracts/`, `ledger/`, `intake/`, `notifier/`, `starter/`, `session/`;
  - `tools_ci/`, `tools_lab/`, `tools_build/`, `tools_skeleton/`.
- **Naming.** Each test names the REQ IDs it verifies in its name or docstring (REQ-151.1). For example: `test_req_032_duplicate_sns_message_records_one_alert`.
- **Setup.** `uv sync --locked` installs everything needed. No cloud account or network is used.

## Commands for this unit

Run these from the repository root. Each one is scoped to u1.

| Purpose | Command |
|---|---|
| All u1 tests | `uv run pytest tests/u1 -q` |
| One component, for example the ledger | `uv run pytest tests/u1/ledger -q` |
| Lint and format check | `uv run ruff check agents tools/ci tools/lab tools/build tools/skeleton tests/u1` and `uv run ruff format --check agents tools/ci tools/lab tools/build tools/skeleton tests/u1` |
| Types | `uv run mypy agents tools/ci tools/lab tools/build tools/skeleton` |
| Shell helper | `shellcheck tools/ci/check_pins.sh` and `bash tools/ci/test-check-pins.sh` |
| Terraform, per root | `terraform -chdir=infra/aws/<root> fmt -check` and `terraform -chdir=infra/aws/<root> init -backend=false` then `terraform -chdir=infra/aws/<root> validate`, for `bootstrap`, `permanent`, `lab` and `dashboards` |
| Fleet bundles | `kustomize build platform/overlays/aws` and `helm template` of each pinned chart with its values |
| Alert rules | `promtool check rules platform/alerts/*.yaml` |

The first command is runnable from plan Step 2 onwards, before any other test exists. It starts with a single smoke test.

`make lint` and `make typecheck` run the same checks over the whole repository, as CI does, including the Phase 0 spike scripts under `tools/spikes/` and their tests under `tests/spikes/`, which are outside u1.

## Coverage

- **The project floor** is 80% line coverage on all Python code (team practice, REQ-150.1). Build and Test checks it on the full suite of the assembled project, not on this unit's run.
- **u1's own coverage report** comes from a command of its own, so that a threshold exit stops nothing after it:

  `uv run pytest tests/u1 --cov=agents --cov=tools/ci --cov=tools/lab --cov=tools/build --cov=tools/skeleton --cov-report=term-missing --cov-fail-under=80`

  It measures u1's own code only. The Phase 0 spike scripts under `tools/spikes/` are outside u1 and `tests/u1` does not run them, so `make coverage` measures them, with their own tests.

  If this command fails only on the threshold while every test passes, that is recorded with this unit's results; it is not a failed test.
- **Volume.** The plan asked for about 5 to 8 tests per component, about 70 in total. u1 has 142, across its 10 components, the AWS clients and the smoke test.

## Mocking and stubbing

| Dependency | How tests replace it |
|---|---|
| DynamoDB, SQS, SNS, Secrets Manager, SSM | moto, in-process; no network |
| Slack webhook | an HTTP mock that records the posted body, so tests can check it holds no free text |
| Rancher API (configuration script) | an HTTP mock with recorded response shapes |
| Bedrock model and the Gateway's `k8s_read` | a stub model that returns scripted tool calls, and a stub tool that returns recorded pod lists, timeouts and refusals; no real model call |
| AgentCore Runtime start | a stub client that accepts, refuses or times out |
| Time | a fixed clock passed in, so latency and staleness rules are checked exactly |

Tests never call real cloud write APIs (team practice).

## Test data

- **Recorded fixtures** under `tests/u1/fixtures/`:
  - alert manager notifications: single, grouped, resolved, malformed, and a 200-alert burst;
  - pod-list responses;
  - alarm messages.

  All are synthetic, with no account IDs, addresses or real tokens.
- **The SNS message shape** is first written from contract C1. Once PR 2 is applied, it is replaced by a recorded real message (assumption A-01 in the functional spec).
- **No state between tests.** Each test builds its own fake table and queues.
