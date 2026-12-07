# ADR-0020: Let the queue dead-letter, and space session-start retries in the function

- Status: Accepted
- Date: 2026-12-07
- Requirements: REQ-140.1, REQ-034

## Context

The design for the Azure pipeline says two things about failed messages:

- The intake consumer dead-letters a message it cannot use at once, with its reason, and completes it (`reliability-design.md`; BR1.2, BR1.3, BR6.1, BR6.2).
- A refused session start is redelivered after its lock expires, 3 deliveries in all, about 30 seconds apart, inside the 120-second deadline (SC-3, BR4.5).

Both assume the function decides what happens to its message. On Azure Functions with Python it does not:

- The host completes the message when the function returns and abandons it when the function raises. Microsoft's Service Bus trigger page (updated 2026-09-24) says automatic completion "must be `true` for non-C# functions", and neither that page, the Python reference (updated 2026-09-23) nor the Python Service Bus binding package documents a way for Python code to complete, abandon or dead-letter a message.
- An abandoned message is available again at once. The lock duration only matters when a function times out or crashes. A function that raises three times spends its three deliveries within seconds.
- Service Bus moves a message to the queue's dead-letter sub-queue only when the delivery count reaches the queue's maximum, or when the message expires.

## Decision

1. The consumer raises for every message it cannot process. Service Bus delivers it again and dead-letters it at the queue's maximum delivery count, 3. The message arrives in the dead-letter sub-queue whole and unchanged and is replayed through the same queue. The reason is not on the message: it is in the log line and in the `AlertsDeadLettered` metric of the last delivery.
2. An alert that was applied before a later failure is a duplicate on redelivery and changes nothing (BR2.2), so the extra deliveries are safe.
3. The session starter waits before it raises: 30 seconds by default (`SESSION_START_RETRY_DELAY_SECONDS`, 0 to 60), and not after the last delivery. The three attempts are then about 30 seconds apart, as SC-3 intends. The starter's time limit is 60 seconds, not the 25 seconds of PD-3, and the host renews the message's lock while the function waits.
4. A request the starter cannot read is not waited for: it uses its three deliveries at once and is dead-lettered.

## Options considered

- **Raise and let the queue dead-letter (chosen).** The only behaviour the documentation supports for Python. Nothing is lost, and the dead-letter sub-queues of the design (LC8) stay as they are.
- **Complete the message and send a copy to a dead-letter queue of our own, with the reason.** Keeps the reason on the message and dead-letters at once. It replaces the sub-queues with two more queues, changes the dead-letter alert rule and the replay tool, gives the consumer and the starter a sender role they do not have (SD-1), and opens a gap: a send that fails after the decision leaves the message nowhere unless the function then raises anyway.
- **Complete the session start and schedule a new copy with the next attempt number.** Spaces the attempts without holding an instance. The starter would need a sender role on its own queue, and the third failure would have to be parked by code, as above.
- **Read the queues with the Service Bus SDK in a container, not with a trigger.** Gives full control over each message. It leaves Azure Functions for this part of the pipeline (PD-3) and adds an always-running process to pay for.
- **Wait for a Python settlement API.** Nothing documented today, and the skeleton cannot wait for it.

## Consequences

- A message that can never be read is delivered three times before it is kept. The cost is two extra executions.
- The replay tool cannot show why an item was dead-lettered. The runbook has to point to the log query for the last delivery's reason.
- The consumer's `ALERTS_MAX_DELIVERY_COUNT` must equal the queue's maximum delivery count, or `AlertsDeadLettered` is counted on the wrong delivery. A test reads both and compares them.
- While it waits, a starter invocation holds one of the starter's five concurrent calls. Six or more session starts refused at the same moment queue behind the wait.
- BR1.2, BR1.3, BR6.1, BR6.2 and the two rows of `reliability-design.md` are not built as written. This is recorded as a deviation at the Code Generation review.
- If Microsoft documents message settlement for Python, option 2's reason-on-the-message can be had without a second queue, and this decision should be looked at again.

## AI involvement

Claude found the limit while building PR 4, checked it against Microsoft's documentation on 2026-12-07, built the chosen option and recommended keeping it. I accepted the recommendation as given on 2026-12-07 and rejected nothing.
