# ADR-0024: Each process sends the pipeline's logs and metrics to Application Insights through OpenTelemetry

- Status: Accepted
- Date: 2026-12-09
- Requirements: REQ-103.2, REQ-140.4, REQ-120.6

## Context

The u1 design sends the pipeline's structured logs (OD-2) and its metrics (OD-3, namespace `SreLab/Skeleton`, dimensions `component` and `reason`) to Application Insights `appi-sre-lab` through the Azure Monitor OpenTelemetry distro. `agents/telemetry.py` was never ported from the AWS build. It still writes AWS Lambda Powertools log lines and CloudWatch embedded-metric lines to standard output. On Azure those lines are not metrics, so `AppMetrics` has no `AlertToRecordSeconds` for the dashboard's latency panel, and no alert can be built on the pipeline's counts.

Three kinds of process write telemetry:

- **The four function apps** (Flex Consumption). The Functions host runs in its default telemetry mode. It sends its own request records through `APPLICATIONINSIGHTS_CONNECTION_STRING` and `APPLICATIONINSIGHTS_AUTHENTICATION_STRING`, signed in as the app's user-assigned identity, which holds Monitoring Metrics Publisher on `appi-sre-lab`. The build leaves `azure-monitor-opentelemetry` out of their packages.
- **The hosted agent's session.** Its host, `azure-ai-agentserver-core`, already sets up the Microsoft OpenTelemetry distro (ADR-0023). That distro installs the process's global tracer, meter and logger providers and puts its log handler on the root logger.
- **The read server** on Container Apps. It has no Application Insights setting and no role there. Its standard output reaches `log-sre-lab` as console logs.

`appi-sre-lab` accepts Entra sign-ins only.

Microsoft's page "Use OpenTelemetry with Azure Functions" (updated 2026-12-09) gives two ways for a Python app:
- The host's OpenTelemetry mode (`"telemetryMode": "OpenTelemetry"` in host.json), which the host.json reference calls preview. In it the worker sets itself up when `PYTHON_APPLICATIONINSIGHTS_ENABLE_TELEMETRY` is `true`.
- The app calling `configure_azure_monitor()` itself.

The same page says that with Entra "you must configure authentication separately for both the host process and the worker process". It does not say whether `APPLICATIONINSIGHTS_AUTHENTICATION_STRING` still applies to the host in that mode.

Three more facts about the export:
- The exporter in the lock (`azure-monitor-opentelemetry-exporter` 1.0.0b59) writes a metric's namespace only when `APPLICATIONINSIGHTS_METRIC_NAMESPACE_OPT_IN` is `true`, and takes the namespace from the meter's name.
- The OpenTelemetry SDK in the lock (`opentelemetry-sdk` 1.45.1) lowercases an instrument's name. `AlertToRecordSeconds` is exported as `alerttorecordseconds`, so the dashboard's `Name == "AlertToRecordSeconds"` would find nothing. A view that names one instrument exports it under the view's name, as written. Views are set where the meter provider is built, and the session's host builds its provider with none.
- OpenTelemetry keeps metrics in memory and exports them every 60 seconds by default. An embedded-metric line, by contrast, was written the moment it was counted. A Flex Consumption instance can be removed once it is idle.

## Decision

1. **The interface stays.** `agents/telemetry.py` keeps `Telemetry.log`, `count` and `seconds` and the `MetricSink` protocol, and writes through the OpenTelemetry API.
   - **Metrics.** Counts are counters and seconds are histograms, from a meter named `SreLab/Skeleton`. Their attributes are `component` and, where given, `reason`. Application Insights keeps a histogram's sum, count, minimum and maximum, so the dashboard's maximum of `AlertToRecordSeconds` works as written.
   - **Names.** Every metric name is listed once, in `METRIC_NAMES`, and every meter provider that exports them has one view per name, so they keep OD-3's names. A test fails when the code records a name the list leaves out, or the list keeps one the code no longer records.
   - **Logs.** Each component logs to `sre.<component>`, with only OD-2's allow-listed fields as attributes. The `sre` logger does not pass its records to the root logger. A record is therefore exported once, and other libraries' log lines keep the path they have today.
   - **Namespace.** Each process sets `APPLICATIONINSIGHTS_METRIC_NAMESPACE_OPT_IN=true` for itself before its first export, so the metrics carry `SreLab/Skeleton`.
2. **The function apps and the read server set up their own export** at start, with the Azure Monitor distro's `configure_azure_monitor`:
   - the connection string comes from `APPLICATIONINSIGHTS_CONNECTION_STRING`;
   - it signs in as the app's user-assigned identity (`ManagedIdentityCredential` with `AZURE_CLIENT_ID`);
   - it collects logs from the `sre` logger only;
   - it exports metrics and logs only. Tracing, library instrumentation, performance counters and live metrics are off;
   - it is given the metric views;
   - it names its role (`service.name`): the read server `read-server`, and each function app its site name (`WEBSITE_SITE_NAME`), the name the host reports its own requests under. On Functions, the distro's resource detectors name no role: its App Service detector leaves Functions to a Functions detector that is not among its defaults. The four apps would otherwise all report as `unknown_service:python`, as they did at the first deployment.

   The Functions host stays in its default mode, and `PYTHON_APPLICATIONINSIGHTS_ENABLE_TELEMETRY` stays unset. Without a connection string, nothing is exported and the component still runs.
3. **The session adds to its host's setup.**
   - **Logs.** It puts a log handler on `sre` that uses the logger provider its host installed, so its records leave through the host's export.
   - **Metrics.** The host's meter provider has no views, so the session builds a metrics-only provider of its own, with the views. It exports to the same connection string, signed in as the agent's identity, as the host does (ADR-0023). It holds only the session's own instruments, so nothing is exported twice. It takes the resource of the host's logger provider, so the session's metrics and logs share the agent's role.
4. **Flushing.**
   - Each function invocation ends by flushing metrics and logs. The flush is bounded at 2 seconds and never fails the invocation.
   - The session flushes when a session ends.
   - The read server keeps one replica (ADR-0022), so it relies on the periodic export and the flush at shutdown.
5. **Terraform.**
   - The permanent layer gives the read server's identity Monitoring Metrics Publisher on `appi-sre-lab`. It adds the connection string and that identity's client ID to `read_server_configuration`.
   - The lab layer passes both to the read server as `APPLICATIONINSIGHTS_CONNECTION_STRING` and `AZURE_CLIENT_ID`, in a pull request of its own: CI plans the lab against the applied permanent layer, which has these outputs only once this one is applied (as with PR 5).
   - The function apps need no Terraform change.
6. **Dependencies.** `aws-lambda-powertools` leaves `pyproject.toml` and `uv.lock`. The function app packages carry `azure-monitor-opentelemetry` again.

## Options considered

- **The host's OpenTelemetry mode with the worker setting itself up.** This is the documented path, and it would tie the worker's records to the host's by operation ID. Rejected for u1, for three reasons:
  - the mode is in preview;
  - the page does not say how the host signs in with Entra in that mode, so the host's request records, the evidence for failed alert deliveries, could stop without an error;
  - the worker's own setup collects the root logger, which would export every library's log lines past OD-2's allow-list.
- **Keeping the embedded-metric lines and reading them with log queries.** It needs no new dependency. But the counts would stay log rows parsed by every query, and never become custom metrics; Powertools would stay; and the read server's lines sit in another table. Rejected.
- **Collecting the root logger with a filter that drops other attributes,** as `monitoring-design.md` describes. A filter controls the fields, not the message text other libraries write, which OD-2 cannot vouch for. Rejected in favour of the `sre` logger.
- **Accepting the SDK's lowercase names.** It needs no views and no meter provider in the session. But the names would differ from OD-3 and from Azure's own metric names, and the dashboard's queries and every later query would have to use them. Rejected by the person on 2026-12-09.
- **A short export interval instead of a flush per invocation.** It adds no time to an invocation. But an instance removed between two exports still loses its last counts. Rejected.

## Consequences

- **Every runtime changes, in two steps.**
  - After this pull request: the permanent layer is applied, for the role and the outputs; the function apps are redeployed; the session image is rebuilt and the hosted agent deployed from it.
  - After the lab's pull request: the read server image is rebuilt and the lab applied with its digest and settings. Until then the read server runs, and logs that it exports nothing.
- **An invocation takes up to 2 seconds longer** at worst, for the flush. The intake's limit is 10 seconds.
- **A new metric needs its name in `METRIC_NAMES`.** Otherwise it is exported in lower case; the test of the list fails first.
- **A count can still be lost.** A process that crashes between a count and its flush loses that count; an embedded-metric line would not have been lost.
- **The function apps' records are not tied to the host's request records** by operation ID. The incident ID on each log line is the link.
- **Volume stays small.** The metrics are a few series, aggregated each minute, and the logs are the lines written today. The demo-log-volume panel shows any change against REQ-130.2's 0.2 GB a day.
- **The session's log lines carry more than OD-2's fields.** The host's logger provider adds its own attributes to every record it exports, the session's included: the agent server's request, response and session IDs, the agent's name and version, and the Foundry project, tenant and user IDs. They stay in `appi-sre-lab`, as the host's own records do. The function apps' and the read server's lines carry OD-2's fields alone.
- **The exporter reports its own deliveries.** The Azure Monitor exporter sends counts of the items it delivered, dropped and retried to `appi-sre-lab`, and with the namespace opt-in they appear under a namespace named after its module. They are a few series a process, and show whether telemetry is being lost.
- **Alerts on these metrics are not built yet.** Only the dead-letter alert of OD-4 is built in u1. A metric alert can split by a custom metric's dimensions only when `appi-sre-lab` has alerting on custom metric dimensions turned on, a choice left for when those alerts are built.
- **Watch at the check after deployment:**
  - `AppMetrics` rows for `AlertsReceived` and `AlertToRecordSeconds`, under these names, with `component` set, and under the role of the process that recorded them;
  - `SreLab/Skeleton` among the metric namespaces of `appi-sre-lab`, which Metrics Explorer's namespace picker shows. `AppMetrics` has no namespace column, so the namespace cannot be seen in Log Analytics;
  - `AppTraces` rows from the intake with `component` and `incident_id` in their properties;
  - the read server's lines in `AppTraces` instead of its console logs.

## AI involvement

Claude read the code, the u1 monitoring design, Microsoft's Functions OpenTelemetry page and the source of the locked host, distro and exporter packages. It proposed this decision and the options it rejects. The person chose to port the telemetry in its own pull request after the AWS removal, and approved the first draft. While building it, Claude found that the SDK lowercases metric names and offered two ways out. The person chose to keep OD-3's names, which changed point 3: the session builds its own meter provider. The first deployment, checked on 2026-12-09, showed the names, values, components and incident IDs as intended, and two things this record had missed, which Claude then fixed and wrote into points 2 and 3: the function apps reported under no role of their own, and the session's metrics under a role other than its logs'. The same check found that `AppMetrics` keeps no namespace, which corrected the list of what to watch. Whether this record is accepted is the person's call at review.
