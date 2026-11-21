# ADR-0012: Call Claude through the Anthropic API instead of Bedrock

- Status: Accepted
- Date: 2026-11-21
- Requirements: REQ-103, REQ-104, REQ-106, REQ-132; assumption A3; the stack constraint
- Supersedes: ADR-0009

## Context

ADR-0009 chose to wait for AWS to lift the account's Bedrock block. That wait is over:

- **AWS declined.** On 2026-11-21 AWS Support declined Bedrock model access for the account and resolved the case. It gave three reasons: the Region, the payment history and the account's usage. It said only that access "is subject to change automatically as time passes", with no date. Every Bedrock model still fails with Error 002.
- **The AWS-hosted alternative is blocked too.** Claude Platform on AWS is Anthropic's API sold through AWS, with IAM access and AWS billing. Its sign-up failed the same day with "AWS account registration is incomplete or revoked."
- **Other clouds are doubtful.** Claude on Microsoft Foundry may not be open to an individual subscription like yours. Claude on Google Vertex AI is widely reported to give new projects zero quota. Either one adds a third vendor.
- **Your Claude plan already pays for API use.** You hold a Claude Ultra plan. Since October 2026, Max, Ultra and Team plans include monthly credits for the Claude API, and Ultra's are $200 a month. They go to one Claude Console organization linked to the plan. They pay for API calls made with that organization's keys, but not for Claude Code or for Claude on Bedrock, Vertex AI or Foundry. Unused credits expire each month. When they run out, calls stop, unless the organization has bought credits.
- **What the wait blocks.**
  - u1's agent session fails at its first step, so steps 5 and 6 of the skeleton's verification are still owed (ADR-0010).
  - Every Phase 2 agent needs a model.
  - The Phase 1 gate is on 2026-12-13.
- **The runtime can already reach the internet.** It runs with `network_mode = "PUBLIC"`.

## Decision

The agents call Claude through the Anthropic API, with an API key. You decided this on 2026-11-21.

- **Model client.** Strands' `AnthropicModel` takes the place of `BedrockModel`. A provider setting in configuration, beside the model IDs, picks between them (REQ-106). If AWS ever lifts the block, Bedrock can return with a configuration change and no code change.
- **Models.** The same three tiers: Haiku 4.5 for the small tier, Sonnet 4.6 for the large tier, and Opus 4.6 for the Reviewer. They are named by their Anthropic API IDs, which the u1 change checks against the API's model list.
- **Key.**
  - There is one API key, from the Console organization linked to your Ultra plan.
  - It is held in AWS Secrets Manager as `sre-lab/anthropic-api-key`. You create it from your admin terminal, outside Terraform, as you did the Slack webhook.
  - The agent runtime's role may read that one secret and nothing else.
  - The key never appears in code, configuration, CI variables or logs (REQ-103).
- **Spend.** The organization holds no bought credits and no automatic top-up. So the $200 of monthly credits is a hard cap: when it runs out, model calls fail and sessions end with `session_error`, as they would for any model failure, until the next month's credits arrive.
- **Unchanged.**
  - AgentCore Runtime, Gateway, Policy, Identity and Observability.
  - The token budget (REQ-101) and the traces of every model call (REQ-104).
  - The cost per incident (REQ-132), at Anthropic's list prices, which `docs/plan.md` already uses.
- **Records.** This ADR records the change to the requirements' stack constraint and to assumption A3, which now read "Claude through the Anthropic API". AI-DLC carries it as a deviation in u1's reopened code generation. The lines of `docs/plan.md` that name Claude on Bedrock change in a later docs PR.

## Options considered

- **A. The Anthropic API, directly.** Chosen.
  - It changes only the model call, and it can start at once.
  - Your plan's credits cover the expected use: tens of dollars a month in Phases 2 and 3, and up to the plan's $100 to $250 for agent runs in later phases.
  - Against it: model traffic leaves AWS, there is one more secret to rotate, and the project can no longer claim to run Claude on Bedrock.
- **B. Keep waiting for Bedrock.** Rejected. AWS has declined and closed the case, gives no date, and the Phase 1 gate is three weeks away.
- **C. Claude Platform on AWS.** Preferred on paper, for its IAM access and AWS billing, but blocked: the sign-up failed on the account's registration. It can be tried again if that clears.
- **D. Claude on Microsoft Foundry or Google Vertex AI.** Rejected. Eligibility and quota are in doubt, it adds a third vendor, and it faces the same payment-history gate.
- **E. A new AWS account.** Rejected. AWS cited payment history, which a new account would lack too.

## Consequences

- **u1 gets its model call back.** The change to u1's session code, its configuration and its role goes through AI-DLC. Then the owed steps 5 and 6 of ADR-0010 run on a rebuilt lab.
- **What the project gives up:**
  - model calls staying inside AWS: prompts, including the cluster data the agents read, go to Anthropic over the internet;
  - IAM as the only credential for the model: an API key now needs storing and rotating;
  - one bill: the model is billed by Anthropic, against your plan's credits;
  - the claim of a stack running Claude on Bedrock.
- **Later phases need substitutes for the parts built on Bedrock.** Every gate stays reachable.
  - **Phase 3.** The Claude Code GitHub Action reviews PRs with a subscription token from `claude setup-token`, kept as a GitHub secret. It does not reach Bedrock through OIDC. The Action counts as Claude Code use, so it draws on your plan's limits, not on the API credits.
  - **Phase 4.** AgentCore Evaluations' code evaluators stay. The LLM judge runs in the replay harness and calls Claude through the API.
  - **Phase 6, knowledge base.** It becomes S3 Vectors used directly, with embeddings from a provider other than Bedrock.
  - **Phase 6, memory.** AgentCore Memory keeps its short-term memory, and the Scribe writes the episodes itself.
  - **Phase 6, prompt injection.** A separate injection classifier replaces Bedrock Guardrails' prompt-attack filter. The other ASI01 controls stay as they are.
  - **Untested parts.** AgentCore Evaluations' built-in judges and AgentCore Memory's long-term strategies may or may not hit the block. One test call each settles it when those phases start.
- **To watch.**
  - The month's credit use against $200.
  - The API's rate limits for a new organization, once Phase 4's evaluation runs start.
- **Business Support can go.** It was added to speed up the Bedrock case and adds a monthly charge outside ADR-0005's cost envelope. Moving back to Basic Support is your choice.

## AI involvement

Claude looked into the options after AWS declined: Claude Platform on AWS, Microsoft Foundry, Vertex AI and the Anthropic API. It checked which requirements and phases depend on Bedrock, and read the Claude help pages on the plans' API credits. It recommended the Anthropic API. You chose it on 2026-11-21, after asking which requirements would be lost and what it would cost. Claude wrote this record.
