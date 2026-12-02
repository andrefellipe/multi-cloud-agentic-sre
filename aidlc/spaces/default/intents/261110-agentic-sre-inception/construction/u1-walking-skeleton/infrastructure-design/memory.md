<!-- INVARIANT: examples are single-line HTML comments so a fresh template parses to total=0 (MEMORY_EMPTY). Do NOT un-comment or split across lines. t100 guards this. -->
> This file is kept up to date automatically while the stage runs. Add observations at the review step, not by editing here directly.

## Interpretations
<!-- example: 2026-05-29T10:14:32Z — chose REST over GraphQL; the consuming team only needs CRUD, revisit if subscriptions land -->
- 2026-12-02T01:22:06Z [unit u1-walking-skeleton] — Redone for Azure (person chose Redo; Q5 delegate a subdomain to Azure DNS, Q6 Entra ID). Drafted by the platform lead with East US 2 retail prices: about US$66/month at 110 lab hours, inside REQ-130.1. Design changes surfaced for the person: Grafana Standard moved to the lab layer (Essential retired), a separate starter function app (Service Bus concurrency is per app), Rancher's Entra sign-in needs a client secret (departs from SD-10; needs an ADR), per-user MFA on the free tenant, CI plan identity needs Reader plus key-list actions and Graph Application.Read.All. Corrected the draft's claim that the Slack URL still lives in AWS Secrets Manager (deleted in the November teardown).

## Deviations
<!-- example: 2026-05-29T10:14:32Z — skipped the optional caching layer the stage prose suggested; the dataset is small enough that it adds risk -->

## Tradeoffs
<!-- example: 2026-05-29T10:14:32Z — picked TDD over BDD this run; the team is unit-first and the domain is well-understood -->

## Open questions
<!-- example: 2026-05-29T10:14:32Z — confirm the retention window with compliance before the next stage hardens the schema -->
