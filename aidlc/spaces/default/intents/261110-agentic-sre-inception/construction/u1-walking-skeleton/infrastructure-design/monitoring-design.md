# Monitoring design: u1-walking-skeleton

This file describes how the strategy in `construction/u1-walking-skeleton/nfr-design/observability-design.md` (OD-1 to OD-7) is built on Azure. It draws on:
- the components in `nfr-design/logical-components.md` (LC1 to LC21) and in `infrastructure-specification.md`;
- the failure paths in `nfr-design/reliability-design.md`;
- the caps in `nfr-design/scalability-design.md`;
- the workflows in `construction/u1-walking-skeleton/functional-design/functional-spec.md`.

Everything here lives in the permanent layer, so alerts and history survive a teardown. The one exception is the Grafana workspace, which bills by the hour and so sits in the lab layer (`infrastructure-specification.md`). Its dashboard is reloaded from Git after each rebuild. While the lab is down, the same metrics and alerts stay visible in Azure Monitor.

## Where telemetry goes

| Signal | Producer | Store | Retention |
|---|---|---|---|
| Pipeline logs, metrics and traces | the three function apps (LC2a, LC2b, LC9) and the hosted agent (LC6), through the Azure Monitor OpenTelemetry distro | Application Insights `appi-sre-lab`, workspace-based, on the Log Analytics workspace `log-sre-lab` | 30 days (the workspace default) |
| Tool gateway call and denial log | LC7 diagnostic settings | `log-sre-lab`, its own table | 30 days, set on that table (REQ-110.2) |
| Demo metrics | the Collector in LC18, scraped by the AKS managed Prometheus add-on | Azure Monitor workspace `amw-sre-lab` | 18 months (the workspace's fixed retention; ingestion is what costs) |
| Demo logs, warning and above | the Collector in LC18 | `log-sre-lab`, through a demo Application Insights resource `appi-sre-demo` | the shortest table retention the provider accepts; Code Generation checks the current minimum |
| Demo traces, sampled at 10% | the Collector in LC18 | `appi-sre-demo` | 30 days |
| Platform metrics | Service Bus, Cosmos DB, Functions, Key Vault, AKS, the Rancher VM | Azure Monitor platform metrics | 93 days, free |

Two Application Insights resources keep the pipeline's evidence apart from the demo's noise. `appi-sre-lab` has local authentication off, so only Entra identities can write to it. `appi-sre-demo` may need local authentication on for the Collector (see "Collector" below).

## Metrics and KPIs

All pipeline metrics use the namespace `SreLab/Skeleton`, with the dimensions `component` and, where listed, `reason` (OD-3).

| Metric | Source | Threshold | Why it matters |
|---|---|---|---|
| `AlertToRecordSeconds` | LC2b, custom metric in `appi-sre-lab` | above 60 | REQ-120.1, the Phase 1 gate figure |
| `AlertToSessionSeconds` | LC6, custom metric | above 120 | REQ-120.2 |
| `AlertsReceived`, `IncidentsCreated`, `AlertsDuplicate` | LC2b | none; trend only | Shows the pipeline is alive and removing duplicates |
| `AlertsDeadLettered` by `reason` | LC2b | 1 or more | REQ-140.1: an alert left the normal path |
| `IntakeErrors` | LC2a, LC2b | 1 or more | Unhandled failures |
| `LedgerWriteFailures`, `LedgerConflicts` | the ledger library in LC2b, LC20 and LC6 | failures 1 or more; conflicts trend only | REQ-140.1; conflicts show concurrent writers |
| `SessionStartFailures` | LC5 | 1 or more | A session could not start |
| `SessionsStarted`, `SessionsEnded` by `reason` | LC6 | any end reason other than `read_ok` | The skeleton read failed |
| `ModelCallFailures` | LC6 | 1 or more | BR10.1: Foundry refused, throttled or was unreachable |
| `NoticesSent`, `NoticeFailures` | LC9 | failures 1 or more | Slack path broken |
| Dead-lettered messages on `alerts` and `session-starts` | Service Bus platform metric `DeadletteredMessages`, split by entity | 1 or more | REQ-140.2 notice |
| Webhook responses 401 and 5xx | `requests` in `appi-sre-lab` for LC2a | 1 or more | The action group may have given up on an alert (RD-1) |
| Cosmos DB throttled requests | Cosmos DB platform metric `TotalRequests` with status 429 | trend only | Serverless capacity; none expected at lab load |
| Active Prometheus series | Azure Monitor workspace metric `ActiveTimeSeries` | above 2,000 | REQ-130.2 cost guard |
| Demo log volume | `Usage` table in `log-sre-lab`, for the demo tables | above 0.2 GB a day | REQ-130.2 cost guard: keeps telemetry inside the free 5 GB a month |
| Claude tokens | Foundry deployment metrics for `claude-haiku-5-5` | trend only | Spend; the per-incident figures are on the incident (REQ-132.1) |
| Demo golden signals per service: request rate, error rate, 95th-percentile duration | `amw-sre-lab` | none in u1; u5 adds the alert rules the agents act on | The workload the agents will investigate |

## Action groups

| Action group | Members | Called by | Notes |
|---|---|---|---|
| `ag-lab-alerts` (LC13) | one secure webhook to LC2a, using the intake's Entra app registration, common alert schema on | the demo's Prometheus rule groups only | The pipeline's own input (contract C1). It carries no email, so a demo alert never pages you. |
| `ag-ops` (LC10) | one secure webhook to LC9, using the notifier's Entra app registration, common alert schema on; one email action to your address | the operations alert rules below | Your email address is a sensitive Terraform variable, passed in from the App Configuration store when you plan. It is never written in Git, and CI plans with a placeholder |

Secure webhooks are the only webhook type used. The Azure Monitor service principal holds the app role of each registration, and nothing else does (SD-2).

## Alerts

| Alert | Rule type and condition | Severity | Routes to |
|---|---|---|---|
| Dead letters waiting | metric alert on the Service Bus namespace: `DeadletteredMessages` maximum 1 or more over 1 minute, split by entity | Sev 1 | `ag-ops`: the notifier posts the Slack notice; you get an email |
| Failed alert deliveries | metric alert on `appi-sre-lab`: failed requests (`requests/failed`) for the role `func-sre-intake` 1 or more in 5 minutes | Sev 1 | `ag-ops` |
| Intake errors | metric alert on `appi-sre-lab` custom metric `IntakeErrors` total 1 or more in 5 minutes | Sev 1 | `ag-ops` |
| Ledger failures | custom metric `LedgerWriteFailures` total 1 or more in 5 minutes | Sev 1 | `ag-ops` |
| Model call failures | custom metric `ModelCallFailures` total 1 or more in 5 minutes | Sev 2 | `ag-ops` |
| Start failures | custom metric `SessionStartFailures` total 1 or more in 5 minutes | Sev 2 | `ag-ops` |
| Slow record | custom metric `AlertToRecordSeconds` maximum above 60 in 5 minutes | Sev 2 | `ag-ops` |
| Slow session | custom metric `AlertToSessionSeconds` maximum above 120 in 5 minutes | Sev 2 | `ag-ops` |
| Too many series | metric alert on `amw-sre-lab`: `ActiveTimeSeries` above 2,000 | Sev 3 | `ag-ops` |
| Demo log volume | log search alert on `log-sre-lab`, every 6 hours: demo tables above 0.2 GB in the last day | Sev 3 | `ag-ops` |
| Demo alert rules | Prometheus rule groups on `amw-sre-lab`, evaluated every minute, written in u1 for the fault the skeleton demo injects; each rule sets `alertname`, `severity`, `service`, `cluster` and `cloud` (BR8.7) | the rule's `severity` label | `ag-lab-alerts`, which is the pipeline's input |

Rules about the rules:
- **Missing data does not fire.** The count-based rules treat no data as healthy, because no data means nothing happened.
- **Alerting on custom metrics.** The custom-metric rows use metric alerts on `appi-sre-lab`, which bill per monitored time series. They need the custom metrics to be pre-aggregated with their `component` and `reason` dimensions. Code Generation confirms this works with the OpenTelemetry distro's custom metrics. If it does not, those six rows become one log search alert every 5 minutes, which queries `customMetrics` and reports which metric fired.
- **Slack in Phase 1.** Every row reaches `ag-ops`, so you get an email for each. Only "Dead letters waiting" produces a Slack notice. The notifier has only that fixed template (ADR-006) and drops any other alert rule with a log line. u4 adds the other templates.
- **One notice per firing.** Azure Monitor notifies once when a rule fires and once when it resolves. If Slack is down at that moment, the notice is lost (accepted for Phase 1, RD-1). The email still arrives, and the u1 runbook checks the dead-letter sub-queues after each demo run.

## SLIs and SLOs

| SLI | SLO target | Measurement window |
|---|---|---|
| Alerts recorded or dead-lettered | 100% | each demo or gate run |
| Alert to incident record | 60 s or less, for every incident with a trusted start time | each demo or gate run |
| Alert to session start | 120 s or less, for every incident whose first start attempt succeeds; retried starts are reported as misses | each demo or gate run |
| Skeleton read success | 100% of sessions end `read_ok` while Rancher, the gateway and the read server are up | each demo or gate run |

There is no time-based availability SLO, because the lab runs only while you work. The alert thresholds above sit at the SLO line, not below it. In a lab with no on-call there is nothing to remediate before a breach. The alert is the evidence that a gate run missed, and the incident record shows by how much.

PD-4 asks for the action-group delivery time to be measured. The first demo run in u1's second PR records it: Prometheus `ALERTS` time, then the webhook's request time in `appi-sre-lab`. The result goes into the evidence. If it is above 25 seconds, the gap is raised with you before the gate.

## Logs and tracing

- **Function logs.** The OpenTelemetry distro sends structured records to `appi-sre-lab` with only the allow-listed fields of OD-2. The Python logger is configured with a filter that drops any other attribute, so a body, label or secret cannot reach a record. Sampling is 100% in u1, because the volume is tiny.
- **Hosted agent.** Foundry injects the Application Insights connection string for the project's linked resource into the container. The project's Application Insights connection points at `appi-sre-lab`. Session spans carry `incident_id` and `session_id`. The model call span records token counts. The `k8s_read` span records the tool name, the decision and the duration (contract C5). Not sampled.
- **Tool gateway.** API Management diagnostic logs go to `log-sre-lab`, with request and response bodies off. A policy writes one trace record per call with `incident_id` (from a request header the agent sets), the tool name, and the decision (`allowed` or the deny reason). That record is the denial evidence for BR9.3 and REQ-110.1.
- **Collector.** The upstream OpenTelemetry Collector contrib distribution, from its Helm chart, pinned by version and image digest, and deployed by Fleet. It labels everything with `cluster` and `cloud=azure` (BR8.6). It handles each signal like this:
  - **Metrics.** The Collector exposes the demo's metrics on a Prometheus endpoint. The AKS managed Prometheus add-on scrapes it, with a `metric_relabel_configs` keep-list that holds the series under 2,000 (SC-4). This path is keyless: the add-on writes to `amw-sre-lab` with the cluster's own identity.
  - **Logs and traces.** These go to `appi-sre-demo` through the `azuremonitor` exporter. Code Generation checks whether that exporter can authenticate with the cluster's workload identity. If it cannot, `appi-sre-demo` keeps local authentication on, and its connection string reaches the Collector from Key Vault through the AKS Key Vault secrets add-on. That resource holds only demo telemetry, so a leaked connection string could only add noise there.
  - **Volume.** Traces are sampled at 10%, and only logs at warning level and above are exported.
- **Platform logs.** Diagnostic settings send the Service Bus operational logs and the Key Vault audit log to `log-sre-lab`. The Key Vault audit log shows every read of the two secrets, and it is how REQ-013.1's denial is evidenced.

## Dashboard

One Azure Managed Grafana dashboard (Standard X1, lab layer), kept as JSON in Git under `platform/dashboards/`. The Grafana workspace's managed identity holds Monitoring Reader on `amw-sre-lab`, `appi-sre-lab` and the Service Bus namespace, so the data sources need no keys. You sign in with Entra ID (Q6).

| Row | Panels | Data source |
|---|---|---|
| Demo, per service | request rate, error rate, 95th-percentile duration | `amw-sre-lab` (Prometheus) |
| Pipeline | alerts received, incidents created, dead-lettered messages, and the two latency metrics drawn against their 60 s and 120 s lines | `appi-sre-lab` (Azure Monitor), Service Bus metrics |
| Cost guards | active series, demo log volume, Claude tokens | `amw-sre-lab`, `log-sre-lab`, Foundry metrics |

The dashboard is not a Terraform resource. Terraform would need a Grafana token in its state or at apply time. Instead, you load it from your own terminal with the Azure CLI's Grafana extension, signed in as yourself. The command is in `cicd-pipeline.md`.
