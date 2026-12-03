# ADR-0017: The demo's telemetry keeps 30 days, not 4

- Status: Accepted
- Date: 2026-12-03
- Requirements: REQ-130

## Context

REQ-130.2 limits what the lab's telemetry costs. For the demo's logs and traces the design set a short retention, 4 days, carried over from the AWS build, where storage was billed from the first day.

On Azure the demo's Application Insights resource and the incident pipeline's (which arrives in PR 4) are both workspace-based and share the Log Analytics workspace `log-sre-lab`. They write to the same `App*` tables. Retention is set per table, so 4 days on those tables would also cut the pipeline's records, which are evidence for the evaluation. Log Analytics charges nothing extra for retention up to 31 days.

## Decision

The shared workspace keeps 30 days for every table. The demo's telemetry is not given a shorter retention.

The cost limit of REQ-130.2 is met on the ingestion side instead: 10% trace sampling, logs at warning and above only, the metric keep-list, and a daily data cap.

## Options considered

- **30 days on the shared workspace (chosen).** No extra cost at this volume, one workspace, and the pipeline's evidence is not shortened.
- **A separate workspace for the demo with 4 days.** Follows the requirement as written. It adds a workspace, more Terraform and a second place to look, and saves nothing while retention under 31 days is free.
- **4 days on the shared tables.** Rejected: it would delete the pipeline's records after 4 days.

## Consequences

- REQ-130.2's retention figure is not met as written; its purpose, bounded cost, is. The requirement's wording should be revised when the records are next updated.
- If the lab's volume grows, or the price of retention changes, a separate workspace is the way back.

## AI involvement

Claude's build agent kept 30 days and reported it as a deviation. Claude put the two options to me and recommended 30 days; I chose it and rejected the separate workspace.
