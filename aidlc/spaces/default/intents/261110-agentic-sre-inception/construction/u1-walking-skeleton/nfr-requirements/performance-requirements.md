# Performance requirements: u1-walking-skeleton

Sources:
- the latency targets in `inception/requirements-analysis/requirements.md` (REQ-120, REQ-121);
- the timeouts and retries in `inception/contract-design/contract-summary.md` (contracts C1, C3, C4, C9);
- the workflows in `construction/u1-walking-skeleton/functional-design/functional-spec.md`;
- the rules in `construction/u1-walking-skeleton/functional-design/rules.md`.

Each ID inherits its inception requirement and adds a sub-number. Only u1's share of REQ-120 is here; the PR and merge targets belong to u6 and u7.

## Requirements

| ID | Requirement (EARS) | Target | Verified by |
|---|---|---|---|
| REQ-120.1 | WHEN an alert at a session severity fires, THE SYSTEM SHALL record it on an incident within 60 seconds, measured as `record_created` minus `alert_fired` (BR4.6). | 60 s or less for every incident in a gate or demo run; suspect start times excluded (BR1.7) | Skeleton acceptance scenario step 3; the `AlertToRecordSeconds` metric |
| REQ-120.2 | WHEN an incident needs a session, THE SYSTEM SHALL start it within 2 minutes of the alert firing, measured as `session_started` minus `alert_fired`. | 120 s or less for every incident whose first start attempt succeeds. An incident that needed a retried start is reported as a miss, with its attempt count, because the retry window (C4) is itself 120 s. | Skeleton acceptance scenario step 4; the `AlertToSessionSeconds` metric |
| REQ-120.3 | THE SYSTEM SHALL process one alert with a single ledger write and SHALL never wait for an agent session to run: starting the session is handed off and the intake returns. | Expected mean 200 ms or less per alert; ceiling 2 s at the 95th percentile, excluding retries, so that three ledger attempts still fit inside REQ-120.1; ledger call timeout 2 s (C3) | Integration test against the incident table; intake duration metric |
| REQ-120.4 | THE SYSTEM SHALL bound one skeleton session's run time. | At most 3 model steps (BR5.3); each tool call 30 s at most with 2 retries (C9); whole session 3 minutes or less | Session trace; unit test of the step cap |
| REQ-120.5 | WHILE an alert burst of up to 200 alerts arrives in one minute, THE SYSTEM SHALL still meet REQ-120.1 and REQ-120.2 for the incidents it creates, and SHALL lose no alert. | No deadline missed, no throttled intake invocation, every alert in an incident or the dead-letter queue | Burst test with recorded fixtures; this file holds the one definition, which `scalability-requirements.md` points to |
| REQ-121.1 | THE SYSTEM SHALL store the incident timestamps as UTC instants with millisecond precision: `alert_fired`, `record_created`, `session_requested`, `session_started` and `escalated`. Later units fill the rest. | Every u1 incident carries the timestamps its path reached | Schema check in unit tests; skeleton demo record |

## Latency budget for one incident

The 2-minute session target is shared out so that each step has room for its retries:

| Step | Budget | Basis |
|---|---|---|
| Alert rule evaluation to the action group to the intake webhook and the Service Bus queue | up to 30 s | rule evaluation interval and action group delivery; set in Infrastructure Design |
| Intake processing with up to 3 ledger attempts | up to 10 s | REQ-120.3 and jittered backoff (C1, C3) |
| Session request to session start | up to 60 s | first attempt, runtime cold start included; a retried start is a reported miss (REQ-120.2) |
| Margin | 20 s | |
| **Total to `session_started`** | **120 s** | REQ-120.2 |

## Burst arithmetic behind REQ-120.5

- 200 alerts in one minute is about 3.3 alerts a second.
- At the expected mean of 200 ms per alert (REQ-120.3), one intake execution handles 5 alerts a second. The cap of 10 concurrent executions (REQ-130.3) gives about 50 a second, roughly 15 times the burst.
- At the 2-second ceiling, the same cap still handles 5 alerts a second, above the burst.
- If the cap were ever reached, the extra deliveries would wait in the Service Bus queue and none would be lost, but they could miss the 60-second deadline, so the burst test passes only if no delivery waits longer than the deadline allows.

## Not targets in u1

- Model response time on its own: it counts only through REQ-120.4.
- Throughput beyond the lab's scale: see `scalability-requirements.md`.
- The PR and merge latencies of REQ-120: u6 and u7.
