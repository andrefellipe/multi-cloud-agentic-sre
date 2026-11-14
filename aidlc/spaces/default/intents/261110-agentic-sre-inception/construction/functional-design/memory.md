<!-- INVARIANT: examples are single-line HTML comments so a fresh template parses to total=0 (MEMORY_EMPTY). Do NOT un-comment or split across lines. t100 guards this. -->
> This file is kept up to date automatically while the stage runs. Add observations at the review step, not by editing here directly.

## Interpretations
<!-- example: 2026-05-29T10:14:32Z — chose REST over GraphQL; the consuming team only needs CRUD, revisit if subscriptions land -->
- 2026-11-11T22:44:58Z — [unit u1-walking-skeleton] defined the full incident state machine, not only u1's subset; u1 owns contract C3 and its ledger refuses any transition outside the table, so later units extend it additively instead of each inventing transitions.
- 2026-11-11T22:44:58Z — [unit u1-walking-skeleton] measured the latency timestamps from the triggering alert (the first alert at a session severity, BR4.6); with Q2's severity rise, timing from incident creation would give negative or misleading alert-to-record figures.

## Deviations
<!-- example: 2026-05-29T10:14:32Z — skipped the optional caching layer the stage prose suggested; the dataset is small enough that it adds risk -->

## Tradeoffs
<!-- example: 2026-05-29T10:14:32Z — picked TDD over BDD this run; the team is unit-first and the domain is well-understood -->
- 2026-11-11T22:44:58Z — [unit u1-walking-skeleton] wrote one session-request rule (BR4.2: an incident at a session severity with no session gets one) instead of three; it covers a new incident, the Q2 severity rise and a retry after a failed start.
- 2026-11-11T22:44:58Z — [unit u1-walking-skeleton] added the stale-session release (BR3.10) in u1 rather than leaving it to u5; without it a crashed skeleton session would hold its service's open incident forever and the demo could not be repeated.
- 2026-11-11T23:23:17Z — [unit u1-walking-skeleton] after the design review, and at the person's request, let repeated alerts and resolved messages drive recovery (BR2.5, BR3.5) instead of adding a scheduled sweep; no new component in u1, at the cost that release waits up to Alertmanager's repeat interval (assumption A-07).

## Open questions
<!-- example: 2026-05-29T10:14:32Z — confirm the retention window with compliance before the next stage hardens the schema -->
- 2026-11-11T22:44:58Z — [unit u1-walking-skeleton] the access review (Q6) needs the agent's Rancher token, which the coding agent may not read (REQ-013); Infrastructure Design must say where it runs, and the skeleton's verification command depends on that answer.
- 2026-11-11T22:44:58Z — [unit u1-walking-skeleton] assumed the alert manager's SNS message carries the contract C1 JSON (assumption A-01); check it against a recorded real message in Code Generation before the intake parser is final.
