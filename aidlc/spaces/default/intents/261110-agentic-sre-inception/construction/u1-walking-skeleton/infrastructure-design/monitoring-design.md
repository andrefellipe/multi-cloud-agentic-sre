# Monitoring design: u1-walking-skeleton

This file is how the strategy in `construction/u1-walking-skeleton/nfr-design/observability-design.md` is built on AWS. It draws on:
- the components in `nfr-design/logical-components.md` and `infrastructure-specification.md`;
- the failure paths in `nfr-design/reliability-design.md`;
- the workflows in `construction/u1-walking-skeleton/functional-design/functional-spec.md`.

## Metrics and KPIs

| Metric | Source | Threshold | Why it matters |
|---|---|---|---|
| `AlertToRecordSeconds` | intake, embedded metric in `SreLab/Skeleton` | above 60 | REQ-120.1, the Phase 1 gate figure |
| `AlertToSessionSeconds` | runtime, embedded metric | above 120 | REQ-120.2 |
| `AlertsReceived`, `IncidentsCreated`, `AlertsDuplicate` | intake | none; trend only | Shows the pipeline is alive and deduplicating |
| `AlertsDeadLettered` by reason | intake | 1 or more | REQ-140.1: an alert left the normal path |
| `IntakeErrors` | intake | 1 or more | Unhandled failures |
| `LedgerWriteFailures`, `LedgerConflicts` | ledger library | failures 1 or more; conflicts trend only | REQ-140.1; conflicts show concurrent writers |
| `SessionStartFailures` | starter | 1 or more | REQ-034 at risk |
| `SessionsEnded` by reason | runtime | any reason other than `read_ok` | The skeleton read failed |
| `NoticesSent`, `NoticeFailures` | notifier | failures 1 or more | Slack path broken |
| Dead-letter queue depth and oldest age | SQS metrics for LC8 | depth 1 or more | REQ-140.2 notice |
| Lambda throttles, per function | Lambda metrics | 1 or more | REQ-120.5 and the concurrency limit (SC-1) |
| Managed Prometheus active series | the workspace's usage metric | above 2,000 | REQ-130.2 cost guard |
| Demo log ingestion | CloudWatch Logs metric for the demo log group | above 1 GB a day | REQ-130.2 cost guard |
| Demo golden signals per service: request rate, error rate, 95th-percentile duration | Managed Prometheus | none in u1; u5 adds the alert rules the agents act on | The workload the agents will investigate |

## Alerts

| Alert | Condition | Severity | Routes to |
|---|---|---|---|
| Dead letters waiting | LC8 visible messages 1 or more, 1 of 1 minute | high | LC10, then the Slack notice |
| Intake errors | `IntakeErrors` 1 or more in 5 minutes | high | LC10 (CloudWatch only in Phase 1) |
| Ledger failures | `LedgerWriteFailures` 1 or more in 5 minutes | high | LC10 (CloudWatch only) |
| Start failures | `SessionStartFailures` 1 or more in 5 minutes | medium | LC10 (CloudWatch only) |
| Slow record | `AlertToRecordSeconds` maximum above 60 in 5 minutes | medium | LC10 (CloudWatch only) |
| Slow session | `AlertToSessionSeconds` maximum above 120 in 5 minutes | medium | LC10 (CloudWatch only) |
| Throttling | Lambda throttles 1 or more on any u1 function in 5 minutes | medium | LC10 (CloudWatch only) |
| Too many series | Managed Prometheus active series above 2,000 | low | LC10 (CloudWatch only) |
| Demo alert rules | rule groups in the Prometheus workspace, written in u1 for the fault the skeleton demo injects | `critical` or `warning` label | the lab topic (LC1), which is the pipeline's own input |

"CloudWatch only" means the alarm has no action in Phase 1. It shows in CloudWatch and Grafana, but it is not connected to LC10, so the notifier never receives an alarm it has no template for (ADR-006). Only "Dead letters waiting" is connected to LC10. u4 connects the others when the notifier gains templates for them.

The count-based alarms treat missing data as not breaching, because no data means nothing happened.

## SLIs and SLOs

| SLI | SLO target | Measurement window |
|---|---|---|
| Alerts recorded or dead-lettered | 100% | each demo or gate run |
| Alert to incident record | 60 s or less for every incident with a trusted start time | each demo or gate run |
| Alert to session start | 120 s or less for every incident whose first start attempt succeeds; retried starts reported as misses | each demo or gate run |
| Skeleton read success | 100% of sessions end `read_ok` while Rancher and the read server are up | each demo or gate run |

There is no time-based availability SLO, because the lab runs only while you work (`nfr-requirements/reliability-requirements.md`).

## Logs and tracing

- **Function logs.** JSON lines to one log group per function, with the allow-listed fields of OD-2, kept 14 days.
- **Gateway call and denial log.** Kept 30 days, in the permanent layer (REQ-110.2).
- **Demo logs.** Exported by the Collector at warning level and above, kept 3 days.
- **Traces.**
  - Sessions are traced in AgentCore Observability, which writes to CloudWatch. That needs CloudWatch Transaction Search switched on once for the account; the permanent layer does it.
  - Demo traces are sampled at 10% by the Collector.
  - The Lambda functions are not traced in u1.
- **Collector.** The upstream OpenTelemetry Collector contrib distribution, from its Helm chart pinned by version and image digest, deployed by Fleet. It uses EKS Pod Identity for writing to Managed Prometheus and CloudWatch, with SigV4. It labels everything with `cluster` and `cloud=aws` (REQ-024), and its metric allow-list keeps the series count under 2,000 (SC-4).

## Dashboard

One Managed Grafana dashboard, kept as JSON in Git under `platform/dashboards/`. It is applied to the workspace from its own Terraform root, `infra/aws/dashboards`, with the Grafana provider. That provider uses a short-lived service-account token you supply at apply time, which is never stored. CI only formats and validates that root, because it has no token to plan with. Its rows:

| Row | Panels | Data source |
|---|---|---|
| Demo | request rate, error rate and 95th-percentile duration per service | Managed Prometheus |
| Pipeline | alerts received, incidents created, dead letters, and the two latency metrics drawn against their 60 s and 120 s lines | CloudWatch |
| Cost guards | active series, demo log volume, Lambda throttles | Managed Prometheus, CloudWatch |
