# Logical components: u2-coding-agent-guardrails

This is the component-level view that Infrastructure Design and Code Generation build from. It maps these sources to concrete pieces:
- the domain components CodingAgentGuard and GuardrailCiGate, in `inception/domain-design/components.md`;
- the u2 workflows in `construction/u2-coding-agent-guardrails/functional-design/functional-spec.md`, reworked for Azure on 2026-12-10 (ADR-0013).

The security patterns each piece carries are in `security-design.md` (SD-1 to SD-17). The requirements are in `construction/u2-coding-agent-guardrails/nfr-requirements/security-requirements.md` and `tech-stack-decisions.md`. Contract C11 in `inception/contract-design/contract-summary.md` names the required checks.

u2 creates no lab resource. Every piece lives in one of these places:
- the repository;
- your home directory;
- GitHub settings;
- the permanent Azure layer: one role and its assignment;
- Entra: two CI identities and the agent's user.

## Inventory

| ID | Component | Domain component | Where it lives | Runs as |
|---|---|---|---|---|
| GC1 | Guard entry | CodingAgentGuard | `tools/claude-hooks/guard.py` and its package | A PreToolUse hook process per tool call (SD-2) |
| GC2 | Guard policy | CodingAgentGuard | `tools/claude-hooks/guard-policy.toml`, protected. It holds the one `secretReads` list | Data, read on every call, and by GC9 |
| GC3 | Shell analyser | CodingAgentGuard | In GC1's package | In-process (SD-4) |
| GC4 | Rule engine: paths and credential stores, verb families, the Azure read model, the dormant AWS read model, credential selection, MCP and known tools | CodingAgentGuard | In GC1's package | In-process (SD-3, SD-5, SD-6, SD-7) |
| GC5 | Identity checker and verdict store | CodingAgentGuard | Code in GC1's package. The store is in `~/Library/Caches/sre-lab-guard/`, protected | In-process, plus `az` and `gh` by absolute path, and `aws` from Phase 5 (SD-7) |
| GC6 | Audit writer and audit log | CodingAgentGuard | `docs/evidence/hook-audit.jsonl`, protected and tracked | In-process append (SD-9) |
| GC7 | Launch script | CodingAgentGuard | `tools/claude-hooks/start-claude.sh` | Run by you to start Claude Code (SD-8) |
| GC8 | Settings wiring | CodingAgentGuard | Source `tools/claude-hooks/settings.hooks.json`; installed into `.claude/settings.json` by you | Claude Code configuration (SD-10) |
| GC9 | Privileged gate workflow and scripts | GuardrailCiGate | `.github/workflows/guardrail-gate.yml`; scripts in `tools/ci/` | GitHub Actions on `pull_request_target` and a daily schedule, from `main`. `report-drift` is part of it (SD-11) |
| GC10 | Unprivileged checks | GuardrailCiGate | Existing workflows, extended; `tools/ci/check_pins.sh`, `tools/ci/check_req_citations.py`, and a new workflow scan for `oidc-only` | GitHub Actions on `pull_request` (SD-12) |
| GC11 | The agent's read-only role | GuardrailCiGate | A Terraform file of its own under `infra/azure/permanent/`, protected. It holds the custom role (`*/read`, the secret reads in `not_actions`, no data actions) and its one assignment. The user's object ID comes from a `TF_VAR_` variable on your machine | Azure RBAC, applied by you (SD-5, SD-11) |
| GC12 | `main` ruleset | GuardrailCiGate | GitHub repository settings | Applied by you with `gh api` (SD-13) |
| GC13 | The agent's identities | External | A GitHub machine user, with its token in your macOS Keychain. A separate Entra user, signed in to its own Azure CLI folder | Used by Claude Code through GC7 (SD-13) |
| GC14 | Local identity file and the agent's Azure CLI folder | CodingAgentGuard | `~/.config/sre-lab-guard/identity.toml` (0600) and `~/.config/sre-lab-agent/azure/` (0700), both protected; the folder is a credential store | Read by GC5 and GC7 (SD-7, SD-8) |
| GC15 | GitHub environments and labels | GuardrailCiGate | `guardrail-checks` (limited to `main`) and `claude-review`, beside u1's `terraform-plan`. The labels `guardrail-change`, `claude-review` and `guardrail-drift` | Created by you with `gh api`; checked by GC16 (SD-13, SD-17) |
| GC16 | CI identities | GuardrailCiGate | Two Entra apps with no secret, each with one federated credential for its environment, created by `infra/azure/bootstrap.sh`. The role-check identity reads role definitions and assignments from the management group above the subscription, and Graph's group memberships and directory role assignments. The review identity holds Cognitive Services User on the Foundry resource | Run by you from your own terminal (SD-17) |
| GC17 | Review workflow | GuardrailCiGate | `.github/workflows/claude-review.yml` | GitHub Actions on `pull_request`, in the `claude-review` environment (SD-16) |

## Failure domains and blast radius

| What fails | Effect | Blast radius | Recovery |
|---|---|---|---|
| The guard crashes, times out or cannot start (GC1) | Every tool call in the session is blocked, by design | One Claude Code session's tools | You fix it from your own terminal; for a missing interpreter, `uv python install 3.12` |
| An invalid policy reaches the working tree (GC2) | Every tool call blocks as `guard-policy` | The sessions using that checkout | A PR that breaks the policy fails `guard-tests` before it merges; otherwise a revert PR |
| The local identity file is missing or wrong (GC14) | Azure and GitHub verdicts are `none`, and their tools are blocked | Azure, `gh` and remote `git` in the session | Write the file again from your own terminal (functional-spec W9) |
| The agent's Azure sign-in lapses (GC13, GC14) | Azure refuses the calls, or the check gives `none` | Azure tools in the session | Sign the user in again to its folder from your own terminal; the next call checks again (W10) |
| Azure or the GitHub API is unreachable (GC5) | Only that call is blocked, as transient; the next call checks again | Azure or GitHub tools in the session | None needed |
| The verdict store cannot be written (GC5) | Azure and GitHub calls block until it can | Azure and GitHub tools in the session | Free disk space or fix the folder's permissions |
| The audit log cannot be written (GC6) | The block still stands; one line of evidence is lost | Evidence only | None needed for safety |
| The privileged CI job is subverted (GC9) | A read-only repository token. In `read-only-role`, reads of role definitions and assignments, group memberships and directory role assignments. In `report-drift`, writing issues | Reads of the repository, of role assignments from the management group down, and of the tenant's groups and directory roles; issues | Revert the workflow change, which needs your label and approval |
| The role-check identity cannot sign in (GC15, GC16) | `read-only-role` fails as `sign-in-failed`, so every PR is held; the daily run opens an issue | Merges | Fix the environment or the federated credential from your own terminal |
| The role or its user drifts outside a PR (GC11) | The next PR's `read-only-role` fails; the daily run opens or updates the `guardrail-drift` issue | Merges, until it is fixed | A PR cannot fix it, because it would fail the same check. You repair the live state from your own terminal: `terraform apply` in `infra/azure/permanent` from the merged `main`, or remove the extra assignment, membership or directory role. Then re-run the failed checks; the next daily run closes the issue (SD-11) |
| `main`'s copy of a privileged check is wrong (GC9) | That check fails on every PR, the fixing PR included | Merges | Remove the check from the ruleset's required checks with `gh api`, merge the fix, and add it back straight after (SD-11) |
| GitHub disables the gate workflow after 60 days without activity (GC9) | The next PR's required checks wait and never start | Merges | `gh workflow enable guardrail-gate.yml` from your own terminal (SD-11) |
| The review identity or Foundry is unavailable (GC16, GC17) | The review run fails, and no review comment appears | Advice only; the review is not a required check | Fix it, or take the fallback of REQ-074.2 with an ADR |
| The agent's GitHub token leaks (GC13) | Contents and PR writes on this repository, with no workflows and no administration; no merge without your approval | This repository's branches and PRs | Revoke the token, make a new one (W10) |
| The agent's Azure sign-in is copied out of its folder (GC14) | Reads of the lab's control plane, without secrets or data | The lab subscription, read-only | Revoke the user's sign-in sessions, and sign it in again from your own terminal |

## Isolation

- **The guard's interpreter.** It is uv-managed CPython 3.12, started without the project's environment or configuration, in isolated mode without the site module. It imports only the standard library (REQ-005.2).
- **What the guard can touch.**
  - Network: only the identity commands, `az` and `gh`, each with a fixed argument list. `az` refreshes the token cache in the agent's own folder while it runs.
  - Writes: only the audit log and its own verdict files.
  - Secrets: one access token, held in memory for one check and never written (SD-7).
- **CI.** The privileged and unprivileged checks never share a job (REQ-008.1). Three jobs hold an OIDC token, each for its own identity and environment:
  - u1's Terraform plan job runs PR code in `terraform-plan`, after your approval, and can use only the read-only plan identity;
  - `read-only-role` runs `main`'s copy in `guardrail-checks`, and can use only the role-check identity;
  - the review job runs in `claude-review`, and can use only the review identity, whose one role is on the Foundry resource (SD-16).

  `report-drift` holds no OIDC token, only issue writes. The other checks of SD-12 hold neither.

## Shared resources

| Resource | Shared by | How sharing stays safe |
|---|---|---|
| Audit log | Every session and subagent | One atomic append per block (SD-9) |
| Verdict store | Every session | One file per session and provider, exclusive create, owner-only (SD-7) |
| Guard policy | The guard and the CI gate | The gate reads `main`'s copy, and the local guard reads the working tree. A change reaches `main` only with your label and approval. The `secretReads` list serves both the CLI rules and the role check, so they cannot drift apart |
| GitHub OIDC trust in Entra | The plan, role-check and review identities | Each app trusts one subject: its own environment. u2 adds nothing to the plan identity |
| The Foundry resource's Claude quota | The review action and the agents | The review's caps of 10 turns and 10 minutes per run (REQ-130.1); the lab budget's alerts |
| The lab's monthly budget | The lab, the agents and the review action | Budget alerts at 50%, 80% and 100% (REQ-130, delivered by u3) |

## What Infrastructure Design picks up

- **One Terraform change** in `infra/azure/permanent/`: the agent's read-only role and its assignment (GC11).
  - It writes out the Azure operation behind each `secretReads` entry, for `not_actions`.
  - It checks that the lab's Key Vaults use Azure role-based access, not access policies (REQ-013.2).
- **One script change.** `infra/azure/bootstrap.sh` gains the two CI identities, and its checks of their environments (GC16, SD-17).
- **Steps you run as commands:**
  - the Entra user, with its MFA, its Azure CLI folder and its device-code sign-in;
  - the local identity file;
  - cleaning the shell startup files;
  - the machine user and its token;
  - the environments and labels (GC15);
  - the settings install (GC8);
  - the ruleset (GC12), and the check that GitHub Actions cannot approve pull requests;
  - the launch script's first use (GC7).
- **Checks to make before the checks become required:**
  - On a test PR, a `pull_request_target` job in `guardrail-checks` gets the token, and a `pull_request` job does not.
  - `read-only-role` fails on each planted violation: an assignment at the management group, one at a resource group, and a group membership (SD-11).
  - Whether the tenant has Privileged Identity Management, so the check also lists eligible directory roles.
  - Whether the management group above the subscription is the tenant's root group, which needs your elevated access once (SD-17).
  - The Foundry resource holds only the lab's Claude deployments, and the review identity can call Claude Sonnet 5.5 there from the workflow (SD-16).
  - Signed in as the agent's user, a lab read works, and a Key Vault secret read and a blob read are denied (AC1.4.3).
