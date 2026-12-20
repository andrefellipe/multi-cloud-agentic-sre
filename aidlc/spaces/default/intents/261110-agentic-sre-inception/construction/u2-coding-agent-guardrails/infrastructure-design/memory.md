<!-- INVARIANT: examples are single-line HTML comments so a fresh template parses to total=0 (MEMORY_EMPTY). Do NOT un-comment or split across lines. t100 guards this. -->
> This file is kept up to date automatically while the stage runs. Add observations at the review step, not by editing here directly.

## Interpretations
<!-- example: 2026-05-29T10:14:32Z — chose REST over GraphQL; the consuming team only needs CRUD, revisit if subscriptions land -->
- 2026-12-10T01:27:00Z — [unit u2-coding-agent-guardrails] Modified the outputs of 2026-11-21 at the owner's choice. u2 is a library unit, so cicd-pipeline.md and traceability.json are its whole infrastructure design, as before; no questions were needed, because every open point had one answer that meets the requirements.
- 2026-12-10T01:27:00Z — [unit u2-coding-agent-guardrails] The traceability check again finds no NFRx.y IDs; the 34 REQ-NNN.n IDs of the NFR requirements are listed and mapped by hand, as in NFR Design.

## Deviations
<!-- example: 2026-05-29T10:14:32Z — skipped the optional caching layer the stage prose suggested; the dataset is small enough that it adds risk -->
- 2026-12-10T01:27:00Z — [unit u2-coding-agent-guardrails] u1's check_plan.py role-scope rule (REQ-102.1) would refuse the agent's subscription-wide read assignment that REQ-013.2 asks for. The design adds one exception in that rule's own code, bound to the one address, the custom read-only role and a User principal; the alternative, assigning outside Terraform, would lose the plan review REQ-013 requires.
- 2026-12-10T01:27:00Z — [unit u2-coding-agent-guardrails] The machine user's setup moved ahead of the settings wiring (rollout steps 9 and 10), because the launch script reads the agent's token from the Keychain and the new guard checks it from the first session.
- 2026-12-10T01:27:00Z — [unit u2-coding-agent-guardrails] guardrail-gate.yml also takes workflow_dispatch for read-only-role and report-drift, so a repair is confirmed and the drift issue closed at once rather than the next day.
- 2026-12-10T01:33:50Z — [unit u2-coding-agent-guardrails] Review fix (Major): the review job no longer checks out the PR head. Its workspace is main's copy, the PR reaches the reviewer only as a diff file, and project settings are not loaded, so a PR's hooks, MCP servers or prompt never run beside the Azure token. The PR that adds the workflow therefore finds no prompt, and step 8's test moves to the next PR plus a throwaway PR with a planted hook.
- 2026-12-10T01:33:50Z — [unit u2-coding-agent-guardrails] Review fix: the ruleset's one approval must come from a code owner, and .github/CODEOWNERS names the owner, so an approval given with the machine user's token never counts; the CODEOWNERS file is the machine user's first PR (step 11), which also tests the staging flow. This tightens decision Q6 without changing who approves, so the owner was not asked first.
- 2026-12-10T01:33:50Z — [unit u2-coding-agent-guardrails] Review fixes (Minor): the role check reads eligible directory roles with RoleManagement.Read.Directory and treats only Graph's licence error as "no PIM"; step 5 removes the root elevation and reads it back, with a rollback row; section 5 gives a cost estimate (about $0.25 a run, $20 to $40 a month, at most about $145).

## Tradeoffs
<!-- example: 2026-05-29T10:14:32Z — picked TDD over BDD this run; the team is unit-first and the domain is well-understood -->
- 2026-12-10T01:27:00Z — [unit u2-coding-agent-guardrails] The role's not_actions list the key and credential actions even though */read does not grant them: redundant today, but the role then names in one place what it must never hold, and read-only-role has a concrete list to compare with secretReads.
- 2026-12-10T01:27:00Z — [unit u2-coding-agent-guardrails] The Application Insights connection string stays readable under */read: it is an ingestion address, and for appi-sre-demo, with local authentication on, it lets the holder send telemetry, not read it.

## Open questions
<!-- example: 2026-05-29T10:14:32Z — confirm the retention window with compliance before the next stage hardens the schema -->
- 2026-12-10T01:27:00Z — [unit u2-coding-agent-guardrails] Whether the subscription sits directly under the tenant's root management group, which would need a one-time elevation for the role-check identity's read role; the bootstrap script reads it and says.
- 2026-12-10T01:27:00Z — [unit u2-coding-agent-guardrails] The exact names of the Azure operations in the not_actions table are confirmed with az provider operation show, signed in as the agent's user, in Code Generation.
- 2026-12-10T01:33:50Z — [unit u2-coding-agent-guardrails] Code Generation confirms, at the pinned versions, the action's option for not loading project settings, the Graph permission list for eligible-role reads, and the licence error's code.
