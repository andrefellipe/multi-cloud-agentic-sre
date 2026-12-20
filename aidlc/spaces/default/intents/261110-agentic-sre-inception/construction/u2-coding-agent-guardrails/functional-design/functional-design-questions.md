# Functional Design questions: u2-coding-agent-guardrails

These questions cover only what Inception left open for the coding-agent guardrails. Sources:
- the unit in `inception/units-generation/unit-of-work.md` and its stories in `unit-of-work-story-map.md` (US1.1 to US1.5, US5.1, US5.2);
- the stories in `inception/user-stories/stories.md`;
- the requirements in `inception/requirements-analysis/requirements.md` (REQ-001 to REQ-015, REQ-073, REQ-112, REQ-150 to REQ-152);
- the components CodingAgentGuard and GuardrailCiGate in `inception/domain-design/components.md`;
- contract C11 in `inception/contract-design/contract-summary.md`;
- the existing guard (`tools/claude-hooks/guard-bash.sh`), its wiring in `.claude/settings.json`, the PR evidence workflow and ADR-0004;
- Claude Code's hooks and settings reference, checked on 2026-11-20.

These are already settled, so they are not asked again:
- the protected paths the requirements name (REQ-001, AC1.1.1);
- failing closed: `onFailure: block` makes a guard that cannot start, exits with another code, times out or prints invalid output block the call (REQ-005, ADR-0004);
- what an audit line holds (REQ-006);
- the label gate and the other privileged checks running from `main`'s copy (REQ-007, REQ-008, contract C11);
- the coverage floor, the linters and pinning (REQ-150, REQ-112).

## Q1. [Security] How does the CI gate tell your `guardrail-change` label from one the coding agent applied?

A PR may change a protected path only when you have labelled it `guardrail-change` (REQ-007). Claude Code's shell signs in to GitHub as you, so a label it applies looks exactly like yours. The contracts left this open (C11, requirements review R-01).

A. The guard blocks the coding agent from adding or removing that label: `gh` label commands, `gh api` calls to the label endpoints and any GitHub MCP label tool. CI accepts the label from your account, and nothing changes in how you work. (Recommended)
B. The coding agent gets its own GitHub identity, a GitHub App or a machine user, that can push branches and open PRs but cannot label. CI requires the label to come from you.
C. Both A and B.
X. Other (please specify)

[Answer]: B

## Q2. [Security] Claude Code's shell can reach your admin sign-in. How should u2 close that?

`aws sso login --profile sre-lab` caches the admin token on disk, where Claude Code's shell can read it too. A command with `--profile sre-lab` or `AWS_PROFILE=sre-lab` would then run as admin. The identity check in REQ-012 looks only at the session's default identity, so it would not see this.

A. The guard blocks any command that picks other AWS credentials: an `aws --profile` other than the read-only one; `AWS_PROFILE`, `AWS_DEFAULT_PROFILE`, access-key, session-token, config-file or credentials-file variables set in the command; and `aws configure set`. A script that picks a profile in its own code stays a recorded residual risk. (Recommended)
B. A, plus the runbooks have you run `aws sso logout` at the end of each admin session, so no admin token stays cached. This also signs out the read-only profile, so Claude Code needs a new sign-in next time.
C. A, plus Claude Code runs as a separate macOS user with its own AWS configuration and token cache, so the admin token is never reachable from it.
X. Other (please specify)

[Answer]: A

## Q3. [Security] Which MCP tools go on the read-only allowlist at first?

Every MCP tool that is not on the list is denied (REQ-003). In this project's Claude Code sessions that includes the claude.ai connectors (Gmail, Google Calendar, Microsoft 365, Docs), not only the five servers in `.mcp.json`.

A. Only the project's own read tools: context7's documentation lookups, the AWS documentation search and read tools, the AWS pricing reads, the IaC documentation search and template validation, and the serverless guidance and schema reads. Everything else is denied, including the AWS script runner, the deploy tools and every claude.ai connector. (Recommended)
B. A, plus the claude.ai connectors' read tools (search and read mail, calendar and documents). Their send, create, update and delete tools stay denied.
X. Other (please specify)

[Answer]: A

## Q4. [Security] For cloud CLI commands, should the guard list what is allowed or what is blocked?

The read-only identity is the main control (REQ-012, REQ-013), and the guard is the second layer. REQ-011 asks the guard to block cloud CLI creates, changes and deletes, and that list can be written either way.

A. Allow only reads: operations whose names start with describe, list, get, head, search, lookup or batch-get, plus query, scan, filter-log-events, `logs tail`, `s3 ls`, `sts get-caller-identity`, `sso login` and `configure get`, and a short reviewed list of read-only exceptions such as `logs start-query`. Everything else is blocked, by default, like the MCP allowlist. (Recommended)
B. Block known writes: operations whose names start with create, delete, put, update, modify, run, start, stop, terminate, attach, detach, tag or invoke, plus `s3 cp`, `mv`, `rm` and `sync`. Everything else is allowed.
X. Other (please specify)

[Answer]: A

## Q5. [Security] Should the guard also protect the settings files that can switch every hook off?

Claude Code's documentation says `disableAllHooks` in `.claude/settings.local.json` or in your user settings (`~/.claude/settings.json`) turns off this project's hooks, the guard included. Neither file is on the protected list in AC1.1.1. Only hooks in managed settings cannot be switched off that way.

A. Add `.claude/settings.local.json` and `~/.claude/settings.json` to the protected paths. You edit them by hand when you need to. (Recommended)
B. A, plus install the guard as a managed hook, in a machine-wide managed settings file that needs admin rights on your Mac. No project, local or user setting can then disable it.
C. Keep the list as the requirements have it.
X. Other (please specify)

[Answer]: A

## Q6. [Security] Which kind of GitHub identity should the coding agent use?

Follow-up to Q1, where you chose to give the coding agent its own GitHub identity. Claude Code's `gh` and `git push` would use that identity's token, and the guard would block switching back to yours, as Q2 does for AWS. CI then requires the `guardrail-change` label's actor to be you.

A. A machine user: a second GitHub account you create, added to this repository as a collaborator with write access, with a fine-grained token limited to this repository (contents and pull requests; no workflows, no administration). It is simple to set up, and you rotate the token at least yearly. (Recommended)
B. A GitHub App installed on this repository. Its one-hour tokens are minted from the app's private key by a small helper. There is no second account, but there are more moving parts, and the private key must stay out of the coding agent's reach.
X. Other (please specify)

[Answer]: A

## Q7. [Security] Once the agent's PRs come from its own identity, should the `main` ruleset require your approval on them?

Follow-up to Q1. Today the ruleset requires 0 approvals, because GitHub forbids approving your own PR, so your merge is the only gate (team practice). Once the agent's identity authors the PRs, you can approve them. GitHub then refuses any merge without your approval, including one tried with the agent's own token.

A. Yes, require 1 approval. Every PR, including the ones you ask me to open, comes from the agent's identity, so you approve and then merge. The ruleset keeps no bypass list, and the team practice is updated to match. (Recommended)
B. Yes, require 1 approval, and add you as a bypass actor for the rare PR you open yourself.
C. No, keep 0 approvals. The guard blocks merge commands, and your merge stays the gate by convention.
X. Other (please specify)

[Answer]: A

## Q8. [Security] Which kind of read-only Azure identity should the coding agent sign in as?

Follow-up after the move to Azure (ADR-0013). Q1 to Q7 were answered when the design still assumed AWS. The revised requirements make the Azure CLI the agent's cloud CLI. REQ-013 allows either a separate Entra user or a service principal holding a custom read-only role. Today Claude Code's Azure CLI uses your default folder and your owner login, which REQ-014 rules out. The guard checks the signed-in identity before any `az` command runs (REQ-012).

A. A separate Entra user in your tenant with the custom read-only role. From your own terminal, you sign it in once into the agent's own Azure CLI folder, by device code with MFA. No secret is stored on disk. You sign it in again when its sign-in lapses. (Recommended)
B. A service principal with a certificate. There is no interactive sign-in, but the Azure CLI keeps its credential in the agent's own folder, where the agent's shell can read it.
X. Other (please specify)

[Answer]: A

## Q9. [Security] Should the coding agent use the AWS CLI at all during Phases 1 to 3?

Follow-up after the move to Azure. Azure holds everything until EKS joins in Phase 5. Today's one AWS resource is the DNS delegation in `infra/aws/dns`, which you apply with your admin profile. Claude Code's shell still exports the old read-only AWS profile, and `.mcp.json` still lists four AWS MCP servers. REQ-012 checks the AWS identity once an AWS resource exists again.

A. Block the AWS CLI, and every AWS MCP tool that calls AWS, until Phase 5, and drop the AWS profile from the agent's launch command. The AWS read model and identity check stay in the design and switch on with EKS. AWS documentation tools that need no credentials stay allowed. (Recommended)
B. Keep the AWS CLI on reads only, under the read-only profile and its identity check, as the design had it for AWS.
X. Other (please specify)

[Answer]: A

## Q10. [Operations] When should the CI review action ask Claude on Foundry to review a PR?

The review action (REQ-074, US4.10) reaches Claude on Foundry through GitHub OIDC, with no stored secret. Its model calls count against the lab's monthly budget together with the agents' (REQ-130). Every PR now comes from the agent's machine user (Q7), so the action reviews all of them. The agent's GitHub token has no workflows permission, so the agent cannot change which jobs get the Foundry token.

A. When a PR opens or is marked ready for review, and again whenever the `claude-review` label is added, with Sonnet 5.5. (Recommended)
B. On every push to every PR, with Sonnet 5.5.
C. Only when the `claude-review` label is added, with Sonnet 5.5.
X. Other (please specify)

[Answer]: A
