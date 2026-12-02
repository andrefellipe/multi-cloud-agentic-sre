<!-- INVARIANT: examples are single-line HTML comments so a fresh template parses to total=0 (MEMORY_EMPTY). Do NOT un-comment or split across lines. t100 guards this. -->
> This file is kept up to date automatically while the stage runs. Add observations at the review step, not by editing here directly.

## Interpretations
<!-- example: 2026-05-29T10:14:32Z — chose REST over GraphQL; the consuming team only needs CRUD, revisit if subscriptions land -->
- 2026-11-12T00:13:58Z — [unit u1-walking-skeleton] the person chose Let's Encrypt with a new domain, then, after the follow-up on its 5-per-week limit against nightly rebuilds, a load balancer with an ACM certificate; the design follows the later answer.
- 2026-11-21T06:55:40Z — [unit u2-coding-agent-guardrails] asked no questions: the person's earlier answers and the NFR design settle it. u2 is a library unit, so it owes only cicd-pipeline.md and traceability; the one AWS role and the GitHub settings are described there. Traceability is written by hand from the 25 `REQ-NNN.n` IDs, since the tool only reads `NFRx.y`.

## Deviations
<!-- example: 2026-05-29T10:14:32Z — skipped the optional caching layer the stage prose suggested; the dataset is small enough that it adds risk -->
- 2026-11-12T00:13:58Z — [unit u1-walking-skeleton] two load balancers, not the one the Q4 option described (about US$6 a month, not US$3): traffic from public-subnet nodes to an internet-facing load balancer arrives from their changing public addresses, which an allow-list cannot hold, so in-VPC clients need an internal one. Raised REQ-130.1 to about US$75 and said so in the infrastructure specification.
- 2026-11-21T06:55:40Z — [unit u2-coding-agent-guardrails] SD-12's `quality`, `pinning` and `traceability` keep running inside the existing `python-quality`, `platform-render` and `terraform-fmt-validate` checks, whose steps u2 extends, rather than becoming checks of their own. The ruleset already requires those names, and renaming them would need two ruleset changes for no gain.

## Tradeoffs
<!-- example: 2026-05-29T10:14:32Z — picked TDD over BDD this run; the team is unit-first and the domain is well-understood -->
- 2026-11-12T00:13:58Z — [unit u1-walking-skeleton] Rancher configuration (cluster import, Fleet, Cognito sign-in, the agent's user and token) is a script, not a Terraform root, so the agent's token never lands in state that CI's plan role can read; the cost is a second, non-declarative step in each rebuild.
- 2026-11-12T00:22:21Z — [unit u1-walking-skeleton] after the review, and at the person's request: personal values moved to plain SSM parameters so CI can plan without them, the Gateway target moved to the lab layer, dashboards got their own root, and bootstrap state moves into its own bucket. Plain parameters are readable by the coding agent's read-only role; accepted, as they are private but not secret.
- 2026-11-21T06:55:40Z — [unit u2-coding-agent-guardrails] `settings-wiring` compares the guard command with the PR's own wiring when the PR carries the owner's label, so a wiring change lands in one PR. The fixed safety properties stay in `main`'s check code. Comparing only with `main` would need two PRs and a window of failing checks for every wiring change.
- 2026-11-21T06:55:40Z — [unit u2-coding-agent-guardrails] the shell guard retires in the wiring PR (rollout step 6), with its cases ported in step 1. After that step the agent can no longer write `tools/claude-hooks/`, so a later retirement would fall to the person.
- 2026-11-21T07:01:12Z — [unit u2-coding-agent-guardrails] after the review (READY), fixed its five points under the person's standing rule:
  - A change the person makes reaches `main` this way: they push the branch, the machine user opens the PR, and they approve it. That follows their answer to Q7, that every PR comes from the agent's identity, and it avoids self-approval. "Require approval of the most recent push" stays off, and W10's break-glass is only for an unavailable agent identity.
  - The daily schedule is best effort, because GitHub turns it off after 60 idle days; the phase-gate checks read its state.
  - Rollout PRs merge only with every check green.
  - uv's install step in `guard-tests` is named.
  - The launch script's path and its ShellCheck coverage are named.
  - The fork exception for `terraform-plan` is stated.

## Open questions
<!-- example: 2026-05-29T10:14:32Z — confirm the retention window with compliance before the next stage hardens the schema -->
- 2026-11-12T00:13:58Z — [unit u1-walking-skeleton] where the Kubernetes read server runs waits for ADR-0002; two placements are costed in the specification. Whether the pinned provider can deploy the runtime as code, not an image, is checked in Code Generation.
- 2026-11-12T00:13:58Z — [unit u1-walking-skeleton] whether Rancher 2.15's Cognito sign-in works with a Cognito app client without a secret, which would keep the last secret out of Terraform state.
- 2026-11-21T06:55:40Z — [unit u2-coding-agent-guardrails] GitHub's documentation lists `pull_request_target` among the events whose checks count for a PR, but whether a run's checks land on the PR's head commit is confirmed only on a real PR, at rollout step 4, before any gate check becomes required.
