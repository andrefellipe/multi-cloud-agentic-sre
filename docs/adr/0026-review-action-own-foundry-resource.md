# ADR-0026: The review action calls Claude on a Foundry resource of its own

- Status: Proposed
- Date: 2026-12-10
- Requirements: REQ-074, REQ-074.1; SD-16

## Context

The review action (ADR-0025, point 4) signs in through GitHub OIDC as its own Entra identity, `sre-lab-ci-claude-review`, and calls Claude on Microsoft Foundry. REQ-074.1 says that identity may only call the Claude deployments.

Its role is Cognitive Services User, the built-in role that ADR-0025 and SD-16 chose for calling Claude with an Entra token rather than a key. The role carries every `Microsoft.CognitiveServices/*` data action on the resource it is assigned at, not only the model calls. So, as SD-16 of u2's security design says, "only the Claude deployments" holds only while that resource holds nothing else.

The lab's Foundry resource, `aif-sre-lab-<suffix>` (`infra/azure/permanent/foundry.tf`), holds more than that:
- the three Claude deployments the session uses;
- the project `sre-lab-proj`;
- u1's hosted agent, `sre-skeleton`, in that project.

Cognitive Services User there would reach the project and the hosted agent too. The first build of u2's PR 4 assigned the role on that shared resource, as SD-16 and ADR-0025 described. Its runbook then read the resource back before the script ran, and that read-back would have stopped rollout step 5 at `projects=1` until you decided on something narrower. You decided on 2026-12-10: the review gets a Foundry resource of its own.

## Decision

1. **The permanent layer holds a second Foundry resource, for the review only:** `aif-sre-review-<suffix>`, in `rg-sre-lab` (`infra/azure/permanent/foundry_review.tf`).
   - `AIServices`, `S0`, with key authentication off (BR10.1).
   - Public network access on, because GitHub-hosted runners call it.
   - No project. Project management stays on, as on the lab's resource, where the model test proved Claude.
   - One deployment, `claude-sonnet-5-5`, with the same model settings as the lab's: version 2, never upgraded by Azure, the same model provider data.
   - Data Zone Standard with capacity 40, which fits the subscription's Data Zone quota as of 2026-12-10.
2. **The review identity's one role is Cognitive Services User on that resource, and nowhere else.**
   - `infra/azure/bootstrap.sh` gives it, as it creates the identity, outside Terraform (SD-17). It finds the resource by its exact name.
   - It refuses any scope but that resource, and never names the lab's shared resource. Its tests hold both resources in their fakes and check that the shared one is never named.
   - It stores the review resource's name as the `claude-review` environment's `ANTHROPIC_FOUNDRY_RESOURCE`.
3. **No role assignment for it in Terraform.** The identity does not exist in Terraform, and `tools/ci/check_plan.py`'s `role-scope` rule is untouched.
4. **The u2 runbook reads the resource back before the role is given** (rollout step 5).
   - It plans and applies the permanent layer, then reads what the review resource holds.
   - It goes on only on `deployments=claude-sonnet-5-5 projects=0 connections=0`.
   - After the script runs, it reads back that the review identity holds that one role, and none on the shared resource.
5. **This amends ADR-0025**, point 4 and its security implication on the review identity's reach. The role now sits on the review's own resource, not the lab's.

**REQ-074.1's wording.** Its verification text says the identity "holds one role at the Foundry project". SD-16 and the code-generation plan say the resource. The review's resource has no project, so the role sits at that resource. This record reads REQ-074.1's "Foundry project" as the review's Foundry resource. A later requirements update can bring the two texts into line.

## Options considered

- **Share the lab's Foundry resource, with Cognitive Services User there.** This was Claude's earlier design, in SD-16, in ADR-0025 and in the first build of PR 4. Rejected: the role would reach the project `sre-lab-proj` and the hosted agent, so REQ-074.1's "only the Claude deployments" would not hold. A PR's text steering the review could then reach more than a model call.
- **A custom role with only the model-call data action, on the shared resource.** Rejected for now. Azure documents no specific data action for Claude's Messages API on Foundry, so finding the right one would take trial runs against the live resource. A wrong guess either breaks every review or opens more than intended, and the guess could not be checked in a plan.

## Consequences

- **No idle cost.** The resource and its deployment have no charge of their own; Claude bills per token, as on the lab's resource.
- **The review's spend is visible on its own resource** in Cost Management, apart from the agent's. That helps the two-week cost check in the u2 runbook.
- **Shared quota.** The deployment's capacity comes out of the subscription's Data Zone quota, which the lab's Claude deployments also draw on. It fits as of 2026-12-10. A later rise in any of these deployments' capacity must leave room for the others.
- **One more resource to apply.** Rollout step 5 now starts with a plan and apply of the permanent layer, expected to add the resource and its deployment. On a first setup from zero, `bootstrap.sh` ends by asking for the permanent layer before the review identity gets its role, so you run it again after the apply (`docs/runbooks/azure-lab.md`).
- **Project management stays on, with no project.** Claude has been proven only on a resource with project management on (the lab's model test, `tools/spikes/azure-model-test`), so the review's resource keeps that setting. It creates no project, so it still holds the one deployment and nothing else, and the runbook's read-back checks `projects=0`.
- **Security implications.**
  - The review identity reaches only the review resource. That resource holds one Claude deployment, no project, no connection, and no key that works.
  - A PR's text that steers the review can at most produce a misleading comment, and spend tokens on that one deployment.
  - The lab's resource, its project and the hosted agent are out of the review identity's reach.
- **To watch.**
  - What the review resource holds. Anything added there is within the review identity's reach, so it stays at one deployment.
  - REQ-074.1's wording, until it names the resource.

## AI involvement

Claude's design shared the lab's Foundry resource with the review identity, under Cognitive Services User (SD-16, ADR-0025), and its first build of PR 4 did so. Building that, Claude found that the shared resource also holds the hosted agent's project, so the runbook's read-back would stop the rollout. You chose a Foundry resource of the review's own on 2026-12-10, over sharing the resource and over a custom role. Claude drafted this record, `foundry_review.tf`, the script's change and the runbook's steps from that decision, with the deployment's size and the quota note as you gave them. Whether it is accepted is your call at review.
