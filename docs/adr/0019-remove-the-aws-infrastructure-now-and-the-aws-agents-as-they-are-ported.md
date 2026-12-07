# ADR-0019: Remove the AWS infrastructure now, and the AWS agent code as each part is ported

- Status: Accepted
- Date: 2026-12-07
- Requirements: n/a

## Context

ADR-0018, point 4, decided that the AWS build leaves the tree right after the hardening run and before PR 4, so that PR 4 and PR 5 port the agent code from Git history.

Before deleting anything, Claude measured both ways of doing that on a scratch copy of `main` (290 tests, 87.98% line coverage, 43 requirement IDs cited by tests):

| | Files removed | Tests left | Line coverage | Requirement IDs still tested |
|---|---|---|---|---|
| Remove everything AWS, as ADR-0018 says | 127 | 110 | 79.55% | 20 of 43 |
| Remove only what nothing will port | 72 | 221 | 88.50% | 43 of 43 |

Removing everything fails the 80% coverage floor, which the team rules say is never lowered to make a build pass. It would also leave 23 requirements with no test until PR 4 and PR 5 rebuild them, and those two pull requests would have nothing in the tree to show what they replace.

## Decision

1. **Removed now, in one pull request:** the four AWS Terraform roots (`infra/aws/bootstrap`, `permanent`, `lab` and `dashboards`), the Phase 0 spike files under `tools/spikes/` (`spike-a/` and the two spike B files) with their tests, the AWS Rancher scripts (`tools/lab/configure_rancher.py` and `tools/lab/rancher_host/put_secret_value.py`) with their tests, and the test fixtures only they used.
2. **Kept until its port replaces it:** the AWS version of `agents/` and its tests, `tools/skeleton/verify.py`, `tools/build/package.py` and `tools/lab/replay_dead_letters.py`. PR 4 and PR 5 change these files in place, so each diff shows the old behaviour beside the new, and the tests keep running until the moment they are replaced.
3. **Kept for good:** `infra/aws/dns`, which delegates the lab's domain to Azure DNS.
4. **The AWS Python packages** (`boto3`, `moto`, `strands-agents` and the Lambda tooling) stay in `pyproject.toml` until the last module that imports them is ported. The code-generation plan's last pull request drops them and removes whatever AWS code is left by then.

This amends point 4 of ADR-0018. Its other points stand.

## Options considered

- **Remove only what nothing will port (chosen).** Coverage rises, every requirement keeps its test, and the tree loses the parts that confuse a reader most: four Terraform roots for a lab that no longer exists.
- **Remove everything AWS now, as ADR-0018 decided.** The cleanest tree, but it breaks the coverage floor and drops the tests of 23 requirements for the length of two pull requests.
- **Remove everything and lower or suspend the floor until PR 5.** Rejected: the floor is a team rule that is not lowered to make a build pass.
- **Leave the removal for the last pull request, as the plan first said.** Rejected for the reasons ADR-0018 gave: every pull request until then pays for the old infrastructure in CI time and in confusion.

## Consequences

- The commit `ecb06d2` is the last one that holds the removed files. The two AWS runbooks say so, because their links to those files no longer resolve.
- `docs/evidence/spike-a/`, `docs/evidence/spike-b/`, ADR-0002 and ADR-0003 keep the record of the spikes.
- The tree still carries two systems inside `agents/` until PR 5 merges. A reader must take the README's status table as the guide to which is live.
- The terraform workflow finds one root under `infra/aws` (`dns`) and needs no change.
- The code-generation plan's Step 37 shrinks to what is left; the plan is changed through AI-DLC, at my request.

## AI involvement

Claude wrote the proposal, measured both options on a scratch copy, and recommended the narrower removal, which goes against its own earlier recommendation in ADR-0018. I accepted the recommendation without changing it. Claude made the removal and wrote this record.
