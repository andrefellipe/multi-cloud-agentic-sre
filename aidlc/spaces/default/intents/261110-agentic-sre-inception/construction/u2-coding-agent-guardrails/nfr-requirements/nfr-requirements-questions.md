# NFR Requirements questions: u2-coding-agent-guardrails

These questions cover only what the functional design left open for the guard's quality attributes. Sources:
- the u2 design in `construction/u2-coding-agent-guardrails/functional-design/functional-spec.md` and `rules.md`, whose open questions leave the guard's language and start-up time to this stage;
- the non-functional requirements in `inception/requirements-analysis/requirements.md` (REQ-112, REQ-150, REQ-151, REQ-152);
- the team practice in `team.md`: Python 3.12+ with `uv` for tools, shell scripts compatible with macOS bash 3.2;
- a measurement on 2026-11-20: a Python interpreter with the needed standard library modules starts in about 10 to 20 ms from the project's environment, and in about 20 ms through `uv run`. The macOS system Python is 3.9, too old for the standard library modules the guard needs.

These are already settled, so they are not asked again:
- failing closed on any guard failure, through `onFailure: block` (REQ-005, ADR-0004);
- the guard's own 10-second deadline (functional design, GuardPolicy);
- no secret, token, account ID or personal value in the policy, the audit line or the verdicts (functional design).

## Q1. [Developer] How should the guard run?

The design needs a real command parser, path normalisation and identity checks; today's guard is a bash regex. The guard runs before every shell, file-edit and MCP call, and if it cannot start, every call is blocked. Whatever runs it must also be out of the coding agent's reach, or the agent could change the interpreter instead of the guard.

A. Python, standard library only, started by `uv run` in isolated mode on uv's own interpreter, whose folder joins the protected paths. It starts in about 20 ms, and it works even when the project's environment is broken. (Recommended)
B. Python from the project's `.venv`. It starts in about 10 to 20 ms, but the `.venv` folder must become protected, and a missing environment blocks every call until you run `uv sync`.
C. Bash 3.2 like today. No Python is needed, but a correct parser for quotes, substitutions and heredocs is much harder to write and to test.
X. Other (please specify)

[Answer]: A

## Q2. [Developer] How much time may the guard add to each tool call?

Every shell, file-edit and MCP call waits for the guard. The identity checks call AWS or GitHub, so they take longer, but each runs once per session and provider.

A. At most 100 ms at the 95th percentile for ordinary calls, and at most 3 s for an identity check. The guard's own deadline stays 10 s. (Recommended)
B. At most 300 ms for ordinary calls, and at most 5 s for an identity check.
C. No target now; measure it during code generation and decide then.
X. Other (please specify)

[Answer]: A

## Q3. [Operations] How should the review action's model spend be bounded?

Follow-up after the move to Azure (ADR-0013). The design now has a CI review action that asks Claude Sonnet 5.5 on Foundry to review each PR when it opens, when it is marked ready, and when the `claude-review` label is added (design Q10). Its calls count against the lab's US$200 monthly budget, which also pays for the lab and the agents' Claude calls (REQ-130). That budget alerts you at 50%, 80% and 100% of actual spend. Q1 and Q2 above stand; the Azure CLI starts in about 0.13 s here (measured 2026-12-10), so the 3-second identity check of Q2 also holds for Azure.

A. Cap each review run at 10 turns and 10 minutes, and show its token use in the job summary. The lab budget's alerts cover the monthly total. (Recommended)
B. As A, plus a separate Sonnet 5.5 deployment for reviews with a low tokens-per-minute quota, so review spend is limited by rate and shows apart from the agents'.
C. No cap per run; rely on the lab budget's alerts.
X. Other (please specify)

[Answer]: A
