# NFR Design questions: u2-coding-agent-guardrails

This design reworks the NFR design of 2026-11-21 for Azure (ADR-0013). It asks only about what the move left open. Sources:
- the security requirements in `construction/u2-coding-agent-guardrails/nfr-requirements/security-requirements.md`, REQ-013.1 in particular: the agent's read-only role is checked on every PR and daily;
- the functional design in `construction/u2-coding-agent-guardrails/functional-design/functional-spec.md` (W7) and `rules.md` (BR6.8), which say only that "the daily run's failure is reported the same way" as a PR's;
- the repository on 2026-12-10: no workflow runs on a schedule or writes issues today. The lab's Slack webhook sits in the lab's Key Vault, for the alert notifier.

These are already settled, so they are not asked again:
- the guard's runtime, time budget and the review action's caps (NFR Requirements Q1 to Q3);
- the CI identities and their environments (functional design Q8 to Q10);
- failing closed on any guard failure, and no ID or personal value in any check's output.

## Q1. [Operations] How should a failing daily role check reach you?

On a PR, a failing `read-only-role` check blocks the merge, and you see it on the PR. The daily run has no PR, so a failure there shows only on the Actions page. GitHub emails a scheduled run's failure to whoever last changed the schedule line. After a squash merge, that is the PR's author, which may be the agent's machine user. The daily run exists to catch a role or assignment changed outside a PR, for example in the portal.

A. The daily run opens one GitHub issue when it fails, or comments on the issue that is already open, and closes it when a later run passes. The issue carries the plain findings and never an ID. Only that step gets permission to write issues. You get GitHub's usual notification for a new issue. (Recommended)
B. Rely on GitHub's failure email and the next PR's check. Nothing new to build, but the email may go to the machine user, so you might only learn of the drift at the next PR.
C. Post to the lab's Slack channel. The workflow would need the webhook as a GitHub secret, the first secret CI would hold.
X. Other (please specify)

[Answer]: A
