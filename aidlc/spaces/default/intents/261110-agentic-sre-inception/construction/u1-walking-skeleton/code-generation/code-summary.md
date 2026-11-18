# Code summary: u1-walking-skeleton

u1 is the walking skeleton: an alert in the lab reaches the intake, opens one incident, starts one agent session, and the agent makes one read-only call to Kubernetes through Rancher. It was built in five pull requests, in the plan's order. PRs 0 to 3 are merged and were checked on the live lab. PR 4 is built on the branch `feat/REQ-034-session-rancher-read` and is not committed yet.

## Files

`source-manifest.json` lists all 165 paths u1 created or changed. By pull request:

| PR | Merged as | What it added |
|---|---|---|
| PR 0, CI checks (#5) | `208feaa` | The three workflows (`python-quality`, `terraform`, `platform-render`), `tools/ci/check_pins.sh` and its assertion script, `tools/ci/check_req_citations.py`, `pyproject.toml`, `uv.lock`, `.python-version`, the `Makefile`, the `agents` package and the smoke test |
| PR 1, lab VPC, EKS and Rancher (#6) | `855cafa` | `infra/aws/bootstrap`, the base of `infra/aws/permanent` and `infra/aws/lab`, `tools/lab/configure_rancher.py`, `tools/lab/rancher_host/put_secret_value.py`, the runbook `docs/runbooks/phase-1-skeleton.md`, ADR-0005 |
| Fixes found while applying PR 1 (#8, #9, #10, #12, #14) and ADR-0005 accepted (#7) | `af31ccc`, `a61ed55`, `15fabc4`, `c0b187c`, `aafd743`, `f5efbc7` | Paste-safe runbook steps, the operator's admin binding through Rancher's `/v1` API, waiting for a Ready cluster, logging sessions out, and two permissions of the CI plan role |
| PR 2, demo, telemetry and alert rule (#11), and #13 | `7b00551`, `7f2a56a` | The Fleet bundles under `platform/`, the Prometheus workspace, the alert manager and rule groups, the `infra/aws/dashboards` root, the Collector's role, ADR-0006 |
| PR 3, alerts to incident records (#15), with #17 and #19 | `daa2a4f`, `f2ccb00`, `b4f9ef8` | `agents/contracts`, `agents/ledger`, `agents/intake`, `agents/notifier`, `agents/telemetry.py`, `agents/aws.py`, the pipeline's Terraform, `tools/build/package.py`, `tools/lab/replay_dead_letters.py`, then doc corrections and the functions' reserved concurrency |
| PR 4, the session reads through Rancher | not yet committed | `agents/starter`, `agents/session`, `agents/investigator`, `tools/skeleton/verify.py`; in `permanent`, `session.tf`, `gateway.tf`, `starter.tf` and the read server's certificate; in `lab`, `rancher_mcp.tf` and `templates/rancher-mcp.yaml.tftpl`; changes to `agents/aws.py`, two contracts, `tools/build/package.py` (the runtime package) and `tools/lab/configure_rancher.py`; ADR-0007; the runbook's PR 4 steps, burst test, checks, teardown, rollback and failure guide |

Three files that were in the project before this work were changed:
- `.gitignore`, as the plan said;
- `docs/runbooks/phase-0.md`, in #8, which made its bootstrap steps safe to paste;
- `docs/plan.md`, in #17: the corrections to the X-Ray exception, the AC2.2.2 check and the model note.

## Key implementation decisions

- **The path.** A Prometheus rule fires, the alert manager publishes to the lab topic, and the intake Lambda records the alert in the incident table. When the incident needs a session, the intake puts a start on the session-start queue.
  - The starter Lambda reads that queue and starts one AgentCore Runtime session per incident. The session ID is `sre-lab-incident-<incident ID>`, so a repeated start reaches the same session.
  - The session runs a Strands agent whose only tool is the Gateway's `k8s-read___listKubernetesResources`.
  - The Gateway signs callers in with IAM. It reaches the read server through a managed VPC Lattice endpoint and an internal load balancer. The read server is `rancher-ai-mcp` with `--read-only`, in K3s on the Rancher host, and it reads EKS through Rancher as `sre-agent`.
  - The session records its result on the incident through the ledger and ends the incident `escalated`.
- **Contracts** are Pydantic v2 models with a JSON Schema export: C1, C3, C4, C5, C7 and the dead-letter item.
- **The ledger** keeps incidents, open-incident markers and inbound events in one DynamoDB table.
  - Each alert is applied in one transaction. Idempotency keys are kept 14 days.
  - State changes are conditional writes against the state machine.
  - Writes the ledger cannot make are retried, then dead-lettered.
- **Nothing is dropped.** Bad notifications, store failures and refused session starts go to the dead-letter queue. A CloudWatch alarm posts a fixed Slack notice with no alert content, and `replay_dead_letters.py` replays each shape safely.
- **The session**:
  - its model is named in configuration: Claude Haiku 4.5 through its `us.` inference profile (BR5.9);
  - its instruction is fixed and holds no incident text;
  - it takes at most 3 steps, with the PD-5 timeouts;
  - every model and tool call carries the incident ID on its span;
  - the ReadCheck evidence comes from the tool's response, never from the model.
- **The Gateway's catalogue is static, with one tool** (C9), so it never synchronizes and offers no other. ADR-0007 (Accepted) records where the read server runs and why.
- **Least privilege:**
  - each workload role names its resources;
  - the runtime may invoke only the skeleton profile and the model it routes to;
  - the starter may invoke only the runtime's DEFAULT endpoint;
  - the Gateway's role may read only the `sre-agent` token's secret;
  - the coding agent's and CI's roles are refused both Rancher secrets.
- **Packages are named by the hash of their sources**, so CI plans without them, and an apply stops until the matching packages are built. The runtime is deployed as code from S3: the pinned provider supports it, so no image is built.
- **Telemetry:**
  - logs carry only allowed fields;
  - metrics go to `SreLab/Skeleton` (embedded metric lines from the functions, PutMetricData from the runtime);
  - spans go to AgentCore Observability and X-Ray.

## Tests

Run in the project on 2026-11-14:

- **`uv run pytest tests/u1 -q`:** 142 passed.
  - contracts 7, ledger 10, intake 13, notifier 8, starter 7;
  - session 32 (session 11, Gateway client 15, runtime wiring 4, entry point 2);
  - AWS clients 5, smoke 1;
  - tools: CI 11, lab 26, build 4, skeleton verification 18.
- **u1's coverage command** in `unit-test-instructions.md`: 142 passed, at 94.67% over u1's own code (`agents`, `tools/ci`, `tools/lab`, `tools/build`, `tools/skeleton`).
  - After the review, at your request, the command was scoped to those paths. Its earlier `--cov=tools` also took in the Phase 0 spike scripts under `tools/spikes/` (#21, outside u1), which `tests/u1` does not run, so it reported 66.46%.
  - The lowest file is `agents/session/session.py`, at 82%. The runtime entry point `agents/session/main.py` is at 100%, with the two tests added after the review.
- **The full suite** (`make coverage`, the measure CI enforces): 189 passed, which is u1's 142 plus 47 spike tests, at 91.64% against the 80% floor.
- **Lint and types:**
  - `make lint`: Ruff check and format, 81 files;
  - `make typecheck`: mypy strict, 45 source files.
  - Both pass.
- **REQ citations:** all 38 REQ IDs in `tests/u1/req-ids.txt` are cited by a test (`check_req_citations.py`).
- **Terraform:**
  - `fmt -check -recursive` on `infra/aws` passes;
  - `validate` passes on `permanent` and `lab`;
  - `terraform test` passes 7 of 7 in `permanent` and 6 of 6 in `lab`. It plans with a mock provider and calls no AWS API.
- **The pin check** on the read server's manifest finds nothing. PR 4's runtime dependencies are pinned exactly.
- **Run by the developer agent and not repeated here:**
  - `make package`: the runtime package is 40 MB zipped and 93 MB unzipped, under AgentCore's limits of 250 and 750 MB;
  - `uv lock --check`;
  - `bash -n` on the rendered Rancher user data, with the read server on and off.

## Tests written but not executed in this stage

- **The skeleton verification against the lab**, `uv run python -m tools.skeleton.verify --since "$SINCE"`. It ran here against stubs only. A live run needs, first:
  - the packages built;
  - `permanent` applied;
  - the read server's image pushed;
  - the lab rebuilt and Rancher configured;
  - the demo fault set.

  Its read and end-write steps also need Bedrock. AWS still blocks model calls for the account (Error 002, support case open), so until that is lifted, sessions end `session_error`.
- **AC3.1.1 to AC3.1.3 on the live lab**, for the same reason.
- **A live 200-alert burst.** The plan's burst test runs on 200 recorded alerts (PR 3). A live burst needs a publisher tool that the plan never included; the runbook points to the recorded test.
- **CI on PR 4.** The PR is not open yet. CI runs the same Python checks, the Terraform plans with the read-only role, and the render checks.
- **Checks that PR 4 does not affect** were not run again here: ShellCheck and `test-check-pins.sh`, `kustomize build`, `helm template`, `promtool`, and the `bootstrap` and `dashboards` roots. CI runs them.
- **Agent evaluation scenarios.** None exist yet. The evaluation harness belongs to a later unit, and REQ-151's interim check, `check_req_citations.py`, stands in for it.

## Deviations from the plan

PR 1:
- **No deploy key.** The repository is public, so Fleet reads `platform/` on `main` over HTTPS with no credentials (Step 10 said a deploy key).
- **A fourth SSM parameter**, `/sre-lab/domain-name`.
- **The bootstrap layer's local state was lost** before its move to S3. #8 added the import recovery to the runbook.
- **The script skipped registration on the first run**, because the new cluster record read "active" before it had conditions. The cluster was registered from Rancher's UI, and #10 made the script wait for the Ready condition.
- **Rancher 2.15 refused the v3 admin binding.** #9 binds the operator through `/v1` with the principal name.
- **A hand-typed Identity Center user ID was wrong**, and the Grafana role association failed. #10 made the runbook look the ID up from the signed-in name.
- **#12 and #14, the CI plan role's OIDC subject and two read permissions, were applied from their branches before merge**, at your choice. That is a one-time exception to applying from merged `main`: the required plan check could not pass until the role could be assumed.

PR 2:
- **ADR-0006 removed the demo's flag UI.** You set faults by editing the ConfigMap `flagd-base-flags`.
- **#13 set the Prometheus workspace in the Collector's values** after PR 2 merged.
- **#17 corrected the runbook and `docs/plan.md`.**

PR 3 (#15) lists its own departures in its PR body:
- the intake's role has only GetItem and UpdateItem;
- the notifier reads metrics on `*`;
- the secret is named by its ARN pattern;
- the package is named by a hash;
- C3 and C7 gain additive fields;
- there is a new `NotificationsRejected` metric, and no "too many series" alarm;
- the burst fixtures are generated;
- there is a schema export module.

#19 set the functions' reserved concurrency (intake 10, notifier 2) after the account's Lambda limit was raised. Step 29 had left it unset until then.

Between PR 3 and PR 4, the Phase 0 spikes ran. ADR-0002 and ADR-0003 were accepted in #24, so PR 4 started after ADR-0002, as the plan requires. The spike scripts (#21) are outside u1.

PR 4:
- **Built before Bedrock access.** Its tests use a stub model and a stub tool. No real model call was made.
- **`agents/aws.py` now uses botocore's `total_max_attempts`.** PR 3 set `max_attempts`, which botocore counts as retries, so each client made one attempt more than RD-3 says. At your choice after the review, that fix went to its own pull request, #26, which changes the intake's and the notifier's clients. PR 4 builds on it and adds the runtime-start and model clients.
- **The runtime sends its metrics with PutMetricData**, not embedded metric lines (OD-3), because nothing documents AgentCore collecting embedded metrics from the runtime's output.
- **The starter's queue mapping runs 5 at once**, matching its reserved 5. `scalability-design.md` asked for 3 only while the account's limit was 10.
- **Where the read server runs (ADR-0007, Accepted).** It runs in K3s on the Rancher host, with TLS and without `--insecure`. It sits behind a third internal load balancer, the only one that keeps invalid header fields, so `R_token` survives.
  - The token's secret now holds `{"token": ...}`, the form the Gateway's credential provider reads.
  - The lab's Rancher cluster ID goes to the SSM parameter `/sre-lab/rancher-cluster-id`.
  - The image is built once from the pinned commit and pushed to a new ECR repository in `permanent`. It is pulled by digest through Kubernetes' ECR credential provider (v1.31.7, SHA-256 pinned).
  - A second ACM certificate covers `rancher-mcp.<domain>`.
- **Choices no design document fixed:**
  - sessions idle out after 120 s and end after 900 s at most;
  - `AWS_REGION` is set in the runtime's environment;
  - the runtime's role can get its own workload-identity token and read its code package;
  - the Gateway sends application logs only;
  - `verify.py` waits up to 20 minutes for the incident.
- **The runtime's log group is created in Terraform**, with 14-day retention. If AgentCore creates the group first, the apply stops there, and the runbook gives the `terraform import` that recovers it.
- **More tests than the plan named:** Step 33 named 6 and there are 7. Step 35 named 8 and there are 32, across four files. Step 38 named 6 and there are 7 test functions, with 18 cases.

## Not proven until the first apply of PR 4

- The shape of the Gateway target's static tool list, `{"tools": [...]}`. AWS documents only that it follows the MCP specification.
- That the Gateway's role reads the token from our own secret (the `EXTERNAL` source).
- That Rancher 2.15.3 with external TLS fills `internal-server-url` and `internal-cacerts`.
- That K3s v1.36 passes the credential provider's default paths to its kubelet.
- That AgentCore accepts `AWS_REGION` in the runtime's environment.
- That `opentelemetry-instrument` is found when the runtime starts.
- That `sre-agent` can read the cluster record when the server looks the cluster up by ID.
- The shape of the read server's answer to a pod listing. `agents/investigator/k8s_read.py` reads it as `{"llm": ...}`, and ADR-0002 recorded only that HTTP mode returns `uiContext` beside `llm`. Any other shape ends every read `read_failed` (`invalid_response`), so the first live run records a real answer as a test fixture.
- That AgentCore does not create the runtime's log group before Terraform does. If it does, the apply of `permanent` stops, and runbook step 14 imports the group.

The runbook's "When something fails" section says what to check for most of these.

## Decisions after the review

- **ADR-0007:** you accepted it as written.
- **The `agents/aws.py` retry fix:** moved to its own pull request, #26, to be merged before PR 4.
- **A live 200-alert burst:** not in u1. The recorded burst test stays. A live burst waits for performance validation.
- **The review's minor points:**
  - u1's coverage command is scoped to u1's own code;
  - the two items above join the unproven list;
  - `agents/session/main.py` has tests.
