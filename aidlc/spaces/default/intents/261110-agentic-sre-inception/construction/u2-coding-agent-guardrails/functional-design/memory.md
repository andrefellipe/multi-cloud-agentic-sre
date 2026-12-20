<!-- INVARIANT: examples are single-line HTML comments so a fresh template parses to total=0 (MEMORY_EMPTY). Do NOT un-comment or split across lines. t100 guards this. -->
> This file is kept up to date automatically while the stage runs. Add observations at the review step, not by editing here directly.

## Interpretations
<!-- example: 2026-05-29T10:14:32Z — chose REST over GraphQL; the consuming team only needs CRUD, revisit if subscriptions land -->
- 2026-12-10T00:19:14Z — [unit u2-coding-agent-guardrails] The existing design (written about 2026-11-20, committed unchanged in #38) is modified rather than redone, at the owner's choice; Q1 to Q7 stand. What changes is the cloud side: the revised requirements make the Azure CLI the agent's cloud CLI (REQ-011 to REQ-014, US1.4), add the CI review action on Foundry (REQ-074, US4.10), and move CI's cloud access to Entra OIDC (REQ-152). The old rule that blocked the Azure CLI outright (BR3.8) no longer holds.
- 2026-12-10T00:19:14Z — [unit u2-coding-agent-guardrails] Today's shell does not meet REQ-014: AZURE_CONFIG_DIR is unset, so the agent's Azure CLI uses the owner's default folder and login, and the old AWS read-only profile is still exported. The design keeps that as the starting point the launch command (W9) replaces.
- 2026-12-10T00:19:14Z — [unit u2-coding-agent-guardrails] The u1 unit note says the review action's federated credential and Foundry role are declared in u1's Terraform; they are not in `infra/azure/` today. The design names them as something u2's code plan adds, since u1 is closed.

- 2026-12-10T00:33:33Z — [unit u2-coding-agent-guardrails] Q2 was answered for AWS; the design applies the same answer to Azure (another Azure CLI folder, az login and the AZURE_ and ARM_ credential variables are blocked), since the question was about any admin sign-in reachable from the agent's shell.
- 2026-12-10T00:33:33Z — [unit u2-coding-agent-guardrails] REQ-073's "agent's GitHub App" is the runtime SRE agent's App (u6), as AC4.4.4 shows, not the coding agent; the review action lists it in its allowed bots when u6 creates it. AC4.4.1 to AC4.4.3 reached this unit only through REQ-073 and are marked N/A (US4.4 is U6's story).
- 2026-12-10T00:33:33Z — [unit u2-coding-agent-guardrails] The Claude review action's v1 action.yml has a use_foundry input with OIDC, so REQ-074's main path (no stored secret) is available and the fallback of AC4.10.2 is not expected.

## Deviations
<!-- example: 2026-05-29T10:14:32Z — skipped the optional caching layer the stage prose suggested; the dataset is small enough that it adds risk -->
- 2026-12-10T00:33:33Z — [unit u2-coding-agent-guardrails] Rule IDs were kept stable rather than renumbered: BR3.8 changes meaning from "the Azure CLI is blocked" to the Azure read model, BR3.6 (AWS reads) becomes dormant until Phase 5, and new rules take new IDs (BR1.5, BR3.9, BR6.11, BR6.12, BR8.2). The CI check iam-simulation is renamed read-only-role.
- 2026-12-10T00:38:57Z — [unit u2-coding-agent-guardrails] Fixed the four review points after the advisory review (READY): BR7.4 and W12 land protected-path and workflow changes through the machine user's PR, which you complete and approve, and the ruleset sets no last-push rule; read-only-role gets its own role-check identity in a guardrail-checks environment limited to main, because terraform-plan waits for your approval and runs PR code; BR3.8 and BR6.8 share one reviewed list of secret reads (secretReads) with wider word patterns; BR6.8 now also checks inherited and resource-group scopes, group membership and Entra directory roles.
- 2026-12-10T00:33:33Z — [unit u2-coding-agent-guardrails] Added BR8.2 (shell startup files) beyond the earlier design: Claude Code's shell reads the startup files after the launch command, so a selector there (or one the agent appends) would make the guard's verdict describe a sign-in the commands do not use. The earlier AWS design had the same gap.

## Tradeoffs
<!-- example: 2026-05-29T10:14:32Z — picked TDD over BDD this run; the team is unit-first and the domain is well-understood -->
- 2026-12-10T00:33:33Z — [unit u2-coding-agent-guardrails] The agent's read-only role has no data actions (REQ-013), so `terraform plan` from the agent's shell cannot read the remote state; plans for PRs come from CI's terraform-plan job. Accepted, because state can hold secrets.
- 2026-12-10T00:33:33Z — [unit u2-coding-agent-guardrails] An identity verdict of other or none returns to unchecked when the agent's Azure CLI folder changes, so your later sign-in lifts the block without a restart. Only you can change that folder, so this was preferred to a strict reading of AC1.4.2; left as open question 1 in functional-spec.md.

## Open questions
<!-- example: 2026-05-29T10:14:32Z — confirm the retention window with compliance before the next stage hardens the schema -->
- 2026-12-10T00:33:33Z — [unit u2-coding-agent-guardrails] Contract C11 still lists the old checks; it should gain read-only-role, oidc-only and pinning as checks, and note the advisory review action (functional-spec.md, open question 2).
