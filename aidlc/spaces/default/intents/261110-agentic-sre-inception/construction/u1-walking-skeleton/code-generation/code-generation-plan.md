# Code generation plan: u1-walking-skeleton

## Summary

- Builds: the walking skeleton. CI checks, the lab's Terraform, the demo and telemetry bundles, the alert intake, ledger, notifier and session starter, the one-read agent session, and the Rancher setup and skeleton verification scripts.
- Touches: `.github/workflows/`, `tools/ci/`, `pyproject.toml`, `uv.lock`, `Makefile`, `agents/`, `tests/u1/`, `infra/aws/`, `platform/`, `tools/lab/`, `tools/build/`, `tools/skeleton/`, `docs/runbooks/`, `docs/adr/`, `.gitignore`.
- Tests: about 70 pytest tests (unit, plus integration against moto fakes) across 11 components, then Terraform `fmt` and `validate`, Fleet bundle rendering, and a 200-alert burst test with recorded fixtures.

## Inputs

This plan builds what these files designed for u1:
- `construction/u1-walking-skeleton/functional-design/`: `functional-spec.md`, `rules.md` and `entities.md`;
- `construction/u1-walking-skeleton/nfr-requirements/` and `nfr-design/`, including `performance-design.md` and `security-design.md`;
- `construction/u1-walking-skeleton/infrastructure-design/`: `infrastructure-specification.md`, `monitoring-design.md` and `cicd-pipeline.md`;
- `inception/units-generation/unit-of-work.md`;
- `inception/contract-design/contract-summary.md`;
- `inception/requirements-analysis/requirements.md`.

## How it is delivered

- **Five PRs, in this order,** each on its own branch from an up-to-date `main` (team practice): PR 0 is the CI checks, then the Bolt plan's four.
- **The build stops at each PR boundary.** I show you what the PR holds, and I commit, push and open it only when you say so. The next PR starts after you merge the last one, and apply it where it needs applying.
- **I apply nothing.** You run every `terraform apply`, `make package` for deployment, and the Rancher configuration script, from your admin terminal.
- **PR 4 waits for ADR-0002** (the Phase 0 spike, dependency D4), which decides how `k8s_read` is served.
- **Files that were already here.** One is changed: `.gitignore` gains `.terraform/`, `*.tfplan`, `build/` and `.coverage`. All others are left as they are.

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
- **Data access:** the ledger.
- **Business logic:** the intake, notifier, starter and session.
- **Endpoint:** the Lambda and runtime entry points.

## Steps

### PR 0: `chore/ci-quality-checks`

A guardrail change: it touches `.github/` and `tools/ci/`. Requirements: REQ-150, REQ-151, REQ-112, REQ-152.

- [x] **Step 1. Project structure and production configuration skeleton.**
  - Add `pyproject.toml`, with Python `>=3.12` and `uv`. It configures Ruff, mypy strict with the Pydantic plugin, and pytest with pytest-cov.
  - Add `uv.lock`, `.python-version` (3.13) and the `agents/` package skeleton.
  - Add a `Makefile` with the targets `lint`, `typecheck`, `test-u1`, `coverage` and `package`.
  - Add the `.gitignore` entries named above.
- [x] **Step 2. Verify the test runner and record the exact unit-scoped command.** One smoke test imports the package. Run `uv run pytest tests/u1 -q` and record the command in `unit-test-instructions.md`.
- [x] **Step 3. CI helper scripts.**
  - `tools/ci/check_pins.sh`, bash 3.2-compatible, finds `latest` tags and version ranges in workflow, manifest and MCP files (REQ-112).
  - `tools/ci/check_req_citations.py` lists the REQ IDs of a unit that no test cites (REQ-151, the interim check until u2).
- [x] **Step 4. Write and run the helper scripts' tests.**
  - pytest for `check_req_citations.py`, 6 tests.
  - An assertion script for `check_pins.sh`, run by CI the way `test-guard.sh` is, with 6 cases.
  - ShellCheck on the shell script.
- [x] **Step 5. Workflows.**
  - `.github/workflows/python-quality.yml`, `terraform.yml` and `platform-render.yml`, with actions pinned by commit SHA and the least `permissions` each job needs.
  - `terraform.yml` assumes the plan role through OIDC only for pull requests from this repository, and plans only `permanent` and `lab`.
- [x] **Step 6. PR boundary.** I show you PR 0 and open it when you say so. After you merge it, you add the three checks to the `main` ruleset.

### PR 1: `feat/REQ-020-lab-vpc-eks-rancher`

Stories US2.1 and US2.2. Requirements: REQ-020, REQ-021, REQ-022, REQ-152, REQ-130.

- [x] **Step 7. `infra/aws/bootstrap/`.**
  - The state bucket: versioned, SSE-S3, public access blocked, TLS-only.
  - Its policy denies object reads to the coding agent's read-only role (REQ-013.1).
  - The README has the state-migration steps.
- [x] **Step 8. `infra/aws/permanent/` base.**
  - The AWS provider pinned to an exact version, with the lock file committed. Default tags `project`, `layer` and `teardown-policy`. The S3 backend.
  - Data sources for the three SSM parameters and the Route 53 zone.
  - The ACM certificate for `rancher.<domain>` with DNS validation.
  - The Cognito user pool with MFA required, your user, and the Rancher app client.
  - The Managed Grafana workspace, and your admin assignment.
  - The GitHub OIDC provider and the read-only CI plan role.
  - CloudWatch Transaction Search.
- [x] **Step 9. `infra/aws/lab/`.**
  - The VPC, two public subnets, the internet gateway and the security groups (SD-7).
  - EKS on the newest standard-support version: managed nodes (two t4g.large, IMDSv2 hop limit 1), its add-ons, and the private API with public access limited to the allow-list.
  - The Rancher host: t3.large with an encrypted volume. Its user data installs K3s and Rancher at pinned versions and writes its generated admin password to a secret, never to Terraform. Session Manager only.
  - The public and internal load balancers, with the ACM certificate and the health check chosen against the pinned Rancher version.
  - The public record, the private zone, and the outputs.
- [x] **Step 10. Rancher configuration, implemented as `tools/lab/configure_rancher.py`** (typed, idempotent, run by you). It:
  - waits for Rancher and signs in with the admin secret;
  - sets the server URL and configures Cognito sign-in;
  - creates the `agent-readonly` role, the `sre-agent` user and its token (30-day expiry), and writes the token to its store;
  - registers EKS;
  - points Fleet at `platform/` on `main` with the deploy key.
- [x] **Step 11. Write and run the configuration script's tests.** pytest against a mocked Rancher API, 8 tests:
  - idempotent re-run;
  - token written to the store and never printed;
  - role holds only read verbs and no Secrets (REQ-050.1);
  - Fleet target is `cloud=aws`;
  - and the failure paths.
- [x] **Step 12. Infrastructure checks.** `terraform fmt -check` and `terraform validate` on `bootstrap`, `permanent` and `lab`. `terraform plan` runs in CI once the bucket exists.
- [x] **Step 13. Documentation.**
  - `docs/runbooks/phase-1-skeleton.md`: prerequisites, apply order, the configuration script, teardown by hand, and the dead-letter check after each demo.
  - `docs/adr/0005-lab-cost-envelope-and-access.md`: the US$75 target, the two load balancers, Cognito and Managed Grafana.
- [x] **Step 14. PR boundary.** I open PR 1 when you say so. You:
  - apply `bootstrap` and move its state;
  - apply `permanent`, then `lab`;
  - run the configuration script;
  - check that a login without MFA fails (AC2.2.1).

### PR 2: `feat/REQ-023-demo-telemetry-alerts`

Story US2.3. Requirements: REQ-022, REQ-023, REQ-024, REQ-030, REQ-130.

- [x] **Step 15. Fleet bundles under `platform/`.**
  - The OpenTelemetry Demo chart, pinned by version, with images by digest, base flags in Git, and the load generator at its lowest setting.
  - The contrib Collector chart, pinned, configured with:
    - the metric allow-list, 10% trace sampling and warning-level logs;
    - the `cluster` and `cloud=aws` labels;
    - EKS Pod Identity for writing.
  - The `cloud=aws` overlay and the `fleet.yaml` files.
- [x] **Step 16. Terraform.**
  - In `permanent`: the Prometheus workspace; the lab topic (LC1) with its policy; the alert manager routing by `service` and `alertname` (10 s group wait, 15 s group interval, 1 h repeat); and the rule groups for the demo fault, carrying the five required labels (BR8.7).
  - In `lab`: the Collector's Pod Identity role.
  - In `infra/aws/dashboards`: the dashboard, read from `platform/dashboards/skeleton.json`.
- [x] **Step 17. Rendering and rule checks.**
  - `kustomize build` of the overlay and `helm template` of both charts.
  - The rule files checked with `promtool check rules`.
  - The pin check, and `terraform fmt` and `validate`.
- [x] **Step 18. PR boundary.** I open PR 2 when you say so. You apply `permanent`, `lab` and `dashboards`; Fleet deploys the bundles. You check that the flags match Git (AC2.3.1) and that labelled series appear (AC2.3.2).

### PR 3: `feat/REQ-030-intake-ledger`

Story US2.6. Requirements: REQ-030 to REQ-033, REQ-035, REQ-121, REQ-140, REQ-141.

- [x] **Step 19. Data model: `agents/contracts/`.** Pydantic v2 models for:
  - the alert notification (C1);
  - the incident with `schema_version` 1 (C3, `entities.md`);
  - the session start request (C4);
  - the agent result envelope (C5);
  - the notice (C7);
  - the dead-letter item.

  JSON Schema export.
- [x] **Step 20. Write and run the data model's tests.** 7 tests:
  - required fields and enums;
  - unknown fields ignored;
  - `schema_version`;
  - label length cut (BR1.4);
  - severity ranking (BR3.4);
  - the state machine table (BR3.7).
- [x] **Step 21. Data access: `agents/ledger/`.**
  - One-table layout with incident, open-incident marker and inbound-event items, with time-to-live on events.
  - `apply_alert` as one transaction, covering BR2.1 to BR2.5, BR3.1 to BR3.6, BR3.9 and BR3.10.
  - `advance` against the state machine, with conditional writes and retries (BR3.8).
  - The errors of contract C3.
- [x] **Step 22. Write and run the ledger's tests.** Against moto DynamoDB, 10 tests:
  - create, attach, duplicate;
  - resolved found through the firing record, also on a terminal incident;
  - unmatched resolved;
  - stale release by a new alert and by a repeat;
  - refused transition;
  - write conflict retried;
  - the 100-alert cap.
- [x] **Step 23. Business logic: `agents/intake/`.**
  - Topic check, validation and trimming (BR1.1 to BR1.7).
  - Fixed processing order.
  - The session decision and timestamps (BR4.1 to BR4.6), handing session starts to the session-start queue.
  - Dead-letter writes (BR6.1, BR6.2).
  - Logs and metrics with the allowed fields (OD-2, OD-3).
- [x] **Step 24. Write and run the intake's tests.** Unit tests plus moto integration, 10 tests covering scenarios S1 to S9, S13 and S15. Plus a burst test of 200 recorded alerts in mixed shapes, which checks that every alert is recorded or dead-lettered.
- [x] **Step 25. Business logic: `agents/notifier/`.**
  - Reads the alarm message and builds the fixed template.
  - Reads the secret at send time.
  - 3 capped retries, and never raises (BR6.3 to BR6.5).
- [x] **Step 26. Write and run the notifier's tests.** 6 tests:
  - posts;
  - retry then success;
  - every attempt fails, which is logged, with no exception;
  - the secret is missing;
  - no free text in the message;
  - the URL never appears in logs.
- [x] **Step 27. `tools/lab/replay_dead_letters.py`.** Recognises the three dead-letter shapes and replays each by its own path (BR6.6).
- [x] **Step 28. Write and run the replay tool's tests.** 5 tests: each shape, a dropped session start, and running twice.
- [x] **Step 29. Endpoint and environment.**
  - Lambda handlers for the intake and the notifier.
  - `tools/build/package.py`, the reproducible arm64 build with its manifest.
  - Terraform in `permanent`:
    - the incident table (35-day recovery, deletion protection), the session-start queue, the dead-letter queue and the operations topic;
    - both functions, with roles per SD-1, the asynchronous config and the on-failure destination;
    - the lab topic subscription;
    - log groups and alarms per `monitoring-design.md`;
    - reserved concurrency left unset until your quota increase.
- [x] **Step 30. Write and run the handlers' and packaging tests.** 6 tests:
  - handler wiring with moto;
  - the package manifest is identical across two builds.

  Plus `terraform fmt` and `validate`.
- [x] **Step 31. PR boundary.** I open PR 3 when you say so. You run `make package` and apply `permanent`. You then check AC2.6.1 to AC2.6.5 with the demo fault.

### PR 4: `feat/REQ-034-session-rancher-read`

Story US3.1. Requirements: REQ-034, REQ-050, REQ-102, REQ-104, REQ-106, REQ-121. Starts after ADR-0002.

- [ ] **Step 32. Business logic: `agents/starter/`.**
  - Reads the session-start queue.
  - Checks the incident first (BR4.4).
  - Starts the runtime.
  - Lets the queue retry, and the redrive dead-letter.
- [ ] **Step 33. Write and run the starter's tests.** 6 tests: start, duplicate ignored, terminal incident dropped, runtime refusal retried, redrive shape, replay.
- [ ] **Step 34. Business logic: `agents/session/` and `agents/investigator/`.**
  - The entry point accepts the start and runs the read in the background (PD-2).
  - A Strands agent with the Gateway MCP client and only `k8s_read`, a fixed instruction carrying no incident text, at most 3 steps, and the PD-5 timeouts.
  - The model ID comes from configuration.
  - `incident_id` goes on the spans.
  - The ReadCheck is built from the tool response.
  - The end write goes through the ledger (BR5.1 to BR5.10).
- [ ] **Step 35. Write and run the session's tests.** With a stub model and a stub tool, no real Bedrock call, 8 tests:
  - `read_ok`, `read_failed`, `model_made_no_call`, `step_cap_reached`, `session_error`;
  - a duplicate start;
  - the instruction holds no incident text;
  - the evidence comes from the tool, not the model.
- [ ] **Step 36. Endpoint and environment.** Terraform:
  - in `permanent`: the agent runtime (as code if the pinned provider supports it, otherwise an arm64 image), its role, the Gateway with its inbound authorizer, and the starter with its queue mapping;
  - in `lab`: the `k8s_read` target, LC19 and the token store, as ADR-0002 records.
- [ ] **Step 37. `tools/skeleton/verify.py`.** The skeleton verification, run by you. It:
  - polls the incident table and the metrics, read-only;
  - checks acceptance steps 3 to 6;
  - runs the 16 access reviews and the Gateway refusal check with the agent's token (BR7.1 to BR7.4);
  - prints a pass or fail per step.
- [ ] **Step 38. Write and run the verification script's tests.** 6 tests, against stubbed AWS and Kubernetes responses.
- [ ] **Step 39. Documentation and traceability.** The runbook's demo, verification and burst-test sections; `code-summary.md`; `traceability.json`; `source-manifest.json`.
- [ ] **Step 40. PR boundary.** I open PR 4 when you say so. You apply, inject the fault and run `verify.py`. That is the skeleton checkpoint, where you sign off.

## Story and requirement traceability

| Story | Acceptance criteria | Steps |
|---|---|---|
| US2.1 Provision the lab from a reviewed plan | AC2.1.1, AC2.1.2 | 5, 7, 8, 9, 12, 14 |
| US2.2 Reach the cluster through a hardened Rancher | AC2.2.1, AC2.2.2 | 9, 10, 11, 14, 15 |
| US2.3 Run the demo and see its telemetry | AC2.3.1, AC2.3.2 | 15, 16, 17, 18 |
| US2.6 Turn an alert into exactly one incident | AC2.6.1 to AC2.6.5 | 16, 19 to 31 |
| US3.1 A session reads through Rancher | AC3.1.1 to AC3.1.3 | 32 to 40 |
| Quality and evidence (REQ-150, REQ-151, REQ-112, REQ-152) | n/a | 1 to 6, and every test step |

## Dependencies on you

| Before | You need |
|---|---|
| Step 14 | the domain registered; the three SSM parameters; the deploy key in Secrets Manager |
| The burst test against the real lab | the Lambda concurrency increase |
| Step 32 | ADR-0002, from the Phase 0 spike |
