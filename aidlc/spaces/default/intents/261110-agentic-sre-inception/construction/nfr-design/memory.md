<!-- INVARIANT: examples are single-line HTML comments so a fresh template parses to total=0 (MEMORY_EMPTY). Do NOT un-comment or split across lines. t100 guards this. -->
> This file is kept up to date automatically while the stage runs. Add observations at the review step, not by editing here directly.

## Interpretations
<!-- example: 2026-05-29T10:14:32Z — chose REST over GraphQL; the consuming team only needs CRUD, revisit if subscriptions land -->
- 2026-11-11T23:43:01Z — [unit u1-walking-skeleton] asked no questions in this stage: every open point was either settled by the NFR answers or belongs to Infrastructure Design (certificate, sign-in provider, Grafana, Collector, where the Kubernetes read server runs).
- 2026-11-11T23:43:01Z — [unit u1-walking-skeleton] the traceability tool found no `NFRx.y` IDs because the NFR requirements use `REQ-NNN.n`; wrote the table by hand from those IDs, so the advisory traceability check may still report its source as empty.
- 2026-11-21T06:24:56Z — [unit u2-coding-agent-guardrails] asked no questions: the person's earlier answers settle the design. Wrote the traceability by hand, as for u1, from the 25 `REQ-NNN.n` IDs. As a library unit, u2 produces only security-design.md and logical-components.md, so the time budget sits in SD-15.
- 2026-11-21T06:24:56Z — [unit u2-coding-agent-guardrails] made the known-tools list deny-by-default on one stated principle: read, plan, coordinate agents or ask the person. Tools that publish or send content outside the session stay off until a reviewed PR adds them. This follows the person's deny-by-default answers (Q3, Q4 of functional design) and is flagged to them.
- 2026-11-21T06:41:17Z — [unit u2-coding-agent-guardrails] GitHub documents two things: a job's environment appears in its OIDC subject, and an environment's branch rules see a `pull_request` job's merge ref. It does not document the subject of a `pull_request_target` job without an environment. So the simulation role relies only on the documented parts, and Infrastructure Design confirms the environment on a test PR.

## Deviations
<!-- example: 2026-05-29T10:14:32Z — skipped the optional caching layer the stage prose suggested; the dataset is small enough that it adds risk -->
- 2026-11-11T23:43:01Z — [unit u1-walking-skeleton] alert rule groups go into Terraform with the Managed Prometheus workspace, not into Fleet as `components.md` and contract C1 assign them to PlatformBundles; the workspace evaluates rules, the cluster does not. Recorded in `logical-components.md`.

## Tradeoffs
<!-- example: 2026-05-29T10:14:32Z — picked TDD over BDD this run; the team is unit-first and the domain is well-understood -->
- 2026-11-11T23:43:01Z — [unit u1-walking-skeleton] handed session starts to a queue and a small starter function rather than starting them from the intake or from a table change stream; the queue gives contract C4's three attempts and a replayable redrive, at the cost of one more function and queue.
- 2026-11-11T23:43:01Z — [unit u1-walking-skeleton] one dead-letter queue for all three failure shapes instead of one per shape; one alarm and one notice path, at the cost of a replay script that tells the shapes apart.
- 2026-11-12T00:01:58Z — [unit u1-walking-skeleton] after the review, and at the person's request: grouped alerts by service and alert name with a 15 s group interval, raised the intake timeout to 60 s, and accepted a lost Slack notice for Phase 1 with a runbook check. A read-only check showed the account's Lambda concurrency limit is 10, so reserved caps wait for a quota increase the person requests.
- 2026-11-21T06:24:56Z — [unit u2-coding-agent-guardrails] the shell analyser tracks `cd` and variable assignments within a command, and blocks any write segment whose target it cannot resolve. That is stricter than a plain text match and may block some legitimate commands with dynamic paths, but anything else leaves a way round the protected paths.
- 2026-11-21T06:41:17Z — [unit u2-coding-agent-guardrails] after the review, fixed all six points under the person's standing rule (fix, then say what changed). Changes:
  - The simulation permission moved to its own role behind a `guardrail-gate` environment limited to `main`. This refines BR6.8, REQ-013.1 and the tech-stack decision, which put it on the plan role that PR code can assume.
  - Dry runs exempt only bare, `client` or `server` values.
  - The label gate pages the whole file list, checks both names of a rename, and fails closed at the limit.
  - The guard runs uv, aws and gh by Homebrew's absolute paths, which join the protected set.
  - The AWS read model gained a reviewed service list and a named deny table.
  - The known tools are named. The web reads are listed because the shell already reaches the network.

## Open questions
<!-- example: 2026-05-29T10:14:32Z — confirm the retention window with compliance before the next stage hardens the schema -->
- 2026-11-11T23:43:01Z — [unit u1-walking-skeleton] whether AgentCore Gateway accepts the runtime's AWS identity as its inbound authorizer in us-east-1; the OAuth client-credentials fallback is in `security-design.md` SD-3.
- 2026-11-21T06:41:17Z — [unit u2-coding-agent-guardrails] whether the live read-only role should also deny function environments, item data and token minting (SD-5). Infrastructure Design checks the live role and raises any gap with the person.
