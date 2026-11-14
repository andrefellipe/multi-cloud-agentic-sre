<!-- INVARIANT: examples are single-line HTML comments so a fresh template parses to total=0 (MEMORY_EMPTY). Do NOT un-comment or split across lines. t100 guards this. -->
> This file is kept up to date automatically while the stage runs. Add observations at the review step, not by editing here directly.

## Interpretations
<!-- example: 2026-05-29T10:14:32Z — chose REST over GraphQL; the consuming team only needs CRUD, revisit if subscriptions land -->
- 2026-11-11T23:43:01Z — [unit u1-walking-skeleton] asked no questions in this stage: every open point was either settled by the NFR answers or belongs to Infrastructure Design (certificate, sign-in provider, Grafana, Collector, where the Kubernetes read server runs).
- 2026-11-11T23:43:01Z — [unit u1-walking-skeleton] the traceability tool found no `NFRx.y` IDs because the NFR requirements use `REQ-NNN.n`; wrote the table by hand from those IDs, so the advisory traceability check may still report its source as empty.

## Deviations
<!-- example: 2026-05-29T10:14:32Z — skipped the optional caching layer the stage prose suggested; the dataset is small enough that it adds risk -->
- 2026-11-11T23:43:01Z — [unit u1-walking-skeleton] alert rule groups go into Terraform with the Managed Prometheus workspace, not into Fleet as `components.md` and contract C1 assign them to PlatformBundles; the workspace evaluates rules, the cluster does not. Recorded in `logical-components.md`.

## Tradeoffs
<!-- example: 2026-05-29T10:14:32Z — picked TDD over BDD this run; the team is unit-first and the domain is well-understood -->
- 2026-11-11T23:43:01Z — [unit u1-walking-skeleton] handed session starts to a queue and a small starter function rather than starting them from the intake or from a table change stream; the queue gives contract C4's three attempts and a replayable redrive, at the cost of one more function and queue.
- 2026-11-11T23:43:01Z — [unit u1-walking-skeleton] one dead-letter queue for all three failure shapes instead of one per shape; one alarm and one notice path, at the cost of a replay script that tells the shapes apart.
- 2026-11-12T00:01:58Z — [unit u1-walking-skeleton] after the review, and at the person's request: grouped alerts by service and alert name with a 15 s group interval, raised the intake timeout to 60 s, and accepted a lost Slack notice for Phase 1 with a runbook check. A read-only check showed the account's Lambda concurrency limit is 10, so reserved caps wait for a quota increase the person requests.

## Open questions
<!-- example: 2026-05-29T10:14:32Z — confirm the retention window with compliance before the next stage hardens the schema -->
- 2026-11-11T23:43:01Z — [unit u1-walking-skeleton] whether AgentCore Gateway accepts the runtime's AWS identity as its inbound authorizer in us-east-1; the OAuth client-credentials fallback is in `security-design.md` SD-3.
