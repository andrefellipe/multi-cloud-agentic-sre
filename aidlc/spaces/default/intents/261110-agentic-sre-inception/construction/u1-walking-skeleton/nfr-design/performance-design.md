# Performance design: u1-walking-skeleton

Sources:
- the targets in `construction/u1-walking-skeleton/nfr-requirements/performance-requirements.md` (REQ-120.1 to REQ-120.5, REQ-121.1);
- the stack in `nfr-requirements/tech-stack-decisions.md`;
- the workflows W1 to W3 in `construction/u1-walking-skeleton/functional-design/functional-spec.md`;
- the timeouts and retries of contracts C1, C3, C4 and C9 in `inception/contract-design/contract-summary.md`.

The logical components named here (LC1 to LC21) are listed in `logical-components.md`.

## Decisions

### PD-1. The intake writes once and hands the session start to a queue

- **Decision.** The intake consumer (LC2b) applies each alert with one all-or-nothing ledger write, a Cosmos DB transactional batch (BR2.2). When the result says a session is needed, the same write records `session_requested` and the consumer puts a SessionStartRequest, carrying the incident ID and its `service` partition key, on the session-start queue (LC4). A separate session starter (LC5) takes it from there. The intake never calls the hosted agent and never waits for a session (REQ-120.3).
- **Why.** Starting a session can include a hosted-agent cold start of tens of seconds. Holding an intake execution for that would eat the concurrency cap during a burst (REQ-120.5). The queue also gives the three start attempts of contract C4 through its maximum delivery count, and replays a dead-lettered start (BR6.6).
- **Alternatives rejected.**
  - The intake starts the session itself: simplest, but it waits on the cold start.
  - The Cosmos DB change feed starts sessions: no extra message, but a failing start holds up the other changes behind it in its partition range.

### PD-2. The hosted agent accepts a start and works in the background

The session entry point checks the incident (W3 step 1), records `session_started` (W3 step 2), starts the read as a background task, and returns at once. The starter's call therefore takes seconds, not the length of the session. The hosted agent keeps the session alive while the task runs (REQ-120.4 bounds it to 3 minutes); Infrastructure Design confirms the hosted agent supports that, or the Container Apps fallback applies.

### PD-3. Function settings

| Function | Memory | Timeout | Notes |
|---|---|---|---|
| Intake webhook (LC2a) | 512 MB instance | 10 s | Validates the token and enqueues; nothing else |
| Intake consumer (LC2b) | 512 MB instance | 60 s | One notification can carry a group of alerts. At 200 ms per alert, plus 3 ledger attempts of 2 s each for a slow one, 60 s covers a group of well over 100 alerts. If a message still runs out of time, its lock expires and Service Bus redelivers it, and the alerts already applied count as duplicates (BR2.2), so each delivery gets further. Clients are created once per instance, outside the handler. |
| Session starter (LC5) | in the consumer's app | 25 s | Shorter than the queue's 30-second lock, so a slow start is redelivered, not doubled |
| Recovery sweep (LC20) | in the consumer's app | 60 s | Every 5 minutes, never overlapping itself |
| Notifier (LC9) | in the consumer's app | 30 s | 3 posts with capped backoff (BR6.5) |

All run Python 3.12 on the Flex Consumption plan, outside any virtual network. They only call Azure service endpoints and Slack, and the lab has no NAT gateway (REQ-020).

### PD-4. Alert timing

The managed Prometheus alert rules are evaluated every 1 minute, and an alert fires after its rule's `for` duration. The action group then calls the intake webhook. Azure Monitor does not repeat a still-firing alert, so the recovery sweep (LC20), every 5 minutes, bounds how long a stuck incident waits for release or a session retry (BR2.5, assumption A-07).

Worst case, an alert reaches the intake one evaluation interval after its condition holds, plus action-group delivery. Infrastructure Design measures that delivery time in the lab and confirms it fits the 25-second budget below; if it does not, the budget's margin absorbs it or the gap is raised with you.

### PD-5. Skeleton session budget

- **Model.** Haiku 5.5 on Foundry, at most 3 steps (BR5.3), with a model-call timeout of 20 s and at most 2 retries (BR10.1).
- **Tool.** `k8s_read` has a per-call timeout of 30 s and at most 2 retries (C9).
- **Total.** The session's own clock stops it at 3 minutes, which REQ-120.4 requires, and the end write follows (BR5.7).

## Latency budget, as designed

| Step | Budget | Component |
|---|---|---|
| Alert fires to the webhook, enqueued on the lab topic | up to 25 s | action-group delivery, measured in Infrastructure Design (PD-4) |
| Lab topic to consumer, processed | up to 5 s, typically under 1 s | LC1, LC2b (PD-1, PD-3) |
| Consumer retries if the store is slow | up to 10 s | LC2b |
| Queue to starter to session accepted | up to 60 s, cold start included | LC4, LC5, LC6 (PD-2) |
| Margin | 20 s | |
| **Alert to `session_started`** | **120 s** | REQ-120.2 |

## How it is measured

`AlertToRecordSeconds` and `AlertToSessionSeconds` are computed from the incident timestamps when they are written. They are emitted as metrics (see `observability-design.md`), so REQ-120.1 and REQ-120.2 are read off the record rather than estimated.
