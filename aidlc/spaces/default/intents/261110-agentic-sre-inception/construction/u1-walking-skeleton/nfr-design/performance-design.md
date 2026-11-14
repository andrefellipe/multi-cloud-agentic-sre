# Performance design: u1-walking-skeleton

Sources:
- the targets in `construction/u1-walking-skeleton/nfr-requirements/performance-requirements.md` (REQ-120.1 to REQ-120.5, REQ-121.1);
- the stack in `nfr-requirements/tech-stack-decisions.md`;
- the workflows W1 to W3 in `construction/u1-walking-skeleton/functional-design/functional-spec.md`;
- the timeouts and retries of contracts C1, C3, C4 and C9 in `inception/contract-design/contract-summary.md`.

The logical components named here (LC1 to LC19) are listed in `logical-components.md`.

## Decisions

### PD-1. The intake writes once and hands the session start to a queue

- **Decision.** The intake function (LC2) applies each alert with one all-or-nothing ledger write (BR2.2). When the result says a session is needed, the same write records `session_requested` and the intake puts a SessionStartRequest on the session-start queue (LC4). A separate session starter (LC5) takes it from there. The intake never calls the agent runtime and never waits for a session (REQ-120.3).
- **Why.** Starting a session can include a runtime cold start of tens of seconds. Holding an intake execution for that would eat the concurrency cap during a burst (REQ-120.5). The queue also gives the three start attempts of contract C4 for free, and replays a dead-lettered start with a redrive (BR6.6).
- **Alternatives rejected.**
  - The intake starts the session itself: simplest, but it waits on the cold start.
  - A change stream on the incident table starts sessions: no extra message, but a failing start holds up the other changes behind it in its stream shard.

### PD-2. The agent runtime accepts a start and works in the background

The session entry point checks the incident (W3 step 1), records `session_started` (W3 step 2), starts the read as a background task, and returns at once. The starter's call therefore takes seconds, not the length of the session. AgentCore keeps the session alive while the task runs (REQ-120.4 bounds it to 3 minutes).

### PD-3. Function settings

| Function | Memory | Timeout | Notes |
|---|---|---|---|
| Intake (LC2) | 512 MB | 60 s | One notification can carry a group of alerts. At 200 ms per alert, plus 3 ledger attempts of 2 s each for a slow one, 60 s covers a group of well over 100 alerts. If a notification still runs out of time, the platform retries it, and the alerts already applied count as duplicates (BR2.2), so each retry gets further. Clients are created once per execution environment, outside the handler. |
| Session starter (LC5) | 256 MB | 25 s | Shorter than the queue's 30-second visibility timeout, so a slow start is retried, not doubled |
| Notifier (LC9) | 256 MB | 30 s | 3 posts with capped backoff (BR6.5) |

All three run Python 3.13 on arm64, outside any VPC. They only call AWS service endpoints and Slack, and the lab has no NAT gateway (REQ-020).

### PD-4. Alert manager timing

The alert manager's routing for the lab topic uses:
- grouping by `service` and `alertname`, so a new kind of alert for a service always starts a group of its own;
- a group wait of 10 s, which a new group waits before its first notification;
- a group interval of 15 s, which an alert joining a group that was already notified waits at most;
- a repeat interval of 1 hour.

Worst case, an alert reaches the lab topic 15 s after it fires, plus delivery: a late joiner to an existing group. That sits inside the 25-second delivery budget below. The repeat interval bounds how long a stuck incident waits for release or a session retry (BR2.5, assumption A-07).

### PD-5. Skeleton session budget

- **Model.** Haiku 4.5, at most 3 steps (BR5.3), with a model-call timeout of 20 s.
- **Tool.** `k8s_read` has a per-call timeout of 30 s and at most 2 retries (C9).
- **Total.** The session's own clock stops it at 3 minutes, which REQ-120.4 requires, and the end write follows (BR5.7).

## Latency budget, as designed

| Step | Budget | Component |
|---|---|---|
| Alert fires to the lab topic | up to 25 s | worst case a late joiner: 15 s group interval plus delivery; a new group waits 10 s (PD-4) |
| Topic to intake, processed | up to 5 s, typically under 1 s | LC1, LC2 (PD-1, PD-3) |
| Intake retries if the table is slow | up to 10 s | LC2 |
| Queue to starter to session accepted | up to 60 s, cold start included | LC4, LC5, LC6 (PD-2) |
| Margin | 20 s | |
| **Alert to `session_started`** | **120 s** | REQ-120.2 |

## How it is measured

`AlertToRecordSeconds` and `AlertToSessionSeconds` are computed from the incident timestamps when they are written. They are emitted as metrics (see `observability-design.md`), so REQ-120.1 and REQ-120.2 are read off the record rather than estimated.
