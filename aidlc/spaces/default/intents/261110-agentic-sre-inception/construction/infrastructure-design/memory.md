<!-- INVARIANT: examples are single-line HTML comments so a fresh template parses to total=0 (MEMORY_EMPTY). Do NOT un-comment or split across lines. t100 guards this. -->
> This file is kept up to date automatically while the stage runs. Add observations at the review step, not by editing here directly.

## Interpretations
<!-- example: 2026-05-29T10:14:32Z — chose REST over GraphQL; the consuming team only needs CRUD, revisit if subscriptions land -->
- 2026-11-12T00:13:58Z — [unit u1-walking-skeleton] the person chose Let's Encrypt with a new domain, then, after the follow-up on its 5-per-week limit against nightly rebuilds, a load balancer with an ACM certificate; the design follows the later answer.

## Deviations
<!-- example: 2026-05-29T10:14:32Z — skipped the optional caching layer the stage prose suggested; the dataset is small enough that it adds risk -->
- 2026-11-12T00:13:58Z — [unit u1-walking-skeleton] two load balancers, not the one the Q4 option described (about US$6 a month, not US$3): traffic from public-subnet nodes to an internet-facing load balancer arrives from their changing public addresses, which an allow-list cannot hold, so in-VPC clients need an internal one. Raised REQ-130.1 to about US$75 and said so in the infrastructure specification.

## Tradeoffs
<!-- example: 2026-05-29T10:14:32Z — picked TDD over BDD this run; the team is unit-first and the domain is well-understood -->
- 2026-11-12T00:13:58Z — [unit u1-walking-skeleton] Rancher configuration (cluster import, Fleet, Cognito sign-in, the agent's user and token) is a script, not a Terraform root, so the agent's token never lands in state that CI's plan role can read; the cost is a second, non-declarative step in each rebuild.
- 2026-11-12T00:22:21Z — [unit u1-walking-skeleton] after the review, and at the person's request: personal values moved to plain SSM parameters so CI can plan without them, the Gateway target moved to the lab layer, dashboards got their own root, and bootstrap state moves into its own bucket. Plain parameters are readable by the coding agent's read-only role; accepted, as they are private but not secret.

## Open questions
<!-- example: 2026-05-29T10:14:32Z — confirm the retention window with compliance before the next stage hardens the schema -->
- 2026-11-12T00:13:58Z — [unit u1-walking-skeleton] where the Kubernetes read server runs waits for ADR-0002; two placements are costed in the specification. Whether the pinned provider can deploy the runtime as code, not an image, is checked in Code Generation.
- 2026-11-12T00:13:58Z — [unit u1-walking-skeleton] whether Rancher 2.15's Cognito sign-in works with a Cognito app client without a secret, which would keep the last secret out of Terraform state.
