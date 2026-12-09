# Code summary: u1-walking-skeleton

u1 is the walking skeleton. An alert in the lab reaches the intake and opens one incident. The incident starts one agent session, and the agent makes one read-only call to Kubernetes through the tool gateway and Rancher.

It was first built on AWS (PRs #5 to #34, summarized at the end). After ADR-0013 it was rebuilt on Azure in seven planned pull requests, PR 0 to PR 6, plan Steps 1 to 38. All of them are merged; `main` is at `dd03c0d`. You applied and deployed each one from `main`, and the skeleton verification passed on the live lab: 6 of 6 at Step 36, and again after each telemetry change in Step 37.

## Files

`source-manifest.json` lists the 379 paths u1 created, changed or deleted, across both builds. The Azure build, by pull request:

| Plan PR | Merged as | What it added or changed |
|---|---|---|
| PR 0, tool gateway spike | #39 | `tools/spikes/gateway/` (probe, stub server, spike agent, kill switch), its tests, `docs/evidence/gateway-spike/`, ADR-0014 (API Management Consumption chosen) |
| PR 1, Azure CI and Python stack | #42 | `pyproject.toml` and `uv.lock` with the Azure packages, `.python-version` 3.12, the CI workflows planning Azure through GitHub OIDC, `tools/ci/check_plan.py` |
| PR 2, lab network, AKS and Rancher | #43, #44, #45 | `infra/azure/bootstrap.sh`, `tools/tf.sh`, `infra/azure/permanent`, `infra/aws/dns` (the DNS delegation), then `infra/azure/lab` and `tools/lab/configure_rancher_azure.py`; ADR-0015 (machine size) |
| PR 3, demo telemetry and alert rule | #48, #49 | `platform/overlays/azure`, `platform/otel-collector/values-azure.yaml`, the Grafana dashboard, the alert rule and its tests; ADR-0016, ADR-0017 |
| Between PR 3 and PR 4 | #51 to #59, #61, #62 | Licence and security policy, the guard hook fix, checks over every script and workflow, the forecast-spend alert and the Rancher host's nightly stop, the Azure lab runbook and the ADR index, and the AWS infrastructure removed; ADR-0018, ADR-0019 |
| PR 4, intake, ledger, starter, notifier, sweep | #63, #64, #65 | `agents/functions/` (four Function apps), `agents/intake/{webhook,consumer}.py`, `agents/secure_webhook.py`, the Cosmos DB ledger store, the starter, notifier and sweep on Azure, `agents/azure.py`, the pipeline's Terraform (Service Bus, Cosmos DB, the Function app module), `tools/lab/replay_dead_letters.py` ported; ADR-0020, ADR-0021 |
| PR 5, keyless session and Rancher read | #67 to #74 | The Foundry project and Claude deployments, the hosted agent `sre-skeleton` (`agents/session/`, `agents/starter/hosted_agent.py`, `tools/deploy/hosted_agent.py`), the session's gateway client `agents/investigator/tool_gateway.py`, the read server `agents/read_server/` on Container Apps, the gateway's policy `infra/azure/permanent/policies/tool-gateway.xml`, `tools/skeleton/verify.py` for Azure, then fixes found while applying; ADR-0022, ADR-0023 |
| PR 6, retire the AWS build and port telemetry | #75, #76, #77, #78 | The AWS code, fixtures and packages removed; `agents/telemetry.py` exports logs and metrics through OpenTelemetry, each process under its own role, and the read server gets its telemetry settings; ADR-0024 |

Files that were in the project before this work and were changed, each in its own reviewed pull request:
- `.gitignore`, as the plan said;
- `README.md` (#41, #54, #61, #62, #63) and `CLAUDE.md` (#54), for the move to Azure and the build's progress;
- `docs/plan.md` (#17), and `docs/runbooks/phase-0.md` (#8), during the AWS build;
- ADR-0001 and ADR-0004 (#61), with the ADR index.

## Key implementation decisions

- **The path.**
  1. An Azure Monitor alert rule fires. Its action group calls the intake's secure webhook with an Entra token.
  2. The intake checks the token and the alert rule's name, answering 401, 403 or 503 when they fail, and puts the notification on the Service Bus queue `alerts` (BR1.1).
  3. The pipeline app's consumer applies the alert to the ledger in Cosmos DB. When the incident needs a session, it puts a start on the queue `session-starts`.
  4. The starter app starts one run of the Foundry hosted agent `sre-skeleton` per incident, in background mode.
  5. The session calls Claude Haiku 5.5 (Data Zone Standard) with its managed identity's Entra token. It makes one `tools/call` of `k8s_read` through API Management.
  6. The gateway adds the Rancher token from Key Vault and calls the read server. The read server lists the namespace's pods through Rancher as `sre-agent`.
  7. The session records the result on the incident and ends it `escalated`.
- **The ledger** keeps one state machine over a store port (`agents/ledger/store.py`), with a Cosmos DB store at Strong consistency.
- **Nothing is dropped.**
  - A Python function cannot settle a Service Bus message, so the consumer and the starter raise. The queue's delivery limit then dead-letters the message (ADR-0020).
  - The notifier posts a fixed notice with no alert content.
  - `replay_dead_letters.py` replays each kind of dead letter safely.
- **The tool gateway** is API Management Consumption (ADR-0014).
  - Its catalogue is static, with one tool.
  - Its policy refuses by kill switch, method and catalogue before it checks the token (ADR-0022), and logs each refusal with the incident ID (BR9.3).
  - The kill switch is a named value. Measured on the lab: on in 21 s, off in 9 s (REQ-100).
- **Only the gateway reaches a tool** (BR9.2).
  - The read server is our own small MCP server on Container Apps, with one replica.
  - Container Apps authentication and the server itself admit only the gateway's identity (ADR-0022).
- **Keyless.**
  - Foundry has `disableLocalAuth`.
  - The session takes a token for `https://ai.azure.com/.default` and refuses to start if a key is configured (BR10.1).
  - The three deployments are Haiku, Sonnet and Opus 5.5, version 2, Data Zone Standard (BR10.2).
- **Telemetry** (ADR-0024).
  - Each process exports through OpenTelemetry to `appi-sre-lab`, signed in with Entra.
  - A metric view per name keeps OD-3's names, which the SDK would otherwise lowercase.
  - The Function apps report under their site names, and the session under the hosted agent's role.
  - The hosted agent's own telemetry uses its own setting (ADR-0023).
- **Infrastructure.**
  - `bootstrap.sh` makes the state storage, the App Configuration store and CI's read-only plan identity.
  - `permanent` holds what survives a lab rebuild; `lab` reads `permanent`'s applied outputs.
  - CI plans each root with the read-only identity. You apply from `main`.
  - The Rancher host stops nightly at 03:00 UTC, and a forecast-spend alert guards the budget.

## Tests

Run in the project on 2026-12-09, on `main` at `dd03c0d` (plan Step 38):

- **`make check`** (the measure CI enforces):
  - 352 passed, 1 skipped, coverage 91.22% against the 80% floor;
  - Ruff check and format pass on 121 files, and mypy finds no issues in 68 source files;
  - the guard hook's assertions: 181 passed;
  - the pin check's tests: 6 passed.
- **u1's own command** in `unit-test-instructions.md`, `uv run pytest tests/u1 -q`: 341 passed, 1 skipped. Its coverage command gives 96.29% over u1's code (`agents`, `tools/ci`, `tools/lab`, `tools/build`, `tools/skeleton`).
- **REQ citations:** all 48 REQ IDs in `tests/u1/req-ids.txt` are cited by a test.
- **Terraform:**
  - `fmt -check -recursive` passes on `infra/azure/permanent`, `infra/azure/lab` and `infra/aws/dns`;
  - `validate` passes on all three;
  - CI planned each pull request's Terraform with the read-only identity.
- **CI on `main` at `dd03c0d`:** `python-quality` passed, including the alert rule test with promtool.
- **On the live lab:**
  - the skeleton verification passed 6 of 6 three times: at Step 36, after #76, and after #77 and #78;
  - the last run took 20.5 s from alert to record and 40.6 s to the session's end, with one read of 25 pods and 36 of 36 access reviews;
  - 0 dead letters after each run;
  - the telemetry check passed 6 of 6.

## Tests written but not executed in this stage

- **The alert rule test, on this machine.** promtool is not installed here, so it was skipped. CI installs promtool and ran it on `main`.
- **`kustomize build`, `helm template` and ShellCheck** were not run here for Step 38. No pull request in Step 37 changed `platform/` or a shell script, and CI ran them on the pull requests that did.
- **Agent evaluation scenarios.** None exist yet. The evaluation harness belongs to a later unit, and `check_req_citations.py` stands in for it (REQ-151).
- **A live 200-alert burst.** The burst test runs on 200 recorded single-alert notifications. A live burst waits for performance validation.

## Deviations from the plan

Each is recorded with its reason in the stage diary (`memory.md`), and the larger ones in ADRs:

- **PR 0:** one app registration was the audience of both the gateway and the stub. The stub ran on Container Apps, not on the Rancher host.
- **PR 1:** the AWS packages stayed until Step 37, because the code still being ported imported them (your decision of 2026-12-02).
- **PR 2:** split into 2a and 2b, because `lab` reads `permanent`'s applied state. The Rancher script prints the AKS registration commands for you to run.
- **Between PR 3 and PR 4:** a hardening run, and the AWS infrastructure removed ahead of PR 4 (ADR-0018, ADR-0019).
- **PR 4:** Service Bus dead-letters through the queue's delivery limit, and session-start retries are spaced inside the function (ADR-0020). ADR-0021 records nine infrastructure departures: the function apps declared with `azapi`, Cosmos DB at Strong consistency, extra data roles, and globally named resources carrying the subscription's suffix among them.
- **PR 5:**
  - split into 5a and 5b, as PR 2 was;
  - the read server is our own MCP server on Container Apps, not `rancher-ai-mcp` on the Rancher host (ADR-0022);
  - the session calls the gateway with its own small JSON-RPC client;
  - the verification runs as `uv run python -m tools.skeleton.verify --settings <(permanent output) --settings <(lab output) --since ...`, not the plan's `tools/skeleton/verify.py --cloud azure`;
  - fixes found while applying: #68, #69 (ADR-0023), #71, #72, #73, #74.
- **PR 6:** split into 6a (remove the AWS build) and 6b to 6d (port telemetry, ADR-0024), because porting telemetry needed an apply and redeploys.
- **Process:** a few edits were made through a shell one-liner, not the file tools. Each is noted in the diary and was checked afterwards.

## Open for the skeleton sign-off

- The recorded verification command still runs `terraform test` in the four AWS roots, which no longer exist. It needs replacing with one for the Azure build.
- ADR-0023 is Proposed and ADR-0024 is Proposed; both are deployed and verified.

## The earlier AWS build (#5 to #34)

The first build ran the same path on AWS: SNS, Lambda, DynamoDB and AgentCore, with the read server on the Rancher host behind AgentCore Gateway. It was applied and partly verified, 3 of 5 steps, until Bedrock access was declined on 2026-11-21. ADR-0013 moved the system to Azure, and PR 6 and #62 removed what was left of it. Its decisions and departures are in ADR-0002 to ADR-0009 and in this stage's records up to #34.
