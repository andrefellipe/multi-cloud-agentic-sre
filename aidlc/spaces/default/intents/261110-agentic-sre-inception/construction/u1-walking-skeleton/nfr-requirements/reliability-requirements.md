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
| REQ-140.1 | IF the intake fails for any reason, THEN THE SYSTEM SHALL not lose the alert. The webhook returns success only after the notification is in the Service Bus queue "alerts"; otherwise the action group retries (contract C1). Handled failures in the consumer go to the dead-letter sub-queue from its own code (BR1.2, BR1.3, BR6.1, BR6.2). Crashes and timeouts outside it leave the message unsettled, so Service Bus redelivers it, and after the queue's maximum delivery count (3) moves it to the dead-letter sub-queue itself. | Every accepted alert ends in an incident or the dead-letter sub-queue | Fault-injection tests: store write denied, consumer forced to time out, malformed message, webhook with the queue unreachable |
| REQ-140.2 | THE SYSTEM SHALL keep dead-lettered items until you replay or discard them (Service Bus dead-letter messages do not expire), and SHALL notify you within 5 minutes of the dead-letter count going from zero to more than zero (BR6.3), whether or not the lab is up. The notifier, its secret and the queue live in the permanent layer (REQ-131.1). | Items kept until handled; one notice per 5-minute period | Terraform plan review; notifier integration test |
| REQ-140.3 | THE SYSTEM SHALL protect the incident history in the permanent layer (Q2): a CanNotDelete resource lock on the Cosmos DB account, and continuous backup with point-in-time restore for 30 days. | Lock and backup tier set | Terraform plan review |
| REQ-141.1 | THE SYSTEM SHALL make alert intake idempotent: a redelivered notification has the same effect as one delivery, for 14 days after the first (BR2.1 to BR2.3). Webhook idempotency is u7's. | One alert recorded per key | Unit test with a duplicated Service Bus message; replay test (BR6.6) |

## Failure behaviour

| Failure | Behaviour | Rule |
|---|---|---|
| Incident store rejects writes | 3 attempts with jittered backoff, then the dead-letter sub-queue and a notice | BR6.1 |
| Two writers change one incident at once | ETag-checked write; re-read and re-apply up to 3 times | BR3.8 |
| Hosted agent refuses to start a session | 3 attempts within 120 s, then the dead-letter sub-queue; the recovery sweep or the next alert requests again | BR4.5, BR2.5 |
| Session dies after starting | the incident is released by the recovery sweep or the next notification that reaches it, 15 minutes after the session started | BR3.10, BR2.5 |
| Rancher proxy or tool gateway down | the read records the error; the incident is escalated with `read_failed` | BR5.6, BR5.7 |
| Model refused, throttled or unreachable | at most 2 retries; then `model_unavailable` | BR10.1 |
| Slack down or its secret missing | 3 attempts, then logged; the dead-letter alert stays visible in Azure Monitor; the caller is never blocked | BR6.5 |

## Recovery

- **A dead-lettered item:** you replay it after fixing the cause. Alerts go back through the intake; session starts go back to the hosted agent after a check. Neither has a double effect (BR6.6).
- **A lab rebuild:** the permanent layer is untouched (REQ-131.1), so incidents, the duplicate memory and the dead-letter sub-queue survive. The rebuild itself is u3's.
- **A lost incident store:** continuous backup restores it to any point in the last 30 days, into a new account (REQ-140.3).
