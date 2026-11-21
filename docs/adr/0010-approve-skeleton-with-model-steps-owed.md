# ADR-0010: Approve the walking skeleton with its two model steps owed, and start B2

- Status: Accepted
- Date: 2026-11-20
- Requirements: REQ-034, REQ-104, REQ-106 (AC3.1.2); assumption A3

## Context

ADR-0009 decided to wait for AWS Support to lift the account's Bedrock block (`Error 002`), with no Anthropic API fallback for now, and to check in around 2026-11-27. On 2026-11-20 the case is still with AWS's program support team, and there is no answer yet.

Everything in the skeleton that needs no model has been proven on the live lab. On 2026-11-18 the rebuilt lab passed these steps of `tools/skeleton/verify.py` (step 17 of `docs/runbooks/phase-1-skeleton.md`):

- step 3 (AC2.6.1): the incident was recorded 12.1 s after the alert fired (limit 60 s);
- step 4 (AC3.1.1): the session started 20.0 s after the alert fired (limit 120 s);
- step 7 (AC3.1.3): all 36 access reviews answered as expected, and the Gateway refused a tool outside its catalogue and logged the refusal.

The other checks at the end of PR 4 passed as well:

- REQ-013.1: the coding agent's profile is refused the agent's token;
- REQ-110.2: the Gateway's call log is kept for 30 days;
- REQ-111.1: an unsigned call gets `401`;
- no session start and no dead letter was left waiting.

Steps 5 (AC3.1.2) and 6 failed only because the session's first model call returns `Error 002`.

AI-DLC checks the skeleton checkpoint with the recorded verification command, the local suite: lint, type check, 199 tests with the coverage floor, requirement citations, pin checks and the Terraform tests. It passed on 2026-11-20. The team's walking-skeleton practice (`team.md`) adds that you sign the skeleton off only after it is verified for real, before later features are built on it. AI-DLC starts the next unit only after the skeleton checkpoint is approved.

ADR-0009 judged its check-in date safe because a rebuild and the skeleton's verification take about a day. That reasoning missed something. The Phase 1 gate on 2026-12-13 needs B2 (u2, the coding agent's guardrails) and B3 (u3, lab operations) as well as B1, and both wait behind the skeleton approval. Every day the block lasts comes out of their time.

## Decision

Approve u1's skeleton checkpoint now, with steps 5 and 6 of the live verification recorded as owed, and start B2. You decided this on 2026-11-20.

- The approval records that the slice is proven live except for the model call.
- The day Bedrock works, rebuild the lab and run step 17 until it passes 5 of 5. That run comes before B3's end-to-end demo and before any unit that calls a model.
- If that run finds a fault in the model path, it is fixed then, as a u1 fix in its own PR.
- The rest of ADR-0009 stands: no fallback for now, and the check-in around 2026-11-27.

## Options considered

- **A. Approve now with steps 5 and 6 owed, and start B2.** Chosen. B2 needs no model and no lab. It covers Claude Code's guard over shell, file-edit and MCP calls, the required checks and the read-only identity, so nothing in it depends on the model call.
- **B. Wait for the live 5 of 5 before approving.** Not chosen. It follows the practice to the letter, but B2 and B3 lose a day for every day of the block, and nobody knows when the block will end.
- **C. Turn Construction checkpoints off, or build stage by stage.** Not chosen. Turning checkpoints off would also drop the approval for every later unit. With the skeleton on, building stage by stage still finishes the first unit before any other.
- **D. Build B2 outside the AI-DLC workflow.** Not chosen. CLAUDE.md requires the work to go through `/aidlc` and its approvals.

## Consequences

- B2 starts at once, and B3 can follow it, so the Phase 1 gate keeps the time for both.
- The skeleton's sign-off is complete only after the live 5 of 5. Until then, B3's end-to-end demo and every unit that calls a model, from B4 on, wait for it.
- Risk: a fault in the model path, such as the inference profile's permissions, the tool call through Strands or the model's configuration, shows up later than planned. Its reach is small: B2 does not touch the agent session, and the session's code is tested with a stub model.
- Security: no change. No access is widened, and B2 strengthens the coding agent's controls.
- This replaces ADR-0009's consequence that the skeleton's sign-off waits for Bedrock.

## AI involvement

Claude noticed that ADR-0009's reasoning left out B2 and B3, and found that AI-DLC holds u2 behind the skeleton approval. It proposed approving the skeleton now with steps 5 and 6 owed, and wrote this record. You accepted the proposal on 2026-11-20.
