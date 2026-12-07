# ADR-0018: Harden the repository before PR 4, and remove the AWS build early

- Status: Accepted; point 4 amended by ADR-0019 (only the AWS infrastructure and spikes are removed before PR 4; the AWS agent code leaves as each part is ported)
- Date: 2026-12-03
- Requirements: n/a

## Context

Before PR 3 of the Azure rebuild was opened, I asked for a full review of the repository against the bar of a world-class one. Three independent reviewers read the code, the infrastructure and CI, and the documentation; Claude checked their main claims and added its own view of how we have been working.

The engineering held up. What did not:

- There is no licence, so the code the README calls open cannot be reused.
- The command guard hook is easy to get past: the project's own `tools/tf.sh lab apply`, and any command with a flag before its verb, are not matched. `CLAUDE.md` says the hook enforces the safety rules.
- Required checks prove less than they appear to. CI plans with placeholder values, the script behind the `pr-evidence` check is excluded from formatting, type checks and coverage, and one workflow is not pinned.
- About half the prose still describes the AWS system, and nothing tells a reader how to rebuild the Azure lab.
- Nothing but me stops the lab's hourly spend.
- About 40 pins are kept up to date by hand.
- The Rancher host's first-boot script is 433 lines with no test and no lint.
- The tree carries two systems. The AWS build slows CI, mixes into the coverage figure and confuses readers, and the plan removes it only in PR 6.
- The committed audit trail carries machine details: a LAN address in its file name, home-folder paths in recorded commands, and session IDs. No e-mail address, domain, or account, subscription or tenant ID was found.

## Decision

1. PR 3 goes ahead unchanged. None of the findings is in its diff, and it fixes one of them: `platform/` had no Azure path while Fleet already pointed the live cluster at it.
2. After PR 3 and before PR 4, a run of small pull requests, one task each, in this order: the licence and a security policy; the guard hook; CI hygiene; documentation; cost guards.
3. The licence is Apache-2.0.
4. The AWS build is removed right after that run, not in PR 6. `infra/aws/dns` stays, because the lab's domain is delegated from it. Git history keeps the rest.
5. The audit trail already in public history stays as it is. Going forward, the LAN address should leave the file name if the tooling allows it.
6. Later, once the skeleton runs on Azure: an update bot for the pins, CI plans with real values, splitting and testing the first-boot script, and Terraform tests for the Azure roots.

## Options considered

- **Harden after PR 3 (chosen).** PR 3 was built, reviewed and ready, and waiting would have left the live cluster without its Azure bundles. The guardrail and licence gaps are closed before more features are built on them.
- **Harden first, then PR 3.** Safer on paper, but nothing in the findings made PR 3 riskier, and it would have delayed the fix for the live cluster.
- **Fold the fixes into the feature PRs.** Rejected: it breaks one task per PR and hides guardrail changes inside feature diffs.
- **Leave the findings for the end of the skeleton.** Rejected: a repository that claims enforced guardrails and open code should not carry a bypassable hook and no licence while it grows.
- **MIT in place of Apache-2.0.** Shorter and as permissive. Apache-2.0 adds an explicit patent grant and matches the licence of much of what this project builds on.
- **Rewrite public history to remove the machine details.** Possible, but it breaks every clone and every link into the records, for details that identify a laptop on a home network and nothing more.
- **Keep the AWS removal as PR 6.** The plan's order. It keeps the old code beside the port as a reference, at the price of every PR until then paying for it. History serves as the reference.

## Consequences

- PR 4 starts later, by the length of the hardening run.
- The code-generation plan's order changes: the AWS removal moves ahead of PR 4, so PR 4 and PR 5 port from history, not from files in the tree. The plan's own record is updated through AI-DLC, not by hand.
- The guard hook will be described as what it is, a seatbelt. The real control is that Claude works with read-only credentials.
- Apache-2.0 applies to everything in the repository that is mine. The AI-DLC framework files under `.claude/` keep their own licence.
- The findings deferred to "later" are open debt. They are listed here so they are not forgotten.

## AI involvement

I asked for the review. Claude ran it with three independent reviewing agents, checked their main claims against the files, and ranked the findings. Claude recommended every point of the decision above. I told it to open PR 3 and to follow its recommendations on the rest, so the licence choice, the order, the early AWS removal and leaving the audit trail are Claude's recommendations that I accepted without changing them. I rejected nothing.
