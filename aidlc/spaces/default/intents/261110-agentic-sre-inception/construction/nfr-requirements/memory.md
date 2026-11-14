<!-- INVARIANT: examples are single-line HTML comments so a fresh template parses to total=0 (MEMORY_EMPTY). Do NOT un-comment or split across lines. t100 guards this. -->
> This file is kept up to date automatically while the stage runs. Add observations at the review step, not by editing here directly.

## Interpretations
<!-- example: 2026-05-29T10:14:32Z — chose REST over GraphQL; the consuming team only needs CRUD, revisit if subscriptions land -->
- 2026-11-11T23:30:29Z — [unit u1-walking-skeleton] wrote the detailed IDs as `REQ-NNN.n` rather than `NFRx.y`; this project's inception NFRs carry REQ IDs (REQ-110 to REQ-152), and the traceability tool listed exactly those.
- 2026-11-11T23:30:29Z — [unit u1-walking-skeleton] security controls that come from functional requirements (REQ-013, REQ-020, REQ-021, REQ-030, REQ-050, REQ-054, REQ-102, REQ-103) carry their own sub-IDs beside the NFR ones, so each control traces to the requirement that motivates it.

## Deviations
<!-- example: 2026-05-29T10:14:32Z — skipped the optional caching layer the stage prose suggested; the dataset is small enough that it adds risk -->

## Tradeoffs
<!-- example: 2026-05-29T10:14:32Z — picked TDD over BDD this run; the team is unit-first and the domain is well-understood -->
- 2026-11-11T23:30:29Z — [unit u1-walking-skeleton] set u1's cost target at about US$60 a month for about 110 lab hours, from list prices; the same lab left running all month is about US$250, so the scalability file says plainly that the lab layer is destroyed by hand until u3's teardown exists.
- 2026-11-11T23:30:29Z — [unit u1-walking-skeleton] capped telemetry (2,000 series, warning-level demo logs, 10% traces) because the demo's default volume alone could exceed the US$150 budget in Managed Prometheus samples and CloudWatch ingestion.
- 2026-11-11T23:38:28Z — [unit u1-walking-skeleton] after the review, and at the person's request, made the intake one write per alert with the session start handed off, and raised its cap from 5 to 10; a cap that throttles would push alerts into Lambda's retry queue, whose backoff ignores the 60-second deadline.

## Open questions
<!-- example: 2026-05-29T10:14:32Z — confirm the retention window with compliance before the next stage hardens the schema -->
- 2026-11-11T23:30:29Z — [unit u1-walking-skeleton] Infrastructure Design must check whether the Terraform AWS provider covers the AgentCore Runtime, Gateway and Identity resources; the Cloud Control provider is the fallback.
- 2026-11-11T23:30:29Z — [unit u1-walking-skeleton] u1's first Python PR needs a CI job under `.github/`, a path REQ-001 and REQ-007 protect; Code Generation should raise it with the person as a guardrail change, not slip it into a feature PR.
