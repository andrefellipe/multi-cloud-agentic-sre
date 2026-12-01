# ADR-0009: Wait for AWS to lift the Bedrock block, with no Anthropic API fallback for now

- Status: Superseded by ADR-0013
- Date: 2026-11-17
- Requirements: REQ-034, REQ-104, REQ-106; assumption A3

## Context

Since 2026-11-13, every model call from the project's account fails with `ValidationException: Error 002: Access to Bedrock models is not allowed for this account`.

- **What was tried.** Converse calls in `us-east-1` with an administrator role:
  - on 2026-11-13, to the plan's three models, `us.anthropic.claude-haiku-4-5-20251001-v1:0`, `us.anthropic.claude-sonnet-4-6` and `us.anthropic.claude-opus-4-6-v1`;
  - on 2026-11-16, to Amazon Nova Micro, `us.amazon.nova-micro-v1:0`;
  - on 2026-11-17, to Haiku 4.5 again, with the request IDs sent to AWS Support.

  Every call failed the same way. The block covers every Bedrock model, not only Anthropic's.
- **What was ruled out.** IAM (the caller has `AdministratorAccess`); organization policies (the account is its organization's management account, which SCPs and RCPs don't affect); Anthropic's use-case form (submitted); the model agreement (Haiku 4.5 shows it authorized); quotas.
- **Who can lift it.** AWS's error reference does not list Error 002. Reports on re:Post describe it as an account-level flag that only AWS Support lifts. A support case is open; on 2026-11-16 the account moved to Business Support to speed it up, and on 2026-11-17 Support asked for the models, the Region and the failing calls, which you sent.
- **What it blocks.** u1's agent session runs on Haiku 4.5 through Bedrock. Until the block lifts, every session ends `session_error` at its first step, so steps 5 and 6 of the skeleton's verification (`tools/skeleton/verify.py`) fail, and the skeleton cannot be signed off. Everything else in u1 can be checked meanwhile. The Phase 1 gate is on 2026-12-13, the Phase 2 gate on 2026-12-23. Assumption A3, that the three models stay available to the account, does not hold today.

## Decision

Wait for AWS Support, and keep the whole planned Bedrock suite. You decided this on 2026-11-16.

- The session keeps Strands' `BedrockModel` and the model IDs in `docs/plan.md`.
- Meanwhile, everything that does not call a model goes ahead: the lab rebuild that proves the one-apply build and the read server's start order (#29, #30), the read through the Gateway, the verification steps that need no model, and the work that needs no lab.
- **Check-in on about 2026-11-27.** If the block still holds then, the options below are weighed again. A rebuild plus the skeleton's verification takes about a day, so that date still leaves room before the Phase 1 gate.

## Options considered

- **A. Call Claude through the Anthropic API directly, as a temporary fallback.** Claude suggested this as the fallback to adopt if the block outlasted about 2026-11-27. Declined for now. Only the model call would change: Strands' `AnthropicModel` in place of `BedrockModel`, an API key held in AgentCore Identity or Secrets Manager (REQ-103), and outbound calls from the runtime, which already runs with `network_mode = "PUBLIC"`. AgentCore Runtime, Gateway, Identity and Observability would all stay. But the later phases lean on Bedrock beyond the model call, and each of these would need its own replacement or wait anyway:
  - Bedrock Guardrails (the prompt-attack filter, ASI01);
  - AgentCore Evaluations' built-in judges, which call Bedrock models;
  - AgentCore Memory's long-term strategies, which extract with a Bedrock model;
  - the Knowledge Base's embeddings;
  - the Claude Code GitHub Action in CI, planned on Bedrock through OIDC.

  It would also add a second vendor account, key and bill, and a second path to remove afterwards.
- **B. A new member account for model calls.** Not chosen. If the flag stems from the account's billing history, which is short (its first invoice is due on about 2026-12-01), a new account in the same organization would likely meet the same block, and cross-account calls add roles and trust to every component that calls a model.
- **C. Non-Anthropic models on Bedrock.** Ruled out: Nova Micro fails with the same error.
- **D. Wait for AWS Support.** Chosen. It keeps the design as planned and costs nothing in rework. Its risk is time, which the check-in date bounds.

## Consequences

- No model-dependent work can be proven until the block lifts: the skeleton's sign-off waits, and so does every Phase 2 agent.
- The build goes on without a model: the session's tests use a stub model, and the lab can be rebuilt and checked up to the model call.
- When the block lifts: rerun the model test (each profile's availability, then a 10-token Converse call), then step 17 of `docs/runbooks/phase-1-skeleton.md`. The first call to Sonnet 4.6 or Opus 4.6 may answer that the subscription is still being processed for up to 15 minutes.
- Business Support adds a monthly charge outside the cost envelope of ADR-0005. Moving back to Basic Support after the case closes is your choice.
- `docs/plan.md` says the models were available to the account on 2026-11-10; only their listing was checked then, not a call. That line is to be corrected in a later docs change.
- Model IDs come from configuration (REQ-106), so if option A is chosen later, the change is confined to the session's model setup, its configuration and the credential it reads.

## AI involvement

Claude ran and interpreted the read-only checks, drafted the support case and the answers to Support's questions, laid out options A to D with what option A would change, and recommended A as a fallback by about 2026-11-27. You declined A and chose to wait for AWS Support and keep the planned Bedrock suite (2026-11-16). Claude wrote this record of that decision.
