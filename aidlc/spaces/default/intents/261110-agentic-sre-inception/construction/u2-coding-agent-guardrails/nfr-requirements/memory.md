<!-- INVARIANT: examples are single-line HTML comments so a fresh template parses to total=0 (MEMORY_EMPTY). Do NOT un-comment or split across lines. t100 guards this. -->
> This file is kept up to date automatically while the stage runs. Add observations at the review step, not by editing here directly.

## Interpretations
<!-- example: 2026-05-29T10:14:32Z — chose REST over GraphQL; the consuming team only needs CRUD, revisit if subscriptions land -->
- 2026-12-10T01:03:53Z — [unit u2-coding-agent-guardrails] Modified the outputs of 2026-11-21 at the owner's choice; Q1 and Q2 stand. Q2's 3-second identity check was kept for Azure after timing a local Azure CLI account command at about 0.13 s on 2026-12-10.
- 2026-12-10T01:03:53Z — [unit u2-coding-agent-guardrails] u2 is a library unit, so only security-requirements, tech-stack-decisions and traceability apply (produces_kinds), as before.
- 2026-12-10T01:03:53Z — [unit u2-coding-agent-guardrails] REQ-130 (lab budget) was N/A for u2; the review action now spends model calls from that budget, so REQ-130.1 covers u2's share (Q3) and the budget itself stays with u3.

## Deviations
<!-- example: 2026-05-29T10:14:32Z — skipped the optional caching layer the stage prose suggested; the dataset is small enough that it adds risk -->
- 2026-12-10T01:03:53Z — [unit u2-coding-agent-guardrails] REQ-013.1 replaces the AWS policy simulation (iam-simulation) with the read-only-role check, and the old row that gave the AWS OIDC CI role a simulation permission is gone: infra/aws now holds only the DNS delegation.

- 2026-12-10T01:03:53Z — [unit u2-coding-agent-guardrails] After the advisory review (READY), fixed its four points: the guard's interpreter is CPython 3.12, the project's pinned version (the earlier text said 3.13, which the repository no longer pins); REQ-013.3 names the role-check identity's two Azure actions and two Graph permissions; the bootstrap script checks the protection of the two new environments before trusting them; traceability.json lists the refined functional requirements in its reverse list.

## Tradeoffs
<!-- example: 2026-05-29T10:14:32Z — picked TDD over BDD this run; the team is unit-first and the domain is well-understood -->
- 2026-12-10T01:03:53Z — [unit u2-coding-agent-guardrails] The Azure identity check reads one access token through the agent's folder and decodes its claims in memory, rather than only reading the CLI's local profile: one call proves the sign-in still works and gives the object ID, at the cost of the guard handling a token it must never store or print.
- 2026-12-10T01:03:53Z — [unit u2-coding-agent-guardrails] The two new CI identities are created by extending infra/azure/bootstrap.sh, as u1 did for the plan identity, rather than by Terraform's Entra provider, which would need Graph write rights at apply time.

## Open questions
<!-- example: 2026-05-29T10:14:32Z — confirm the retention window with compliance before the next stage hardens the schema -->
- 2026-12-10T01:03:53Z — [unit u2-coding-agent-guardrails] Which token claim marks a user rather than an app in the Azure Resource Manager tokens the CLI returns is confirmed against a real token in code generation, without printing it.
