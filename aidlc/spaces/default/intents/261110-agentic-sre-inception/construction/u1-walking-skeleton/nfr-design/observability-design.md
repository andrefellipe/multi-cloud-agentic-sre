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

The session sets `incident_id` as an attribute on its root span. Model calls and Gateway calls are child spans, so the trace for one incident shows every model and tool call (REQ-104.1).

## OD-2. Structured logs (REQ-103.2)

- **Format.** JSON, one event per line, written with the Powertools Logger.
- **Fields allowed.** Logging uses an allow-list, not a deny-list:
  - `level`, `component`, `incident_id`, `key_prefix`, `session_id`;
  - `outcome`, `reason`, `error_class`, `duration_ms`, `attempt`.
- **Fields refused.** Message bodies, labels, annotations, URLs and secrets are never fields.
- **Retention.** Pipeline log groups keep 14 days; the Gateway log group keeps 30 days (REQ-110.2); the demo log group keeps 3 days (REQ-130.2).

## OD-3. Metrics (REQ-140.4, REQ-120.6)

All pipeline metrics use one namespace, `SreLab/Skeleton`, written as embedded metrics from the logs. Dimensions are only `component` and, where listed, `reason`. The incident ID is never a dimension, which keeps the series count small.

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
| `NoticesSent`, `NoticeFailures` | count | LC9 | per notice |

Tokens and steps are recorded on the incident itself (REQ-132.1), not as metrics.

## OD-4. Alarms

| Alarm | Condition | Goes to |
|---|---|---|
| Dead letters waiting | LC8 visible messages 1 or more, over 1 minute | LC10, which runs the notifier (REQ-140.2) |
| Intake errors | `IntakeErrors` 1 or more in 5 minutes | LC10 |
| Ledger failures | `LedgerWriteFailures` 1 or more in 5 minutes | LC10 |
| Start failures | `SessionStartFailures` 1 or more in 5 minutes | LC10 |
| Slow record | `AlertToRecordSeconds` maximum above 60 in 5 minutes | LC10 |
| Slow session | `AlertToSessionSeconds` maximum above 120 in 5 minutes | LC10 |
| Too many series | Managed Prometheus active series above 2,000 | LC10 |

In Phase 1, only the dead-letter alarm produces a Slack notice, because the notifier has only that fixed template (ADR-006). The other alarms show in CloudWatch and on the dashboard. From u4 they can post too.

An alarm notifies once, when it enters the alarm state. If Slack is down at that moment, the notice is lost and not repeated (accepted for Phase 1; see `reliability-design.md` RD-1). The u1 runbook therefore includes checking the dead-letter queue after each demo run.

## OD-5. Traces (REQ-104.1)

- **Sessions (LC6).** Traced in AgentCore Observability without sampling. Each span carries `incident_id` and `session_id`. The model call span records token counts; the tool span records the tool name, the decision and its duration (contract C5's tool-call record).
- **Functions.** The Lambda functions are not traced in u1. Their logs and metrics carry the same IDs, which is enough for the skeleton demo.

## OD-6. Dashboard (REQ-024.1)

One Grafana dashboard with three rows:
1. **Demo, per service:** request rate, error rate, and 95th-percentile duration from Managed Prometheus.
2. **Pipeline:** alerts received, incidents created, dead letters, and the two latency metrics against their 60 s and 120 s lines, from CloudWatch.
3. **Cost guards:** active series, and demo log volume.

Infrastructure Design decides where Grafana runs.

## OD-7. SLIs for the skeleton

| SLI | Target | Window | Source |
|---|---|---|---|
| Alerts recorded or dead-lettered | 100% | each demo or gate run | counts of `AlertsReceived` against incidents plus `AlertsDeadLettered` |
| Alert to record | 60 s or less, every incident | each run | `AlertToRecordSeconds` |
| Alert to session | 120 s or less, every incident started on the first attempt | each run | `AlertToSessionSeconds` |
