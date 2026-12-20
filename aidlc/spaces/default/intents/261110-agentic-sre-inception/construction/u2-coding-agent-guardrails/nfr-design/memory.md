<!-- INVARIANT: examples are single-line HTML comments so a fresh template parses to total=0 (MEMORY_EMPTY). Do NOT un-comment or split across lines. t100 guards this. -->
> This file is kept up to date automatically while the stage runs. Add observations at the review step, not by editing here directly.

## Interpretations
<!-- example: 2026-05-29T10:14:32Z — chose REST over GraphQL; the consuming team only needs CRUD, revisit if subscriptions land -->
- 2026-12-10T01:15:34Z — [unit u2-coding-agent-guardrails] Modified the outputs of 2026-11-21 at the owner's choice. The guard's parser, policy, hook wiring, audit log and verdict store stand; the identity checks, the cloud CLI model, the CI identities and the review action were reworked for Azure. u2 is a library unit, so only security-design, logical-components and traceability apply, as before.
- 2026-12-10T01:15:34Z — [unit u2-coding-agent-guardrails] The functional design left the daily role check's failure report vague ("reported the same way"); Q1 settled it as one GitHub issue, opened, commented or closed by a report-drift job that holds only issue writes.
- 2026-12-10T01:15:34Z — [unit u2-coding-agent-guardrails] The machine user's GitHub login moves from a variable the launch script exported into the local identity file, beside the Azure IDs, so the guard's own environment needs only AZURE_CONFIG_DIR and GH_TOKEN.

## Deviations
<!-- example: 2026-05-29T10:14:32Z — skipped the optional caching layer the stage prose suggested; the dataset is small enough that it adds risk -->
- 2026-12-10T01:15:34Z — [unit u2-coding-agent-guardrails] SD-17 refines REQ-013.3: Graph's Directory.Read.All replaces GroupMember.Read.All and RoleManagement.Read.Directory, because Microsoft Learn (read 2026-12-10) says an app needs Directory.Read.All to list a user's memberships; and the read scope starts at the subscription, moving to the management group only if Infrastructure Design's test shows it must.
- 2026-12-10T01:15:34Z — [unit u2-coding-agent-guardrails] Added beyond the requirements: az --debug is blocked, az rest takes only a short list of flags, the guard's own environment is checked for stray selectors, and guardrail-paths fails while the staging folder of W12 is still in a PR.

- 2026-12-10T01:15:34Z — [unit u2-coding-agent-guardrails] The traceability check reports that the NFR requirements hold no NFRx.y IDs. The project numbers them REQ-NNN.n, as the team rules require, so traceability.json lists those 34 IDs by hand and maps each; u1's NFR design met the same finding on 2026-11-11.

- 2026-12-10T01:15:34Z — [unit u2-coding-agent-guardrails] After the advisory review (READY, 2 Major and 4 Minor), fixed all six points:
  - SD-11 now names the repairs a PR cannot make: live drift is fixed from your terminal (terraform apply from main, or removing the extra grant); a broken check on main is lifted from the ruleset for one merge, as W10 does. The logical-components table gained both rows.
  - The refinement of REQ-013.3 above is withdrawn. A second Microsoft Learn read showed GroupMember.Read.All lists groups and members and RoleManagement.Read.Directory lists directory and eligible roles, so the design now follows REQ-013.3 as written: the management-group read role, those two permissions, a scope-by-scope listing, and planted violations before the check becomes required.
  - SD-15 no longer reuses the az account show timing for the token read; Code Generation measures it.
  - SD-7 says the object ID binds the check, so a wrong type rule can only over-block.
  - SD-16 states what Cognitive Services User really grants, and what keeps other workflows out of claude-review.
  - SD-11 covers GitHub disabling the schedule after 60 days, and the public visibility of the drift issue.

## Tradeoffs
<!-- example: 2026-05-29T10:14:32Z — picked TDD over BDD this run; the team is unit-first and the domain is well-understood -->
- 2026-12-10T01:15:34Z — [unit u2-coding-agent-guardrails] The review identity takes Cognitive Services User, as the hosted agent does, rather than a custom role with only the MaaS data action: it is the role proven in the gateway spike, and its key listing opens nothing while key authentication is off. The narrower role stays the open question of hosted_agent.tf.
- 2026-12-10T01:15:34Z — [unit u2-coding-agent-guardrails] The role check reads the role's Terraform file with a narrow parser that accepts only literal lists, instead of running terraform in the privileged job, so no PR code or provider runs there; any other shape fails the check.

## Open questions
<!-- example: 2026-05-29T10:14:32Z — confirm the retention window with compliance before the next stage hardens the schema -->
- 2026-12-10T01:15:34Z — [unit u2-coding-agent-guardrails] Does an assignedTo listing at the subscription show assignments at the management group above, with read only at the subscription? Microsoft Learn does not say; Infrastructure Design tests it with a temporary assignment.
