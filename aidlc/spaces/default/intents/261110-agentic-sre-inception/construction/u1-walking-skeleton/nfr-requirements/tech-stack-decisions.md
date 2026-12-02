# Tech stack decisions: u1-walking-skeleton

Sources:
- the stack constraints in `inception/requirements-analysis/requirements.md` ("Constraints"), revised for repository ADR-0013 (2026-12-01):
  - Azure, East US 2;
  - Claude on Microsoft Foundry (Haiku 5.5, Sonnet 5.5, Opus 5.5, hosted on Azure, Data Zone Standard);
  - Microsoft Agent Framework;
  - Entra ID managed identities and Key Vault;
  - Azure Monitor;
  - Python 3.12+ with `uv`, Terraform, and Rancher with Fleet.
- the contract decisions in `inception/contract-design/contract-summary.md`: Pydantic models in `agents/contracts/`, `schema_version` on every message, and one language (Python 3.12) for the intake functions and the agents;
- the unit decisions in `inception/units-generation/unit-of-work.md` (agents in one Foundry hosted-agent deployment, Q5);
- the planned and present stack in `aidlc/spaces/default/codekb/multi_cloud_agentic_SRE/technology-stack.md`;
- the u1 design in `construction/u1-walking-skeleton/functional-design/functional-spec.md` and `rules.md`;
- your answers in `nfr-requirements-questions.md`: Q1 (type checker) and Q2 (keep the incident history).

u1 is the first unit with Python, Terraform and Fleet code, so the choices here set the baseline for every later unit. This version replaces the AWS stack with its Azure counterparts; the quality requirements are unchanged.

## Quality requirements

| ID | Requirement (EARS) | Target | Verified by |
|---|---|---|---|
| REQ-150.1 | THE SYSTEM SHALL keep u1's Python code at 80% line coverage or more, and pass Ruff (lint and format), mypy in strict mode (Q1), and `terraform fmt -check` and `terraform validate` for its Terraform. Any shell script passes ShellCheck. | Every check passes; the floor is never lowered | CI on every PR |
| REQ-151.1 | THE SYSTEM SHALL cite, in each test and scenario, the REQ IDs it verifies, in the test name or its docstring. | Every u1 requirement is cited by at least one test | Until u2: before each PR, a search of the test suite lists u1's REQ IDs that no test cites, and the list must be empty. u2 replaces it with the CI traceability report. |

## Decisions

| Area | Choice | Why | Alternative not taken |
|---|---|---|---|
| Language | Python 3.12 for the Azure Functions and the hosted agent; the project declares `requires-python >= 3.12` | Contract design's one-language rule; supported by Azure Functions and Microsoft Agent Framework | A newer Python: must be supported by both runtimes first |
| Packaging | `uv`, with `uv.lock` committed | Team practice; the lock pins every package with hashes (REQ-112.1) | pip with requirements files: no single lock |
| Type checker | mypy in strict mode, with the Pydantic plugin | Your answer to Q1; pure Python, so it is pinned in `uv.lock` | pyright: needs Node.js and fetches from npm, outside the lock |
| Lint and format | Ruff | Team practice | Black with Flake8: two tools for one job |
| Tests | pytest with pytest-cov; in-memory fakes behind small ports for Cosmos DB, Service Bus and Key Vault; recorded fixtures for Azure Monitor common-alert-schema notifications and tool gateway responses | Team practice; tests never call real cloud write APIs | Tests against a live subscription: forbidden by the team practice |
| Contracts | Pydantic v2 models in `agents/contracts/`, exporting JSON Schema | Contract design Q1 | Hand-written JSON Schema: drifts from the code |
| Azure access | The Azure SDK for Python (`azure-identity`, `azure-cosmos`, `azure-servicebus`, `azure-keyvault-secrets`), signing in with the managed identity | The standard SDKs; pinned by the lock | REST calls by hand |
| Function runtime | Azure Functions, Python v2 programming model: an HTTP trigger for the action-group webhook, a Service Bus trigger for the intake consumer, and a timer trigger for the recovery sweep (BR2.5) | Contract C1; BR1.1, BR2.5 | Container Apps jobs: more to run for three small handlers |
| Logs and metrics | OpenTelemetry through the Azure Monitor OpenTelemetry distro, to Application Insights | Structured logs, metrics and traces with one SDK (REQ-103.2, REQ-104.1, REQ-140.4) | Hand-rolled logging and metrics |
| Identifiers | ULIDs for incident IDs, through `python-ulid` | Contract C3; sortable by creation time | UUIDv4: not sortable |
| Agent framework | Microsoft Agent Framework (`agent-framework-anthropic`, pinned by exact version because it is a prerelease), with its MCP client calling the tool gateway, run as a Foundry hosted agent | ADR-0013; units Q5; the same path later agents use | Calling Claude directly: would not prove the agent path (Q5) |
| Model | Claude Haiku 5.5 on Microsoft Foundry (Azure-hosted, Data Zone Standard), called through `AnthropicFoundry` with the managed identity's Entra token; its deployment name read from configuration | REQ-107, REQ-108; small tier for one fixed read (BR5.9, BR10) | Sonnet 5.5: costs more and is not needed for one read |
| Incident store | Cosmos DB for NoSQL, serverless, in the permanent layer: one container partitioned by `service`, with ETag-checked transactional batches and item time-to-live | Contract C3; the single atomic write of BR2.2 and BR3.1; no idle cost (Q2) | A relational database: idle cost and more to run |
| Alert delivery | Azure Monitor managed Prometheus alert rules, then the action group's webhook (Entra token), then the intake function, which queues to the Service Bus queue "alerts"; its dead-letter sub-queue | Contract C1; BR1.1; requirements | Event Grid: adds a hop with no gain |
| Human channel | Slack incoming webhook; URL in Key Vault as `slack-webhook-url` | ADR-006; REQ-103 | none |
| Kubernetes read | `rancher-ai-mcp`, or a generic Kubernetes MCP server through the Rancher proxy, as a tool gateway target | Contract C9; the gateway spike (BR9.1) decides which | Direct Kubernetes API access: bypasses Rancher |
| Infrastructure code | Terraform with the `azurerm` and `azapi` providers pinned to exact versions, lock file committed. `azapi` (with API version `2025-10-01-preview`) for the Foundry resource, its project and the Claude deployments, whose `modelProviderData` comes from a variable set outside Git. Two root modules under `infra/azure`: a permanent layer and a lab layer (REQ-131.1). | Team practice; Q2; ADR-0013 | One root module: teardown would delete the incident history |
| Cluster delivery | Fleet bundles under `platform/` with a `cloud=azure` kustomize overlay. The OpenTelemetry Demo comes from its Helm chart, pinned by version, with images pinned by digest. | Team practice; REQ-022, REQ-023 | Applying manifests by hand: forbidden |
| Telemetry pipeline | An OpenTelemetry Collector exporting metrics to Azure Monitor managed Prometheus, and logs and traces to Log Analytics and Application Insights; one Azure Managed Grafana dashboard | REQ-024 | Grafana in the cluster: declined in requirements Q17 |

## Fallbacks for the newer parts

- **Foundry hosted agents.** If the gateway spike (BR9.1) shows they cannot be kept to the gateway, the agents run on Azure Container Apps instead (units Q5 option A); the code is the same Agent Framework app in a container.
- **`agent-framework-anthropic` (prerelease).** Pinned by exact version and upgraded only in its own PR. If a release breaks the session, the session code keeps working against the `anthropic` SDK's `AnthropicFoundry` client directly, which the 2026-12-01 model test proved.
- **Claude quota.** Rechecked before B1 PR 4 and each gate (delivery dependency D3); no quota means agent work stops and an ADR is written (requirements risk R11).

## Checked or chosen in Infrastructure Design

- How a Foundry hosted agent is declared in Terraform (`azapi` resource type and API version), and how it is invoked by the intake function's managed identity.
- The tool gateway product, once the spike (BR9.1) has chosen it, and how its Terraform is written.
- How the hosted agent is packaged: a container image in Azure Container Registry, pinned by digest, or code deployment.
- The Collector distribution.

## For Code Generation

- u1's first Python PR adds a CI job for Ruff, mypy, pytest and the coverage floor. That job lives under `.github/`, which REQ-001 and REQ-007 make a protected path. You review that PR as a guardrail change; once u2 exists, it needs your `guardrail-change` label.
