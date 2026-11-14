# Scalability and cost design: u1-walking-skeleton

Sources:
- the requirements in `construction/u1-walking-skeleton/nfr-requirements/scalability-requirements.md` (REQ-130.1, REQ-130.2, REQ-130.3, REQ-131.1);
- the burst target REQ-120.5 in `nfr-requirements/performance-requirements.md`;
- the u1 workflows in `construction/u1-walking-skeleton/functional-design/functional-spec.md`;
- the contracts in `inception/contract-design/contract-summary.md`.

Components are named by their IDs in `logical-components.md`.

## SC-1. Concurrency caps (REQ-130.3, REQ-120.5)

| Component | Cap | Why this number |
|---|---|---|
| Intake (LC2) | 10 | About 15 times the burst at the expected 200 ms per alert (arithmetic in `performance-requirements.md`) |
| Session starter (LC5) | 5 | At most one session per service (BR3.1); about 15 demo services, so 5 starts at once clears a full storm well within 120 s |
| Notifier (LC9) | 2 | One notice per alarm change; 2 covers an overlap |

These caps are reserved concurrency. Lambda lets you reserve only while at least 100 executions stay unreserved in the account. The lab account's limit is 10 in all (checked read-only on 2026-11-11), so none of the caps can be set today.

- **Before the first apply,** you ask for an increase of the account's Lambda concurrency limit to 1,000 through Service Quotas. The increase is free.
- **Until it is granted,** the Terraform sets no reserved concurrency. The account limit of 10 is then the shared cap for all three functions, and the starter's queue mapping uses a maximum concurrency of 3. That leaves room for the intake, which needs about 1 execution in the burst. The burst test is run only after the increase.

Other settings:
- **Intake retries.** The intake's asynchronous invocation config allows 2 platform retries and a maximum event age of 10 minutes. After that, an event goes to its on-failure destination, LC8, so nothing waits hours in Lambda's internal queue.
- **The burst test.** It sends 200 recorded alerts across 15 services in one minute, mixing three shapes: single-alert notifications, grouped notifications of up to 20 alerts, and a late joiner to a group already notified. It passes only with:
  - zero throttles on the intake;
  - every alert in an incident or LC8;
  - both latency targets met.

## SC-2. Data shape (LC3)

One on-demand table holds three kinds of items:

| Item | Key | Lifetime |
|---|---|---|
| Incident | the incident ID | kept; point-in-time recovery 35 days (REQ-140.3) |
| Open-incident marker | the service | while the service's incident is non-terminal |
| Inbound event | the idempotency key | 14 days, then removed by the table's time-to-live (BR2.3) |

All writes for one alert touch at most four items in one transaction:
- the incident;
- the marker;
- the inbound event;
- for a stale release, the old incident.

On-demand capacity absorbs a storm without planning. With at most 15 services, no key gets hot enough to matter.

## SC-3. Queue sizing (LC4, LC8)

| Queue | Visibility timeout | Retention | Redrive |
|---|---|---|---|
| LC4 session starts | 30 s | 1 day | after 3 receives, to LC8, which gives the 3 attempts within about 90 s that contract C4 allows |
| LC8 dead letters | n/a | 14 days (REQ-140.2) | none; replay by hand (BR6.6) |

## SC-4. Telemetry volume (REQ-130.2)

- **Metrics.** The Collector in LC18 keeps an allow-list of metric names before export: the demo's request, error and duration metrics per service, plus the resource metrics the agents will read in u5. It drops the rest. The allow-list stays under 2,000 active series at a 60-second interval, and the series count is itself a metric with an alarm at 2,000.
- **Logs.** Only demo logs at warning level and above are exported. The demo log group keeps them 3 days.
- **Traces.** Sampled at 10% at the Collector. The pipeline's own traces (LC6) are not sampled.
- **Load generator.** The demo's load generator runs at its lowest setting, which keeps volume and cost predictable.

## SC-5. Layers and tags (REQ-131.1, REQ-130.1)

- **Two layers.** Two Terraform root modules under `infra/aws`, one per layer, each with its own state. The lab layer reads what it needs from the permanent layer's outputs. The permanent layer never depends on the lab layer.
- **Tags.** Every resource carries `project`, `layer` (`permanent` or `lab`) and `teardown-policy` (`keep` or `destroy`) through the provider's default tags. These are the tags u3's teardown and the budget filter rely on.
- **Hourly cost.** Only the lab layer costs by the hour, so destroying it after each session keeps the estimate of REQ-130.1. Until u3 exists, the runbook tells you to destroy it by hand.

## SC-6. Agent cost limits

Three limits together bound model spend in u1:
- one session per incident (BR4.4);
- 3 model steps per session (BR5.3);
- the small-tier model.

At a few thousand tokens per session, even the 200-alert storm (at most 15 sessions) costs cents.
