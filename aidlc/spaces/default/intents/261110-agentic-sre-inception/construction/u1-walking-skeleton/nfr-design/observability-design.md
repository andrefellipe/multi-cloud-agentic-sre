# Observability design: u1-walking-skeleton

Sources:
- the requirements in `construction/u1-walking-skeleton/nfr-requirements/observability-requirements.md` (REQ-120.6, REQ-104.1, REQ-132.1, REQ-140.4, REQ-103.2, REQ-024.1);
- the timestamps in `nfr-requirements/performance-requirements.md` (REQ-121.1);
- the stack in `nfr-requirements/tech-stack-decisions.md`;
- the u1 workflows in `construction/u1-walking-skeleton/functional-design/functional-spec.md`;
- the tool-call records of contract C5 in `inception/contract-design/contract-summary.md`.

Components are named by their IDs in `logical-components.md`.

## OD-1. Correlation

Every piece of the pipeline carries the same identifiers:

| ID | Born in | Carried by |
|---|---|---|
| `incident_id` | the ledger, at creation | the SessionStartRequest, the session, every log line after creation, and every trace span |
| `key_prefix`, the first 12 characters of the idempotency key | the intake | intake logs, so one alert can be followed across retries without logging its labels |
| `session_id` | the runtime | session logs and spans, and the incident's session summary |

The session sets `incident_id` as an attribute on its root span. Model calls and tool gateway calls are child spans, so the trace for one incident shows every model and tool call (REQ-104.1).

## OD-2. Structured logs (REQ-103.2)

- **Format.** Structured log records through the Azure Monitor OpenTelemetry distro, to Application Insights.
- **Fields allowed.** Logging uses an allow-list, not a deny-list:
  - `level`, `component`, `incident_id`, `key_prefix`, `session_id`;
  - `outcome`, `reason`, `error_class`, `duration_ms`, `attempt`.
- **Fields refused.** Message bodies, labels, annotations, URLs and secrets are never fields.
- **Retention.** Pipeline logs keep 30 days, the Log Analytics default; the tool gateway's log keeps 30 days in the permanent workspace (REQ-110.2); demo logs keep the shortest retention Log Analytics offers (REQ-130.2).

## OD-3. Metrics (REQ-140.4, REQ-120.6)

All pipeline metrics use one namespace, `SreLab/Skeleton`, written as OpenTelemetry custom metrics to Application Insights. Dimensions are only `component` and, where listed, `reason`. The incident ID is never a dimension, which keeps the series count small.

| Metric | Unit | Emitted by | When |
|---|---|---|---|
| `AlertsReceived`, `AlertsDuplicate` | count | LC2 | per alert |
| `AlertsDeadLettered` by `reason` | count | LC2 | per dead-lettered alert |
| `IncidentsCreated` | count | LC2 | per created incident |
| `IntakeErrors` | count | LC2 | per unhandled error |
| `LedgerWrites`, `LedgerConflicts`, `LedgerWriteFailures` | count | the ledger library in LC2 and LC6 | per write |
| `AlertToRecordSeconds` | seconds | LC2 | when `record_created` is set; skipped for suspect times |
| `SessionStartFailures` | count | LC5 | per refused attempt |
| `SessionsStarted`, `SessionsEnded` by `reason` | count | LC6 | per session |
| `AlertToSessionSeconds` | seconds | LC6 | when `session_started` is set; skipped for suspect times |
| `ModelCallFailures` | count | LC6 | per failed model call (BR10.1) |
| `NoticesSent`, `NoticeFailures` | count | LC9 | per notice |

Tokens and steps are recorded on the incident itself (REQ-132.1), not as metrics.

## OD-4. Alert rules

Each is an Azure Monitor alert rule: a metric alert on the Service Bus dead-letter count, and log search alerts on the Application Insights custom metrics.

| Alert rule | Condition | Goes to |
|---|---|---|
| Dead letters waiting | dead-lettered message count on LC1 or LC4 1 or more, over 1 minute | LC10, which runs the notifier and emails you (REQ-140.2) |
| Model call failures | `ModelCallFailures` 1 or more in 5 minutes | LC10 |
| Failed alert deliveries | the webhook app (LC2a) returns any 401 or 5xx, in 5 minutes | LC10 (email); a 5xx means the action group may have given up on an alert (RD-1) |
| Intake errors | `IntakeErrors` 1 or more in 5 minutes | LC10 |
| Ledger failures | `LedgerWriteFailures` 1 or more in 5 minutes | LC10 |
| Start failures | `SessionStartFailures` 1 or more in 5 minutes | LC10 |
| Slow record | `AlertToRecordSeconds` maximum above 60 in 5 minutes | LC10 |
| Slow session | `AlertToSessionSeconds` maximum above 120 in 5 minutes | LC10 |
| Too many series | managed Prometheus active series above 2,000 | LC10 |

In Phase 1, only the dead-letter rule produces a Slack notice, because the notifier has only that fixed template (ADR-006). Every rule also emails you through LC10, and shows in Azure Monitor and on the dashboard. From u4 they can post too.

A rule notifies once, when it fires. If Slack is down at that moment, the Slack notice is lost and not repeated, though the email still arrives (accepted for Phase 1; see `reliability-design.md` RD-1). The u1 runbook therefore includes checking the dead-letter sub-queues after each demo run.

## OD-5. Traces (REQ-104.1)

- **Sessions (LC6).** Traced in Application Insights through OpenTelemetry, without sampling. Each span carries `incident_id` and `session_id`. The model call span records token counts; the tool span records the tool name, the decision and its duration (contract C5's tool-call record).
- **Functions.** The functions are traced in Application Insights by the same distro, sampled at 100% in u1 because volume is tiny; their spans carry the same IDs.

## OD-6. Dashboard (REQ-024.1)

One Azure Managed Grafana dashboard with three rows:
1. **Demo, per service:** request rate, error rate, and 95th-percentile duration from Azure Monitor managed Prometheus.
2. **Pipeline:** alerts received, incidents created, dead letters, and the two latency metrics against their 60 s and 120 s lines, from Application Insights.
3. **Cost guards:** active series, and demo log volume.

## OD-7. SLIs for the skeleton

| SLI | Target | Window | Source |
|---|---|---|---|
| Alerts recorded or dead-lettered | 100% | each demo or gate run | counts of `AlertsReceived` against incidents plus `AlertsDeadLettered` |
| Alert to record | 60 s or less, every incident | each run | `AlertToRecordSeconds` |
| Alert to session | 120 s or less, every incident started on the first attempt | each run | `AlertToSessionSeconds` |
