# Unit test instructions: u1-walking-skeleton

How to set up and run this unit's tests. They follow the Testing Contract in `code-generation-plan.md`: test-after, Standard strategy. This version is for the Azure build (repository ADR-0013).

## Framework and configuration

- **Runner.** pytest through `uv`. `pyproject.toml` (plan Step 6) holds the pytest, pytest-cov, Ruff and mypy settings; Python 3.12.
- **Location.** All u1 tests live under `tests/u1/`, one folder per component:
  - `contracts/`, `ledger/`, `intake/`, `notifier/`, `starter/`, `sweep/`, `session/`, `functions/`;
  - `tools_ci/`, `tools_lab/`, `tools_build/`, `tools_skeleton/`.
  - The gateway spike's probe tests live under `tests/spikes/gateway/`, outside u1.
- **Naming.** Each test names the REQ IDs it verifies in its name or docstring (REQ-151.1). For example: `test_req_032_duplicate_service_bus_message_records_one_alert`.
- **Setup.** `uv sync --locked` installs everything needed. No cloud subscription or network is used.

## Commands for this unit

Run these from the repository root. Each one is scoped to u1.

| Purpose | Command |
|---|---|
| All u1 tests | `uv run pytest tests/u1 -q` |
| One component, for example the ledger | `uv run pytest tests/u1/ledger -q` |
| Lint and format check | `uv run ruff check agents tools/ci tools/lab tools/build tools/skeleton tests/u1` and `uv run ruff format --check agents tools/ci tools/lab tools/build tools/skeleton tests/u1` |
| Types | `uv run mypy agents tools/ci tools/lab tools/build tools/skeleton` |
| Shell helper | `shellcheck tools/ci/check_pins.sh tools/tf.sh` and `bash tools/ci/test-check-pins.sh` |
| Terraform, per root | `terraform -chdir=infra/azure/<root> fmt -check` and `terraform -chdir=infra/azure/<root> init -backend=false` then `terraform -chdir=infra/azure/<root> validate`, for `bootstrap`, `permanent` and `lab`; the same for `infra/aws/dns` |
| Fleet bundles | `kustomize build platform/overlays/azure` and `helm template` of each pinned chart with its values |
| Alert rules | the rule-group unit tests in `tests/u1/` (rule groups live in Terraform, PR 3) |

The first command is runnable from plan Step 7 onwards.

**Verified at plan Step 7 (2026-12-02).** `uv run pytest tests/u1 -q`, run from the repository root after `uv sync --locked` on Python 3.12, with the pytest settings in `pyproject.toml` unchanged: 164 passed. That is the 152 tests on `main` plus the 12 cases of the terraform workflow's plan guard (`tests/u1/tools_ci/test_check_plan.py`). At that point the lock file held the Azure packages next to the AWS ones, because the AWS code those tests import was still on `main`.

`make lint` and `make typecheck` run the same checks over the whole repository, as CI does, including the spike scripts under `tools/spikes/` and their tests under `tests/spikes/`, which are outside u1.

## Coverage

- **The project floor** is 80% line coverage on all Python code (team practice, REQ-150.1). Build and Test checks it on the full suite of the assembled project, not on this unit's run.
- **u1's own coverage report** comes from a command of its own, so that a threshold exit stops nothing after it:

  `uv run pytest tests/u1 --cov=agents --cov=tools/ci --cov=tools/lab --cov=tools/build --cov=tools/skeleton --cov-report=term-missing --cov-fail-under=80`

  If this command fails only on the threshold while every test passes, that is recorded with this unit's results; it is not a failed test.
- **Volume.** About 5 to 8 tests per component, about 85 new or ported tests in total; existing tests whose logic is kept stay.

## Mocking and stubbing

| Dependency | How tests replace it |
|---|---|
| Cosmos DB | an in-memory fake that enforces partitions, ETags, transactional batches within one partition, and TTL |
| Service Bus | an in-memory fake with lock, redelivery, maximum delivery count and dead-letter sub-queue |
| Key Vault | an in-memory fake returning a test secret; tests check it is never logged |
| Entra tokens (webhook) | signed test tokens with a test key: missing, foreign and valid |
| Slack webhook | an HTTP mock that records the posted body, so tests can check it holds no free text |
| Rancher API (configuration script) | an HTTP mock with recorded response shapes |
| Claude on Foundry | recorded `AnthropicFoundry` responses and a stub client that returns scripted tool calls, refusals and throttles; no real model call |
| Tool gateway `k8s_read` | a stub MCP server returning recorded pod lists, timeouts and refusals |
| Hosted-agent start | a stub client that accepts, refuses or times out |
| Time | a fixed clock passed in, so latency, staleness and sweep rules are checked exactly |

Tests never call real cloud write APIs (team practice).

## Test data

- **Recorded fixtures** under `tests/u1/fixtures/azure/`:
  - Azure Monitor common-alert-schema notifications: single, resolved, malformed, and a 200-alert burst;
  - pod-list responses through the gateway;
  - Foundry responses (tool call, final answer, 429, 401).

  All are synthetic, with no subscription, tenant or resource IDs, addresses or real tokens.
- **The notification shape** is first written from Azure's documented common alert schema. Once PR 3 is applied, it is replaced by a recorded real notification (assumption A-01 in the functional spec).
- **No state between tests.** Each test builds its own fakes.
