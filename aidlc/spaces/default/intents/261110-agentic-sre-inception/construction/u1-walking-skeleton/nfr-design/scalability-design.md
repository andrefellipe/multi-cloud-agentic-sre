# Scalability and cost design: u1-walking-skeleton

Sources:
- the requirements in `construction/u1-walking-skeleton/nfr-requirements/scalability-requirements.md` (REQ-130.1, REQ-130.2, REQ-130.3, REQ-131.1);
- the burst target REQ-120.5 in `nfr-requirements/performance-requirements.md`;
- the u1 workflows in `construction/u1-walking-skeleton/functional-design/functional-spec.md`;
- the contracts in `inception/contract-design/contract-summary.md`.

Components are named by their IDs in `logical-components.md`. This version follows repository ADR-0013 (move to Azure); the SC numbering is kept.

## SC-1. Concurrency caps (REQ-130.3, REQ-120.5)

The function apps run on the Flex Consumption plan, where a cap is set per app as a maximum instance count, and per trigger as concurrency on each instance. The caps below are totals.

| Component | Cap | How it is set | Why this number |
|---|---|---|---|
| Intake consumer (LC2b) | 10 | the pipeline app: maximum instance count 1; Service Bus trigger `maxConcurrentCalls` 10 | About 15 times the burst at the expected 200 ms per alert (arithmetic in `performance-requirements.md`) |
| Intake webhook (LC2a) | 10 | the webhook app: maximum instance count 1; HTTP concurrency 10 | It only validates a token and enqueues |
| Session starter (LC5) | 5 | the pipeline app, `maxConcurrentCalls` 5 on the LC4 trigger | At most one session per service (BR3.1); about 15 demo services, so 5 starts at once clears a full storm well within 120 s |
| Recovery sweep (LC20) | 1 | the pipeline app, timer trigger, one run at a time | It must never overlap itself (BR2.5) |
| Notifier (LC9) | 2 | the notifier app: maximum instance count 1 | One notice per alert-state change; 2 covers an overlap |

Infrastructure Design confirms that Flex Consumption accepts a maximum instance count of 1 and these per-instance concurrency settings for Python; if it does not, the pipeline app moves to a plan where a single instance can be fixed.

Over-cap deliveries wait in the Service Bus queues, which are durable, so a cap delays work but loses nothing.

Other settings:
- **Redelivery.** LC1's maximum delivery count is 3, after which Service Bus moves a message to the dead-letter sub-queue (LC8). The message lock lasts 30 seconds and is renewed while a message is being worked on, so a crashed consumer's message reappears within 30 seconds, inside the 60-second target of REQ-120.1.
- **The burst test.** It sends 200 recorded alerts across 15 services in one minute, mixing three shapes: single-alert notifications, grouped notifications of up to 20 alerts, and a late joiner to a group already notified. It passes only with:
  - no delivery waiting long enough to miss REQ-120.1 or REQ-120.2;
  - every alert in an incident or LC8;
  - both latency targets met.

## SC-2. Data shape (LC3)

One serverless Cosmos DB container, partitioned by `service`, holds three kinds of items:

| Item | ID within the partition | Lifetime |
|---|---|---|
| Incident | the incident ID | kept; continuous backup 30 days (REQ-140.3) |
| Open-incident marker | a fixed ID per service | while the service's incident is non-terminal |
| Inbound event | the idempotency key | 14 days, then removed by item time-to-live (BR2.3) |

All writes for one alert touch at most four items in one transactional batch, all in the same partition:
- the incident;
- the marker;
- the inbound event;
- for a stale release, the old incident.

Serverless capacity absorbs a storm without planning. With at most 15 services, no partition gets hot enough to matter.

## SC-3. Queue sizing (LC1, LC4, LC8)

| Queue | Lock duration | Retention | Dead-lettering |
|---|---|---|---|
| LC1 alerts | 30 s, renewed while processing | 1 day | after 3 deliveries, to its dead-letter sub-queue |
| LC4 session starts | 30 s | 1 day | after 3 deliveries, to its dead-letter sub-queue, which gives the 3 attempts within about 90 s that contract C4 allows |
| LC8 dead-letter sub-queues | n/a | until handled (REQ-140.2) | none; replay by hand (BR6.6) |

## SC-4. Telemetry volume (REQ-130.2)

- **Metrics.** The Collector in LC18 keeps an allow-list of metric names before export: the demo's request, error and duration metrics per service, plus the resource metrics the agents will read in u5. It drops the rest. The allow-list stays under 2,000 active series at a 60-second interval, and the series count is itself a metric with an alert rule at 2,000.
- **Logs.** Only demo logs at warning level and above are exported to Log Analytics, with the shortest retention it offers.
- **Traces.** Sampled at 10% at the Collector. The pipeline's own traces (LC6) are not sampled.
- **Load generator.** The demo's load generator runs at its lowest setting, which keeps volume and cost predictable.

## SC-5. Layers and tags (REQ-131.1, REQ-130.1)

- **Two layers.** Two Terraform root modules under `infra/azure`, one per layer, each with its own state. The lab layer reads what it needs from the permanent layer's outputs. The permanent layer never depends on the lab layer.
- **Tags.** Every resource carries `project`, `layer` (`permanent` or `lab`) and `teardown-policy` (`keep` or `destroy`), through a shared tag map. These are the tags u3's teardown and the budget filter rely on.
- **Hourly cost.** Only the lab layer costs by the hour, so destroying it after each session keeps within REQ-130.1. Until u3 exists, the runbook tells you to destroy it by hand.

## SC-6. Agent cost limits

Four limits together bound model spend in u1:
- one session per incident (BR4.4);
- 3 model steps per session (BR5.3), with at most 2 retries of a failed model call (BR10.1);
- the small-tier model, Haiku 5.5;
- the Claude deployment's own capacity on Foundry (10,000 tokens a minute in the model test).

At a few thousand tokens per session, even the 200-alert storm (at most 15 sessions) costs cents. The deployment capacity is a throttle, not a spend cap; the spend cap is the Azure budget (REQ-130) with its alerts.
