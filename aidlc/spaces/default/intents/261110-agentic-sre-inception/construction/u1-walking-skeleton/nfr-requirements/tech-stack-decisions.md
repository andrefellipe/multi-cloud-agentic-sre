# Tech stack decisions: u1-walking-skeleton

Sources:
- the stack constraints in `inception/requirements-analysis/requirements.md` ("Constraints": AWS `us-east-1`, AgentCore, Strands Agents, Claude on Bedrock, Python 3.12+ with `uv`, Terraform, Rancher with Fleet);
- the contract decisions in `inception/contract-design/contract-summary.md` (Pydantic models in `agents/contracts/`, `schema_version` on every message);
- the planned and present stack in `aidlc/spaces/default/codekb/multi_cloud_agentic_SRE/technology-stack.md`;
- the u1 design in `construction/u1-walking-skeleton/functional-design/functional-spec.md` and `rules.md`;
- your answers in `nfr-requirements-questions.md`: Q1 (type checker) and Q2 (keep the incident history).

u1 is the first unit with Python, Terraform and Fleet code, so the choices here set the baseline for every later unit.

## Quality requirements

| ID | Requirement (EARS) | Target | Verified by |
|---|---|---|---|
| REQ-150.1 | THE SYSTEM SHALL keep u1's Python code at 80% line coverage or more, and pass Ruff (lint and format), mypy in strict mode (Q1), and `terraform fmt -check` and `terraform validate` for its Terraform. Any shell script passes ShellCheck. | Every check passes; the floor is never lowered | CI on every PR |
| REQ-151.1 | THE SYSTEM SHALL cite, in each test and scenario, the REQ IDs it verifies, in the test name or its docstring. | Every u1 requirement is cited by at least one test | Until u2: before each PR, a search of the test suite lists u1's REQ IDs that no test cites, and the list must be empty. u2 replaces it with the CI traceability report. |

## Decisions

| Area | Choice | Why | Alternative not taken |
|---|---|---|---|
| Language | Python 3.13 for the Lambda functions and the agent runtime; the project declares `requires-python >= 3.12` | Newest version supported by Lambda and Strands Agents; the longest support window | Python 3.12: equally supported, but reaches end of life a year earlier |
| Packaging | `uv`, with `uv.lock` committed | Team practice; the lock pins every package with hashes (REQ-112.1) | pip with requirements files: no single lock |
| Type checker | mypy in strict mode, with the Pydantic plugin | Your answer to Q1; pure Python, so it is pinned in `uv.lock` | pyright: needs Node.js and fetches from npm, outside the lock |
| Lint and format | Ruff | Team practice | Black with Flake8: two tools for one job |
| Tests | pytest with pytest-cov; moto for AWS service fakes; recorded fixtures for SNS messages and Gateway responses | Team practice; tests never call real cloud write APIs | Tests against a live account: forbidden by the team practice |
| Contracts | Pydantic v2 models in `agents/contracts/`, exporting JSON Schema | Contract design Q1 | Hand-written JSON Schema: drifts from the code |
| AWS access | boto3 | The standard SDK; pinned by the lock | none considered |
| Lambda utilities | Powertools for AWS Lambda (Python): Logger and Metrics | Structured logs and embedded metrics with little code (REQ-103.2, REQ-140.4). Its idempotency helper is not used, because the ledger's single write does that job (BR2.2). | Hand-rolled logging and metrics |
| Identifiers | ULIDs for incident IDs, through `python-ulid` | Contract C3; sortable by creation time | UUIDv4: not sortable |
| Agent framework | Strands Agents, with its MCP client calling the Gateway | Requirements constraint; the same path later agents use | Calling Bedrock directly: would not prove the agent path (Q5) |
| Model | Claude Haiku 4.5 through a `us.` inference profile, its ID read from configuration | Requirements constraint; small tier for one fixed read (BR5.9) | Sonnet: costs more and is not needed for one read |
| Incident store | DynamoDB on-demand, with conditional writes and transactions, in the permanent layer | Contract C3; the single atomic write of BR2.2 and BR3.1; no idle cost (Q2) | A relational database: idle cost and more to run |
| Alert delivery | Managed Prometheus alert manager, then the SNS lab topic, then the intake function; an SQS dead-letter queue | Contract C1; requirements | EventBridge: not a receiver the alert manager offers |
| Human channel | Slack incoming webhook; URL in Secrets Manager as `sre-lab/slack-webhook-url` | ADR-006; REQ-103 | none |
| Kubernetes read | `rancher-ai-mcp`, or a generic Kubernetes MCP server through the Rancher proxy, as a Gateway target | Contract C9; the Phase 0 spike (ADR-0002) decides which | Direct Kubernetes API access: bypasses Rancher |
| Infrastructure code | Terraform, AWS provider pinned to an exact version, lock file committed. Two root modules under `infra/aws`: a permanent layer and a lab layer (REQ-131.1). | Team practice; Q2 | One root module: teardown would delete the incident history |
| Cluster delivery | Fleet bundles under `platform/` with a `cloud=aws` kustomize overlay. The OpenTelemetry Demo comes from its Helm chart, pinned by version, with images pinned by digest. | Team practice; REQ-022, REQ-023 | Applying manifests by hand: forbidden |
| Telemetry pipeline | An OpenTelemetry Collector exporting metrics to Managed Prometheus, and logs and traces to CloudWatch | REQ-024 | none |

## Checked or chosen in Infrastructure Design

- Whether the Terraform AWS provider covers the AgentCore Runtime, Gateway and Identity resources u1 needs. If it does not, the AWS Cloud Control provider is the fallback.
- How the agent runtime is packaged: a container image in ECR, or direct code deployment.
- The Collector distribution, and where Grafana runs.

## For Code Generation

- u1's first Python PR adds a CI job for Ruff, mypy, pytest and the coverage floor. That job lives under `.github/`, which REQ-001 and REQ-007 make a protected path. You review that PR as a guardrail change; once u2 exists, it needs your `guardrail-change` label.
