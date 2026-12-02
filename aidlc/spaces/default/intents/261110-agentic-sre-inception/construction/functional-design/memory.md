<!-- INVARIANT: examples are single-line HTML comments so a fresh template parses to total=0 (MEMORY_EMPTY). Do NOT un-comment or split across lines. t100 guards this. -->
> This file is kept up to date automatically while the stage runs. Add observations at the review step, not by editing here directly.

## Interpretations
<!-- example: 2026-05-29T10:14:32Z — chose REST over GraphQL; the consuming team only needs CRUD, revisit if subscriptions land -->
- 2026-11-11T22:44:58Z — [unit u1-walking-skeleton] defined the full incident state machine, not only u1's subset; u1 owns contract C3 and its ledger refuses any transition outside the table, so later units extend it additively instead of each inventing transitions.
- 2026-11-11T22:44:58Z — [unit u1-walking-skeleton] measured the latency timestamps from the triggering alert (the first alert at a session severity, BR4.6); with Q2's severity rise, timing from incident creation would give negative or misleading alert-to-record figures.
- 2026-11-21T01:13:20Z — [unit u2-coding-agent-guardrails] derived a once-per-session GitHub identity check (BR4.5) and the GitHub credential-switch block (BR4.6) from Q1 B and Q6 A, on the pattern of Q2 A; without them a session started without the agent's token would act as the owner and defeat the label gate.
- 2026-11-21T01:13:20Z — [unit u2-coding-agent-guardrails] read Q4's allow-reads-only answer as covering az as well as aws, and denied reads that return secrets or mint credentials (sts get-session-token, sso get-role-credentials, ecr get-login-password, eks get-token, secret values) even though their names start with get (BR3.6), from REQ-013's intent.
- 2026-11-21T01:13:20Z — [unit u2-coding-agent-guardrails] added dismissal of stale approvals to the Q7 ruleset (BR7.2), so a push after your approval needs your approval again; and blocked deploy verbs of cdk, sam, pulumi, eksctl, serverless and copilot (BR3.7) as other ways to make the cloud changes REQ-011 names.

## Deviations
<!-- example: 2026-05-29T10:14:32Z — skipped the optional caching layer the stage prose suggested; the dataset is small enough that it adds risk -->
- 2026-11-21T01:13:20Z — [unit u2-coding-agent-guardrails] contract C11 lists guard-tests as running from main's copy; testing a PR's guard change needs the PR's own code, so W8 runs the guard tests in the unprivileged job and relies on the label gate to protect the test files. Raised as open question 2 in functional-spec.md.

## Tradeoffs
<!-- example: 2026-05-29T10:14:32Z — picked TDD over BDD this run; the team is unit-first and the domain is well-understood -->
- 2026-11-11T22:44:58Z — [unit u1-walking-skeleton] wrote one session-request rule (BR4.2: an incident at a session severity with no session gets one) instead of three; it covers a new incident, the Q2 severity rise and a retry after a failed start.
- 2026-11-11T22:44:58Z — [unit u1-walking-skeleton] added the stale-session release (BR3.10) in u1 rather than leaving it to u5; without it a crashed skeleton session would hold its service's open incident forever and the demo could not be repeated.
- 2026-11-11T23:23:17Z — [unit u1-walking-skeleton] after the design review, and at the person's request, let repeated alerts and resolved messages drive recovery (BR2.5, BR3.5) instead of adding a scheduled sweep; no new component in u1, at the cost that release waits up to Alertmanager's repeat interval (assumption A-07).
- 2026-11-21T01:13:20Z — [unit u2-coding-agent-guardrails] kept AC1.4.2 as written, so a session that starts with no AWS credentials stays blocked for cloud tools until Claude Code restarts, even though such a session can do no harm; the friction is real given the SSO expiries seen on 2026-11-12 and 2026-11-20. Raised as open question 1.
- 2026-11-21T01:13:20Z — [unit u2-coding-agent-guardrails] treated heredoc bodies as data unless they feed a shell (BR3.1), which removes today's false positive on runbook text, at the cost of parsing heredocs instead of grepping the whole command.
- 2026-11-21T01:28:00Z — [unit u2-coding-agent-guardrails] after the design review, at the person's request (message a675dc87), changed the following:
  - Protected paths became deny-by-default in shell: any segment naming one is blocked unless it is a known read (BR1.3). This costs some false positives but closes interpreter writes.
  - The Azure CLI is blocked outright while AKS is out of scope (BR3.8), rather than designing an Azure identity check now.
  - The verdicts got a protected home (BR4.7) and a re-check when the credential files change (BR4.8), and those files joined the protected paths.

## Open questions
<!-- example: 2026-05-29T10:14:32Z — confirm the retention window with compliance before the next stage hardens the schema -->
- 2026-11-11T22:44:58Z — [unit u1-walking-skeleton] the access review (Q6) needs the agent's Rancher token, which the coding agent may not read (REQ-013); Infrastructure Design must say where it runs, and the skeleton's verification command depends on that answer.
- 2026-11-11T22:44:58Z — [unit u1-walking-skeleton] assumed the alert manager's SNS message carries the contract C1 JSON (assumption A-01); check it against a recorded real message in Code Generation before the intake parser is final.
