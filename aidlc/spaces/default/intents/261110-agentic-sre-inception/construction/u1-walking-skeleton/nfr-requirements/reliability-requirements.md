# Reliability requirements: u1-walking-skeleton

Sources:
- the reliability requirements in `inception/requirements-analysis/requirements.md` (REQ-033, REQ-140, REQ-141);
- the retry, timeout and dead-letter rules of contracts C1, C3, C4 and C7 in `inception/contract-design/contract-summary.md`;
- the u1 design in `construction/u1-walking-skeleton/functional-design/functional-spec.md` and `rules.md` (BR2.2, BR2.5, BR3.10, BR4.5, BR6.1 to BR6.6);
- your answer to Q2 in `nfr-requirements-questions.md`: the incident history is kept across teardowns.

## Availability

The lab runs only while you work, and it is torn down between sessions. There is no availability SLO in u1. The reliability target is about not losing alerts while the lab is up:
- **SLI:** the share of accepted alerts that end in an incident record or in the dead-letter queue.
- **Target:** 100% in every demo and gate run, with no exceptions allowed (REQ-140).

## Requirements

| ID | Requirement (EARS) | Target | Verified by |
|---|---|---|---|
| REQ-140.1 | IF the intake fails for any reason, THEN THE SYSTEM SHALL not lose the alert. Handled failures go to the dead-letter queue from the intake's own code (BR1.2, BR1.3, BR6.1, BR6.2). Crashes and timeouts outside it go there through the function's on-failure destination, after the platform's retries. | Every accepted alert ends in an incident or the dead-letter queue | Fault-injection tests: table write denied, function forced to time out, malformed message |
| REQ-140.2 | THE SYSTEM SHALL keep dead-lettered items for 14 days, and SHALL notify you within 5 minutes of the queue going from empty to holding items (BR6.3), whether or not the lab is up. The notifier and its secret live in the permanent layer with the queue (REQ-131.1). | 14-day retention; one notice per 5-minute period | Terraform plan review; notifier integration test |
| REQ-140.3 | THE SYSTEM SHALL protect the incident history in the permanent layer (Q2): deletion protection on the incident table, and point-in-time recovery for 35 days. | Both settings on | Terraform plan review |
| REQ-141.1 | THE SYSTEM SHALL make alert intake idempotent: a redelivered notification has the same effect as one delivery, for 14 days after the first (BR2.1 to BR2.3). Webhook idempotency is u7's. | One alert recorded per key | Unit test with a duplicated SNS message; replay test (BR6.6) |

## Failure behaviour

| Failure | Behaviour | Rule |
|---|---|---|
| Incident table rejects writes | 3 attempts with jittered backoff, then the dead-letter queue and a notice | BR6.1 |
| Two writers change one incident at once | conditional write; re-read and re-apply up to 3 times | BR3.8 |
| Agent runtime refuses to start a session | 3 attempts within 120 s, then the dead-letter queue; the next alert, a repeat included, requests again | BR4.5, BR2.5 |
| Session dies after starting | the incident is released by the next notification that reaches it, 15 minutes after the session started | BR3.10, BR2.5 |
| Rancher proxy or Gateway down | the read records the error; the incident is escalated with `read_failed` | BR5.6, BR5.7 |
| Model throttled | retried within the 3-step cap; then `step_cap_reached` | BR5.3 |
| Slack down or its secret missing | 3 attempts, then logged; the dead-letter alarm stays visible in CloudWatch; the caller is never blocked | BR6.5 |

## Recovery

- **A dead-lettered item:** you replay it after fixing the cause. Alerts go back through the intake; session starts go back to the runtime after a check. Neither has a double effect (BR6.6).
- **A lab rebuild:** the permanent layer is untouched (REQ-131.1), so incidents, the duplicate memory and the dead-letter queue survive. The rebuild itself is u3's.
- **A lost incident table:** point-in-time recovery restores it to any second in the last 35 days (REQ-140.3).
