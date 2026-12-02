# Reliability design: u1-walking-skeleton

Sources:
- the requirements in `construction/u1-walking-skeleton/nfr-requirements/reliability-requirements.md` (REQ-140.1, REQ-140.2, REQ-140.3, REQ-141.1);
- the failure rules in `construction/u1-walking-skeleton/functional-design/functional-spec.md` and `rules.md`;
- the retry and dead-letter rules of contracts C1, C3, C4 and C7 in `inception/contract-design/contract-summary.md`.

Components are named by their IDs in `logical-components.md`. This version follows repository ADR-0013 (move to Azure); the RD numbering is kept.

## RD-1. Every path ends in a record or a dead letter (REQ-140.1)

| Failure point | First defence | Last defence |
|---|---|---|
| Webhook cannot enqueue (LC2a) | it returns 503, so the action group retries the delivery a few times over a short window | the alert is never acknowledged before it is in LC1 (contract C1). An outage longer than the retry window loses that alert: Azure Monitor does not repeat a still-firing alert, and the recovery sweep only sees incidents already in LC3. This residual loss window is accepted for the lab; the failed-delivery alert rule (OD-4) emails you so you can re-fire the alert. |
| Store write fails (LC2b) | 3 attempts with jittered backoff: base 100 ms, cap 1 s (BR6.1) | the consumer dead-letters the message to LC8 with its reason and completes it |
| Bad notification or bad alert (LC2b) | no retry; dead-lettered at once (BR1.2, BR1.3) | the same |
| Unhandled error, timeout or crash in LC2b | the message is not settled; its lock expires after 30 s and Service Bus redelivers it | after the maximum delivery count (3), Service Bus moves it to LC8 itself |
| Session start refused (LC5) | the message is redelivered after its lock expires, 3 deliveries in all | moved to LC4's dead-letter sub-queue (BR4.5); the recovery sweep (LC20) re-requests (BR2.5) |
| Session dies after starting (LC6) | the session's own end write, in a final block (BR5.7) | stale release by the recovery sweep or the next notification (BR3.10, BR2.5) |
| Model call fails (LC6) | at most 2 retries with capped backoff (BR10.1) | the session ends `model_unavailable` and escalates |
| Slack down (LC9) | 3 posts with capped backoff: 1, 2 and 4 s (BR6.5) | the alert rule stays fired in Azure Monitor and the action group's email still reaches you; items wait in LC8 until handled. A notice lost to a Slack outage is not repeated. That is accepted for Phase 1: the u1 runbook has you check the dead-letter sub-queues after each demo run, and u4, which owns the notifier's retries, revisits it. |

An alert is never acknowledged before it is safe: the webhook acknowledges only after the enqueue, and the consumer completes a message only after its incident change or its dead-letter item is written. The one gap is before the webhook: an alert the action group gives up on is lost, and detected (RD-1, first row).

## RD-2. Idempotency (REQ-141.1)

- **Alerts.** The idempotency key is stored in the same transactional batch as the incident change (BR2.2). A retry, a redelivery or a replay therefore changes nothing twice.
- **Session starts.** The starter reads the incident first and starts nothing if a session has started or the incident is terminal. The hosted agent checks again inside its first write, which is ETag-checked and conditional on the status being `open` (BR4.4).
- **The end write.** It is conditional on the status being `investigating` and the session ID matching, so a late duplicate end does nothing.

## RD-3. Timeouts

| Call | Timeout | Retries |
|---|---|---|
| Ledger call | 2 s | 3 attempts (C3) |
| Queue send | 2 s | 2 |
| Hosted-agent start (LC5) | 20 s | by the queue (SC-3) |
| Model call (LC6) | 20 s | at most 2 (BR10.1), within the 3-step cap |
| `k8s_read` through the tool gateway | 30 s | 2 (C9) |
| Slack post | 5 s | 3 |
| Secret read | 2 s | 2 |

## RD-4. Data protection (REQ-140.3)

- **Incident store (LC3).** A CanNotDelete lock is on the Cosmos DB account, and continuous backup covers 30 days. It sits in the permanent layer, so teardown cannot reach it.
- **Dead-letter sub-queues (LC8).** Dead-lettered messages do not expire; they stay until you replay or discard them (REQ-140.2).

## RD-5. Health

There is no long-running server to probe; the pipeline's health shows in its metrics and alert rules (`observability-design.md`):
- intake errors;
- ledger write failures;
- session start failures;
- model call failures;
- notice failures;
- dead-letter count.

Each alert rule fires on any error in 5 minutes, because in a lab any error is worth a look.

## RD-6. Degradation, most to least important

1. **Recording alerts.** It must always work. Its only dependencies are LC1 and the incident store; when the store fails, alerts go to LC8.
2. **Starting sessions.** It may wait, by retrying and dead-lettering with the recovery sweep behind it, without affecting recording.
3. **The model call and the read.** They may fail and are escalated with their reason.
4. **The Slack notice.** It may fail without affecting anything else.

## RD-7. Recovery by hand

- **Replay.** A small script, run by you in your own terminal, reads LC8 and sends each item back by its shape (BR6.6):
  - an alert item, or an alert message Service Bus dead-lettered, to LC1;
  - a session start to LC4.

  Idempotency makes running it twice safe.
- **Restore.** Continuous backup restores LC3 into a new Cosmos DB account, which you then swap in through the permanent layer's Terraform.
