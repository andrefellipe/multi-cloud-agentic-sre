# Observability requirements: u1-walking-skeleton

Sources:
- the requirements in `inception/requirements-analysis/requirements.md` (REQ-024, REQ-104, REQ-120, REQ-121, REQ-132, REQ-140);
- the contracts in `inception/contract-design/contract-summary.md` (C5 tool-call records, C9 denial logging);
- the u1 design in `construction/u1-walking-skeleton/functional-design/functional-spec.md` and `rules.md` (BR5.10, BR6.2, BR6.3).

Two kinds of telemetry meet in u1:
- the demo app's telemetry, which is the workload the agents will investigate (REQ-024);
- the skeleton pipeline's own telemetry, which shows whether the intake, the ledger and the session work.

This file covers the pipeline's telemetry, plus the shared dashboard.

## Requirements

| ID | Requirement (EARS) | Target | Verified by |
|---|---|---|---|
| REQ-120.6 | WHEN an incident reaches `record_created` and `session_started`, THE SYSTEM SHALL emit `AlertToRecordSeconds` and `AlertToSessionSeconds` as metrics, and SHALL raise an alarm when either is above its target (60 s, 120 s). | One data point per incident, suspect times excluded | Metric query after the skeleton demo |
| REQ-104.1 | THE SYSTEM SHALL trace every model call and tool call of a session in Application Insights, through OpenTelemetry, tagged with the incident ID (BR5.10). | The skeleton demo's trace shows one `k8s_read` span under the incident ID | Trace query by incident ID |
| REQ-132.1 | THE SYSTEM SHALL record tokens used and steps used on each incident. The cost estimate arrives in u5. | Both fields set on every incident with a session | Schema check; skeleton demo record |
| REQ-140.4 | THE SYSTEM SHALL give each u1 component at least one health metric and one error metric, and an alarm on its errors. | See the metric table below | Metric and alarm list in the Terraform plan |
| REQ-103.2 | THE SYSTEM SHALL write structured logs that carry the incident ID, the key's outcome and the error class. Logs SHALL never carry message bodies, labels other than the five kept ones, secrets or tokens (BR6.2, BR6.4). | No log line with a secret or a message body | Log review in the burst and fault tests |
| REQ-024.1 | THE SYSTEM SHALL show the demo's telemetry and the pipeline's metrics in one Grafana dashboard: the demo's golden signals per service, plus a row for alerts, incidents, dead letters and the two latency metrics. | One dashboard, both views | Screenshot in the skeleton evidence |

## Pipeline metrics (REQ-140.4)

| Component | Health metric | Error metric | Alarm |
|---|---|---|---|
| Intake | `AlertsReceived`, `IncidentsCreated` | `AlertsDeadLettered` by reason, `IntakeErrors` | any `IntakeErrors` in 5 minutes |
| Ledger | `LedgerWrites` | `LedgerConflicts`, `LedgerWriteFailures` | any `LedgerWriteFailures` in 5 minutes |
| Session | `SessionsStarted`, `SessionsEnded` by reason | `SessionStartFailures`, sessions ended other than `read_ok` | any `SessionStartFailures` in 5 minutes |
| Notifier | `NoticesSent` | `NoticeFailures` | any `NoticeFailures` in 5 minutes |
| Dead-letter queue | queue depth | oldest item age | depth at 1 or more starts the notice (REQ-140.2) |

All pipeline metrics share one namespace and carry no incident text as dimensions. The incident ID goes in logs and traces, not in metric dimensions, to keep the series count low (REQ-130.2).

## Retention

- Pipeline logs: 14 days. They are small, and they cover the time between gate runs.
- Demo logs: 3 days, warning level and above (REQ-130.2).
- Traces: Application Insights, with the demo sampled (REQ-130.2).
- Gate evidence lives in the incident table, which is kept (REQ-140.3), not in logs.

## Left to Infrastructure Design

- Alarms are Azure Monitor alert rules: metric alerts on the Functions, Service Bus and Cosmos DB metrics, and log search alerts on Application Insights for the latency metrics (REQ-120.6, REQ-140.4), all sent to an action group that emails you. Grafana is Azure Managed Grafana (requirements Q17).
- Which Collector distribution exports to Azure Monitor managed Prometheus and Log Analytics.
