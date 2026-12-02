<!-- INVARIANT: examples are single-line HTML comments so a fresh template parses to total=0 (MEMORY_EMPTY). Do NOT un-comment or split across lines. t100 guards this. -->
> This file is kept up to date automatically while the stage runs. Add observations at the review step, not by editing here directly.

## Interpretations
<!-- example: 2026-05-29T10:14:32Z — chose REST over GraphQL; the consuming team only needs CRUD, revisit if subscriptions land -->
- 2026-11-10T13:46:24Z — Used the project's REQ-NNN IDs instead of the stage's FR/NFR prefixes; the request and CLAUDE.md mandate REQ-NNN in EARS, and the stage allows a team's own ID form. traceability.json carries REQ IDs with kind functional/non-functional.
- 2026-11-10T13:46:24Z — Treated the coding-agent guardrails (group A) as in scope now, ahead of Phase 1, because the request names them explicitly and the RE scan found them unmet (S1-S8).
- 2026-12-01T23:48:33Z — Reopened for ADR-0013 (move to Azure) as a Modify: kept every REQ ID and rewrote only the requirements that named an AWS service; Q1-Q11 answers stand, and Q12-Q18 settle what ADR-0013 left open. Added REQ-074 (CI review reaches Claude on Foundry), REQ-107 (keyless model access), REQ-108 (Azure-hosted US data-zone deployments) and REQ-109 (tool gateway, product chosen by a spike).

## Deviations
<!-- example: 2026-05-29T10:14:32Z — skipped the optional caching layer the stage prose suggested; the dataset is small enough that it adds risk -->
- 2026-11-10T13:46:24Z — Wrote 75 requirements, above the Standard-depth guide of 15-30, because the scope spans three phases plus development guardrails; added a Risks section the stage does not list, because the request asks for risks.
- 2026-11-10T13:46:24Z — Asked 11 questions, above the Standard guide of 5-8, because the plan left gate scenarios, latency, cost and guardrail mechanisms open.

## Tradeoffs
<!-- example: 2026-05-29T10:14:32Z — picked TDD over BDD this run; the team is unit-first and the domain is well-understood -->
- 2026-12-01T23:48:33Z — Kept REQ IDs stable even where their content changed (REQ-020 now AKS, REQ-130 now an Azure budget), rather than retiring them and issuing new IDs; downstream designs and u1/u2 code cite these IDs, so renumbering would break the trace more than reusing them does.

## Open questions
<!-- example: 2026-05-29T10:14:32Z — confirm the retention window with compliance before the next stage hardens the schema -->
- 2026-11-10T13:46:24Z — Severity threshold for starting a session (REQ-035) and the idle period for teardown (REQ-131) proposed but not asked; flagged as open questions for Functional/NFR design.
- 2026-11-10T13:46:24Z — The privileged CI check run from main's copy (REQ-008) needs careful design to avoid pull_request_target injection; flagged as risk R2.
- 2026-12-01T23:48:33Z — The team practices (Deployment) still name AWS us-east-1 and Azure East US; Q13 moved Azure to East US 2. Practices are changed at their own gate, not here, so this is listed as an open question in requirements.md.
