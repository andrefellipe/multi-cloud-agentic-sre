# Reliability design: u1-walking-skeleton

Sources:
- the requirements in `construction/u1-walking-skeleton/nfr-requirements/reliability-requirements.md` (REQ-140.1, REQ-140.2, REQ-140.3, REQ-141.1);
- the failure rules in `construction/u1-walking-skeleton/functional-design/functional-spec.md` and `rules.md`;
- the retry and dead-letter rules of contracts C1, C3, C4 and C7 in `inception/contract-design/contract-summary.md`.

Components are named by their IDs in `logical-components.md`.

## RD-1. Every path ends in a record or a dead letter (REQ-140.1)

| Failure point | First defence | Last defence |
|---|---|---|
| Table write fails (LC2) | 3 attempts with jittered backoff: base 100 ms, cap 1 s (BR6.1) | the intake writes a dead-letter item to LC8 and returns success |
| Bad notification or bad alert (LC2) | no retry; dead-lettered at once (BR1.2, BR1.3) | the same |
| Unhandled error, timeout or crash in LC2 | 2 platform retries | the on-failure destination sends the event to LC8 after at most 10 minutes (SC-1) |
| Session start refused (LC5) | the message reappears after 30 s, 3 receives in all | redrive to LC8 (BR4.5) |
| Session dies after starting (LC6) | the session's own end write, in a final block (BR5.7) | stale release by the next notification (BR3.10, BR2.5) |
| Slack down (LC9) | 3 posts with capped backoff: 1, 2 and 4 s (BR6.5) | the alarm in CloudWatch; items wait 14 days in LC8. The alarm notifies only when it changes state, so a notice lost to a Slack outage is not repeated. That is accepted for Phase 1: the u1 runbook has you check the dead-letter queue after each demo run, and u4, which owns the notifier's retries, revisits it. |

The intake writes a dead-letter item before it reports success for that alert. If even that write fails, the intake raises an error, so the platform retries and then the on-failure destination takes over. An alert is never acknowledged before it is safe.

## RD-2. Idempotency (REQ-141.1)

- **Alerts.** The idempotency key is stored in the same transaction as the incident change (BR2.2). A retry, a redelivery or a replay therefore changes nothing twice.
- **Session starts.** The starter reads the incident first and starts nothing if a session has started or the incident is terminal. The runtime checks again inside its first write, which is conditional on the status being `open` (BR4.4).
- **The end write.** It is conditional on the status being `investigating` and the session ID matching, so a late duplicate end does nothing.

## RD-3. Timeouts

| Call | Timeout | Retries |
|---|---|---|
| Ledger call | 2 s | 3 attempts (C3) |
| Queue send | 2 s | 2 |
| Runtime start (LC5) | 20 s | by the queue (SC-3) |
| Model call (LC6) | 20 s | within the 3-step cap |
| `k8s_read` through the Gateway | 30 s | 2 (C9) |
| Slack post | 5 s | 3 |
| Secret read | 2 s | 2 |

## RD-4. Data protection (REQ-140.3)

- **Incident table (LC3).** Deletion protection is on, and point-in-time recovery covers 35 days. It sits in the permanent layer, so teardown cannot reach it.
- **Dead-letter queue (LC8).** It keeps items 14 days, the most SQS allows.

## RD-5. Health

There is no long-running server to probe; the pipeline's health shows in its metrics and alarms (`observability-design.md`):
- intake errors;
- ledger write failures;
- session start failures;
- notice failures;
- dead-letter depth.

Each alarm fires on any error in 5 minutes, because in a lab any error is worth a look.

## RD-6. Degradation, most to least important

1. **Recording alerts.** It must always work. Its only dependency is the incident table; when the table fails, alerts go to LC8.
2. **Starting sessions.** It may wait, by retrying and redriving, without affecting recording.
3. **The read.** It may fail and is escalated with its reason.
4. **The Slack notice.** It may fail without affecting anything else.

## RD-7. Recovery by hand

- **Replay.** A small script, run by you in your admin terminal, reads LC8 and sends each item back by its shape (BR6.6):
  - an alert item to the intake;
  - an on-failure record, unwrapped, to the intake;
  - a session start to LC4.

  Idempotency makes running it twice safe.
- **Restore.** Point-in-time recovery restores LC3 into a new table, which you then swap in through the permanent layer's Terraform.
