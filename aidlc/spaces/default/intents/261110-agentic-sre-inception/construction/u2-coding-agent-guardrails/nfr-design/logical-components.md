# Logical components: u2-coding-agent-guardrails

The component-level view that Infrastructure Design and Code Generation build from. It maps the domain components CodingAgentGuard and GuardrailCiGate (`inception/domain-design/components.md`) and the u2 workflows in `construction/u2-coding-agent-guardrails/functional-design/functional-spec.md` to concrete pieces. The security patterns each piece carries are in `security-design.md` (SD-1 to SD-15). The requirements are in `construction/u2-coding-agent-guardrails/nfr-requirements/security-requirements.md` and `tech-stack-decisions.md`. Contract C11 in `inception/contract-design/contract-summary.md` names the required checks.

u2 creates no lab resource. Every piece lives in the repository, in your home directory, in GitHub settings, or in one new role in the permanent layer.

## Inventory

| ID | Component | Domain component | Where it lives | Runs as |
|---|---|---|---|---|
| GC1 | Guard entry | CodingAgentGuard | `tools/claude-hooks/guard.py` and its package | A PreToolUse hook process per tool call (SD-2) |
| GC2 | Guard policy | CodingAgentGuard | `tools/claude-hooks/guard-policy.toml`, protected | Data, read on every call |
| GC3 | Shell analyser | CodingAgentGuard | In GC1's package | In-process (SD-4) |
| GC4 | Rule engine: paths, verb families, AWS read model, credentials, MCP and known tools | CodingAgentGuard | In GC1's package | In-process (SD-3, SD-5, SD-6, SD-7) |
| GC5 | Identity checker and verdict store | CodingAgentGuard | Code in GC1's package; store in `~/Library/Caches/sre-lab-guard/`, protected | In-process, plus the AWS and GitHub CLIs (SD-7) |
| GC6 | Audit writer and audit log | CodingAgentGuard | `docs/evidence/hook-audit.jsonl`, protected and tracked | In-process append (SD-9) |
| GC7 | Launch script | CodingAgentGuard | `tools/claude-hooks/start-claude.sh` | Run by you to start Claude Code (SD-8) |
| GC8 | Settings wiring | CodingAgentGuard | Source `tools/claude-hooks/settings.hooks.json`; installed into `.claude/settings.json` by you | Claude Code configuration (SD-10) |
| GC9 | Privileged gate workflow and scripts | GuardrailCiGate | `.github/workflows/guardrail-gate.yml`; scripts in `tools/ci/` | GitHub Actions on `pull_request_target` from `main` (SD-11) |
| GC10 | Unprivileged checks | GuardrailCiGate | Existing workflows, extended; `tools/ci/check_pins.sh`, `tools/ci/check_req_citations.py`, a new workflow scan | GitHub Actions on `pull_request` (SD-12) |
| GC11 | Policy-simulation role | GuardrailCiGate | `infra/aws/permanent/ci.tf`: a new role trusted only for the `guardrail-gate` environment, allowed only `iam:SimulatePrincipalPolicy` on the live read-only role | IAM, applied by you (SD-11) |
| GC12 | `main` ruleset | GuardrailCiGate | GitHub repository settings | Applied by you with `gh api` (SD-13) |
| GC13 | Agent identity | External | A GitHub machine user; its token in your macOS Keychain | Used by Claude Code through GC7 (SD-13) |
| GC14 | `guardrail-gate` environment | GuardrailCiGate | GitHub repository settings: deployment branches limited to `main`; GC11's ARN as its secret | Created by you with `gh api` (SD-11, SD-13) |

## Failure domains and blast radius

| What fails | Effect | Blast radius | Recovery |
|---|---|---|---|
| The guard crashes, times out or cannot start (GC1) | Every tool call in the session is blocked, by design | One Claude Code session's tools | You fix it from your own terminal; for a missing interpreter, `uv python install 3.13` |
| An invalid policy reaches the working tree (GC2) | Every tool call blocks as `guard-policy` | The sessions using that checkout | A PR that breaks the policy fails `guard-tests` before it merges; otherwise a revert PR |
| STS or the GitHub API is unreachable (GC5) | Only that call is blocked, as transient; the next call checks again | AWS or GitHub tools in the session | None needed |
| The verdict store cannot be written (GC5) | AWS and GitHub calls block until it can | AWS and GitHub tools in the session | Free disk space or fix the folder's permissions |
| The audit log cannot be written (GC6) | The block still stands; one line of evidence is lost | Evidence only | None needed for safety |
| The privileged CI job is subverted (GC9) | Read-only repository token, and in the simulation job one simulate permission | Reads of the repository; simulations of the read-only role's policy | Revert the workflow change, which needs your label and approval |
| The simulation role cannot be assumed (GC11, GC14) | `iam-simulation` fails, so every PR is held | Merges | Fix the environment or the role's trust: a labelled PR, or your own `gh api` |
| The agent's token leaks (GC13) | Contents and PR writes on this repository, with no workflows and no administration; no merge without your approval | This repository's branches and PRs | Revoke the token, make a new one (functional-spec W10) |

## Isolation

- **The guard's interpreter.** It is uv-managed CPython 3.13, started without the project's environment or configuration, in isolated mode without the site module. It imports only the standard library (REQ-005.2).
- **What the guard can touch.**
  - Network: only the two identity commands, each with a fixed argument list.
  - Writes: only the audit log and its own verdict files.
- **CI.** The privileged and unprivileged checks never share a job (REQ-008.1). Two jobs hold an OIDC token, each for its own role:
  - u1's Terraform plan job, which runs PR code and can assume only the read-only plan role;
  - `iam-simulation`, which runs `main`'s copy in the `guardrail-gate` environment and can assume only the simulation role (GC11).

  The new checks of SD-12 hold none.

## Shared resources

| Resource | Shared by | How sharing stays safe |
|---|---|---|
| Audit log | Every session and subagent | One atomic append per block (SD-9) |
| Verdict store | Every session | One file per session and provider, exclusive create, owner-only (SD-7) |
| Guard policy | The guard and the CI gate | The gate reads `main`'s copy, and the local guard reads the working tree. A change reaches `main` only with your label and approval |
| The account's GitHub OIDC provider | The plan role and the simulation role | Each role trusts its own subjects: the plan role this repository's PRs and `main`, the simulation role only the `guardrail-gate` environment. u2 adds nothing to the plan role |

## What Infrastructure Design picks up

- **One Terraform change.** The policy-simulation role (GC11): trusted only for the `guardrail-gate` environment's subject, and allowed only `iam:SimulatePrincipalPolicy` on the live read-only role. You apply it from `infra/aws/permanent`.
- **No other cloud resources.**
- **Steps you run as commands.** The `guardrail-gate` environment (GC14), the ruleset (GC12), the machine user and its token (GC13), the settings install (GC8) and the launch script's first use (GC7).
- **Checks to make.**
  - On a test PR, a `pull_request_target` job in the environment can assume the simulation role, and a `pull_request` job cannot.
  - Which of SD-5's deny categories the live read-only role also denies.
