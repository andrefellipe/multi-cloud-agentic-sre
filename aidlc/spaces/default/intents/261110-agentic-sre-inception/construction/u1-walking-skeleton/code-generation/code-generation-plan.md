# Code generation plan: u1-walking-skeleton

## Summary

- Builds: the walking skeleton on Azure (repository ADR-0013).
  - **PR 0:** the tool gateway spike and its ADR.
  - **PR 1:** the Azure CI and Python stack.
  - **PR 2:** the lab's Terraform (virtual network, AKS, Rancher on an Azure VM with Entra sign-in).
  - **PR 3:** the demo, telemetry and alert bundles.
  - **PR 4:** the alert intake, ledger, notifier, session starter and recovery sweep as Azure Functions on Cosmos DB and Service Bus.
  - **PR 5:** the keyless Claude session as a Foundry hosted agent with one Rancher read through the gateway.
  - **PR 6:** the retirement of the AWS code.
- Touches: `.github/workflows/`, `pyproject.toml`, `uv.lock`, `.python-version`, `Makefile`, `agents/`, `tests/u1/`, `infra/azure/` (new), `infra/aws/` (retired, except a small DNS root), `platform/`, `tools/lab/`, `tools/build/`, `tools/skeleton/`, `tools/spikes/gateway/` (new), `docs/adr/`, `docs/runbooks/`.
- Tests: about 85 pytest tests (unit, plus integration against in-memory fakes of Cosmos DB, Service Bus and Key Vault, and recorded fixtures of Azure Monitor notifications, Foundry responses and gateway responses) across 12 components, then Terraform `fmt` and `validate`, Fleet bundle rendering, and a 200-alert burst test with recorded notifications.

## Inputs

This plan builds what these files designed for u1, all revised for Azure on 2026-12-01 and 2026-12-02:
- `construction/u1-walking-skeleton/functional-design/`: `functional-spec.md`, `rules.md` and `entities.md` (BR1 to BR10);
- `construction/u1-walking-skeleton/nfr-requirements/` and `nfr-design/`: LC1 to LC21, and SD, RD, PD, SC and OD;
- `construction/u1-walking-skeleton/infrastructure-design/`: `infrastructure-specification.md`, `monitoring-design.md` and `cicd-pipeline.md`;
- `inception/units-generation/unit-of-work.md`, `inception/delivery-planning/bolt-plan.md` (B1, the gateway spike first);
- `inception/contract-design/contract-summary.md` (C1 to C11, C9's go/no-go);
- `inception/requirements-analysis/requirements.md`.

## How it is delivered

- **Seven PRs, in this order,** each on its own branch from an up-to-date `main` (team practice).
- **The build stops at each PR boundary.** I show you what the PR holds, and I commit, push and open it only when you say so. The next PR starts after you merge.
- **I apply nothing.** You run every `terraform apply`, the hosted-agent deploy script, the Function app deploys and the Rancher configuration script, from your own terminal with your owner login.
- **PR 0 is a gate.** If no gateway candidate passes contract C9's go/no-go criteria, I stop and we follow C9's fallback before PR 2.
- **The skeleton's verification command** (end of PR 5) is approved by you before it runs; it is the walking skeleton's real end-to-end check.
- **Phase 5's EKS cluster** is not built here. `infra/aws/` keeps only a small root module for the Route 53 NS record that delegates `lab.<your domain>` to Azure DNS; EKS's Terraform is added in Phase 5.
- **Files that were already here.** `.gitignore` gains `.azure/` and `*.tfplan` if missing. All other pre-existing files are left as they are.

## What happens to the AWS build already on `main`

| Area | Decision | Why |
|---|---|---|
| `agents/contracts/` | Kept; `alert.py` gains normalization from the Azure Monitor common alert schema and the fingerprint derivation (BR2.1); `session.py` gains `service` on SessionStartRequest and `model_unavailable` | Contracts are cloud-neutral (contract design Q1) |
| `agents/ledger/` | Ported: the state machine and rules are kept; storage moves from DynamoDB transactions to Cosmos DB transactional batches with ETags, partition `service`, item TTL | BR2, BR3; SC-2 |
| `agents/intake/` | Ported: the handler splits into the webhook (Entra token check, enqueue) and the Service Bus consumer | BR1.1; contract C1; SD-2 |
| `agents/notifier/` | Ported: Key Vault for the URL; triggered by the operations action group | BR6; SD-2 |
| `agents/starter/` | Ported: Service Bus trigger invoking the hosted agent | PD-1; infrastructure design's separate starter app |
| `agents/session/`, `agents/investigator/` | Ported: Strands becomes Microsoft Agent Framework; Bedrock becomes `AnthropicFoundry` with the managed identity; the AgentCore Gateway client becomes an MCP client of the tool gateway | BR5, BR9, BR10 |
| `agents/aws.py`, `agents/telemetry.py` | `aws.py` retired; `telemetry.py` ported to the Azure Monitor OpenTelemetry distro | OD-2, OD-3 |
| New: `agents/sweep/` | The recovery sweep (LC20) | BR2.5 |
| `infra/aws/bootstrap`, `permanent`, `lab`, `dashboards` | Retired ahead of PR 4, in the pull request `chore/retire-aws-infra`; replaced by `infra/azure/` | ADR-0013; AWS was torn down; ADR-0019 |
| New: `infra/aws/dns/` | One Route 53 NS record for `lab.<your domain>` | Q5 of infrastructure design |
| `platform/overlays/aws`, `otel-collector/values-aws.yaml` | Replaced by `overlays/azure` and `values-azure.yaml` | REQ-022, REQ-024 |
| `tools/lab/configure_rancher.py`, `replay_dead_letters.py`, `rancher_host/` | Ported: Entra sign-in, Key Vault, Service Bus dead-letter sub-queues | REQ-021; BR6.6 |
| `tools/build/package.py` | Ported: a Function app zip per app, and the hosted agent's container image pinned by digest | SD-9 |
| `tools/skeleton/verify.py` | Ported: Azure end to end, plus the denial checks and the direct-call-denied check | BR7, BR9.2, S16 |
| `tests/u1/` | Kept where the logic is kept; moto and AWS fixtures replaced by in-memory fakes and recorded Azure fixtures | Team practice: no real cloud writes |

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

The layers map onto u1 as follows. There is no frontend layer: the skeleton has no user interface.
- **Data model:** the contract models.
- **Data access:** the ledger on Cosmos DB.
- **Business logic:** the intake, notifier, starter, sweep and session.
- **Endpoint:** the Function triggers and the hosted agent's entry point.

## Steps

### PR 0: `chore/REQ-109-gateway-spike`

Story US3.11. Requirements: REQ-109, REQ-100, REQ-050, REQ-102. A spike: throwaway resources you create and delete by hand, scripts kept for repetition, as with Phase 0's spikes.

- [x] **Step 1. Spike scripts** in `tools/spikes/gateway/`: create an API Management Consumption gateway with one MCP target in front of a stub `k8s_read` server, one denied tool, a deny-all kill-switch policy, and a Foundry hosted agent calling through it; plus a teardown script. Each write is a command you run.
- [x] **Step 2. Probe script** (`probe.py`): checks the four go/no-go criteria of contract C9 and prints pass or fail with timings (kill switch measured to 60 seconds).
- [x] **Step 3. Tests** for the probe's checks against recorded responses, 6 tests.
- [x] **Step 4. ADR-0014** in `docs/adr/` recording the result and the chosen product, or the fallback taken (Container Apps, then the next gateway product).
- [x] **Step 5. PR boundary.** You run the spike; I record the evidence in `docs/evidence/gateway-spike/` and open the PR when you say so. If it fails, I stop here.

### PR 1: `chore/REQ-152-azure-ci-and-stack`

A guardrail change: it touches `.github/`. Requirements: REQ-150, REQ-151, REQ-112, REQ-152.

- [x] **Step 6. Project structure and production configuration skeleton.** `pyproject.toml`: keep `boto3`, `moto`, `strands-agents` and the AWS Lambda tooling until Step 37, because the code that PRs 4 to 6 port or delete still imports them (your decision of 2026-12-02); add `azure-identity`, `azure-cosmos`, `azure-servicebus`, `azure-keyvault-secrets`, `azure-functions`, `azure-monitor-opentelemetry`, `anthropic` and `agent-framework-anthropic` (prerelease, exact pin). `.python-version` becomes 3.12. Regenerate `uv.lock`.
- [x] **Step 7. Verify the test runner and record the exact unit-scoped command.** Run `uv run pytest tests/u1 -q`; record it in `unit-test-instructions.md`.
- [x] **Step 8. Workflows.** `terraform.yml` plans `infra/azure/permanent` and `lab` in the `terraform-plan` environment (you approve each run), keeps the plan as a 1-day artifact, uses placeholder values for the private Marketplace fields, and runs fmt and validate in a separate job without Azure access (`cicd-pipeline.md`). Actions pinned by SHA.
- [x] **Step 9. PR boundary.**

### PR 2: `feat/REQ-020-lab-vnet-aks-rancher`

Stories US2.1, US2.2. Requirements: REQ-020, REQ-021, REQ-022, REQ-130, REQ-152.

- [x] **Step 10. `infra/azure/bootstrap/`** (state storage, a one-time script you run) and **`infra/azure/permanent/`** base: providers `azurerm`, `azapi` and `azuread` pinned exactly; tags; the Azure DNS child zone; Key Vaults (`kv-sre-...`, `kv-sre-rancher`); App Configuration for the private values; the Entra app registrations (secure webhooks, Rancher); the CI plan identity and its federated credential; the Azure budget (REQ-130).
- [x] **Step 11. `infra/azure/lab/`:** the virtual network and NSGs, AKS free tier (two nodes, no public IPs, Entra-only access, authorized IP ranges), the Rancher VM with its cloud-init (K3s, Rancher and Fleet pinned; the certificate import-once flow), Azure Managed Grafana (lab layer).
- [x] **Step 12. `infra/aws/dns/`:** the Route 53 NS record delegating `lab.<your domain>`.
- [x] **Step 13. `tools/lab/configure_rancher.py` ported:** Entra ID as the auth provider (client secret read from Key Vault), the `agent-readonly` role and `sre-agent` user, AKS imported with `cloud=azure`.
- [x] **Step 14. Tests** for the configuration script, 8 tests; Terraform `fmt` and `validate`; `terraform plan` reviewed in the PR.
- [x] **Step 15. PR boundary.** You apply `permanent`, add the NS record, apply `lab`, and run the Rancher script.

### PR 3: `feat/REQ-023-demo-telemetry-alerts`

Story US2.3. Requirements: REQ-022, REQ-023, REQ-024, REQ-130.2.

- [x] **Step 16. Fleet bundles:** `platform/overlays/azure`, `otel-collector/values-azure.yaml` (managed Prometheus, Log Analytics and Application Insights exporters, the metric allow-list), the demo unchanged; `overlays/aws` and `values-aws.yaml` removed.
- [x] **Step 17. Alert rules and dashboard in Terraform (`permanent`):** the Azure Monitor workspace, the Prometheus rule groups with the five labels, the alert action group (secure webhook), and the Managed Grafana dashboard JSON (`monitoring-design.md`).
- [x] **Step 18. Tests:** rule-group unit tests (promtool-style fixtures), bundle rendering in CI, 5 tests.
- [x] **Step 19. PR boundary.**

### PR 4: `feat/REQ-030-intake-ledger`

Story US2.6. Requirements: REQ-030 to REQ-035, REQ-140, REQ-141, REQ-120.

- [x] **Step 20. Data model - implement.** Contracts: the common-alert-schema normalization and fingerprint (BR2.1), `service` on SessionStartRequest, `model_unavailable`.
- [x] **Step 21. Data model - write and run its tests after implementation.** 8 tests.
- [x] **Step 22. Repository / data access - implement.** The ledger on Cosmos DB: one container, partition `service`, ETag-checked transactional batches, item TTL for InboundEvent (BR2, BR3, SC-2).
- [x] **Step 23. Repository / data access - write and run its tests after implementation.** Against an in-memory Cosmos fake that enforces partitions, ETags and batches; 10 tests.
- [x] **Step 24. Business logic - implement.** Intake consumer, notifier (Key Vault), starter (invoking the hosted agent through a port), recovery sweep (BR2.5).
- [x] **Step 25. Business logic - write and run its tests after implementation.** 18 tests, including the 200-alert burst with recorded notifications.
- [x] **Step 26. API / endpoint - implement.** Function apps: webhook (Entra token check per SD-2, enqueue, 503 on failure), pipeline (Service Bus consumer, sweep timer), starter, notifier; `host.json` caps per SC-1.
- [x] **Step 27. API / endpoint - write and run its tests after implementation.** 10 tests: missing, foreign and valid tokens; enqueue failure; redelivery.
- [x] **Step 28. Environment/build configuration.** Terraform for the Function apps, Service Bus (queues, lock, max delivery, dead-lettering), Cosmos DB (serverless, lock, continuous backup), identities and single-resource roles (SD-1); `tools/build/package.py` builds the Function zips; `tools/lab/replay_dead_letters.py` ported.
- [x] **Step 29. PR boundary.**

### PR 5: `feat/REQ-034-keyless-session-rancher-read`

Stories US3.1, US3.10. Requirements: REQ-034, REQ-050, REQ-102, REQ-104, REQ-106, REQ-107, REQ-108, REQ-121.

- [x] **Step 30. Business logic - implement.** The session on Microsoft Agent Framework: the fixed instruction, the one `k8s_read` tool through the gateway's MCP endpoint, `AnthropicFoundry` with the managed identity token (BR10.1, retries and `model_unavailable`), the 3-step cap, the end write (BR5).
- [x] **Step 31. Business logic - write and run its tests after implementation.** 14 tests against recorded Foundry and gateway responses.
- [x] **Step 32. API / endpoint - implement and test.** The hosted agent's entry point, background mode; 4 tests.
- [x] **Step 33. Environment/build configuration.** Terraform (`azapi`, API `2025-10-01-preview`) for the Foundry resource with key auth off, its project and the Haiku 5.5, Sonnet 5.5 and Opus 5.5 deployments (version 2, Data Zone Standard), `modelProviderData` from App Configuration through `tools/tf.sh`; the hosted agent's container image (`tools/build/package.py`, pinned by digest) and its deploy script; the tool gateway's Terraform from ADR-0014; `tools/skeleton/verify.py` ported with the denial checks and the direct-call-denied check (S16).
- [x] **Step 34. Tests for `verify.py`,** 6 tests.
- [x] **Step 35. Documentation and traceability.** `docs/runbooks/phase-1-skeleton.md` rewritten for Azure; REQ citations checked.
- [x] **Step 36. PR boundary.** You apply, deploy, and run the skeleton verification command below.

### PR 6: `chore/retire-aws-build`

- [x] **Step 37. Remove** what is left of the AWS build: `agents/aws.py`, any AWS module, tool or test that PR 4 and PR 5 did not replace, and the AWS fixtures in `tests/u1/fixtures/{alertmanager,cloudwatch,lambda,sns,gateway}` that no test uses any more; keep `infra/aws/dns`. The four AWS Terraform roots, `tools/spikes/spike-a/`, the spike B files, `tools/lab/configure_rancher.py`, `tools/lab/rancher_host/put_secret_value.py` and their tests already left in the pull request `chore/retire-aws-infra`, ahead of PR 4 (your decision of 2026-12-07, repository ADR-0019). Drop `boto3`, `moto`, `strands-agents` and the AWS Lambda tooling from `pyproject.toml` and regenerate `uv.lock` (moved here from Step 6). Update READMEs.
- [x] **Step 38. Run the whole suite and the coverage floor;** PR boundary.

## Skeleton verification command (for your approval)

`uv run python tools/skeleton/verify.py --cloud azure`, run by you from your own terminal after PR 5 is applied. It:
1. sets a demo flag out of band and waits for the alert;
2. checks the incident record and its timestamps (REQ-120.1, REQ-120.2);
3. checks the session trace: one keyless Claude call and one `k8s_read` call under the incident ID (REQ-104.1, REQ-107);
4. runs the 16 access reviews, the unlisted-tool refusal and the direct-call-denied check (BR7, BR9.2);
5. prints pass or fail per step.

## Source manifest

Created: `tools/spikes/gateway/*`, `docs/adr/0014-*.md`, `docs/evidence/gateway-spike/*`, `infra/azure/{bootstrap,permanent,lab}/*`, `infra/aws/dns/*`, `platform/overlays/azure/*`, `platform/otel-collector/values-azure.yaml`, `agents/sweep/*`, `agents/functions/*` (the four Function apps' entry points), `tools/tf.sh`, `tests/u1/fixtures/azure/*`, `tests/u1/sweep/*`.
Changed: `pyproject.toml`, `uv.lock`, `.python-version`, `Makefile`, `.github/workflows/terraform.yml`, `.github/workflows/python-quality.yml`, `agents/contracts/*`, `agents/ledger/*`, `agents/intake/*`, `agents/notifier/*`, `agents/starter/*`, `agents/session/*`, `agents/investigator/*`, `agents/telemetry.py`, `tools/lab/*`, `tools/build/package.py`, `tools/skeleton/verify.py`, `tests/u1/*`, `docs/runbooks/phase-1-skeleton.md`, `.gitignore`.
Deleted: `infra/aws/{bootstrap,permanent,lab,dashboards}/`, `agents/aws.py`, `platform/overlays/aws/`, `platform/otel-collector/values-aws.yaml`, unused AWS fixtures.

## Open points

- PR 0 decides the gateway product; PR 5's gateway Terraform follows it.
- Whether a Foundry hosted agent supports background mode for the 3-minute session (PD-2); the fallback is Container Apps.
- The unconfirmed items in `infrastructure-specification.md`'s Open points (Service Bus tier, Cosmos serverless backup, Flex limits) are checked in PR 4 against the Azure docs before its Terraform is written.
