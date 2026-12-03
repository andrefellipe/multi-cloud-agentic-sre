# Security policy

This is a solo lab project. It runs in one person's cloud subscriptions and has no production users, but it holds guardrails that are meant to be sound, so reports are welcome.

## Reporting a vulnerability

Report it privately through GitHub: on the repository's **Security** tab, choose **Report a vulnerability**. Please do not open a public issue for it.

Useful in a report: what you found, where (file and line, or the workflow), and how to reproduce it. Expect a first answer within a week.

## What is in scope

- The guardrails: the command guard hook in `tools/claude-hooks/`, the CI checks in `tools/ci/` and `.github/workflows/`, and the pull request rules they enforce.
- The infrastructure code under `infra/` and the cluster bundles under `platform/`: exposure, identity and role scopes, secret handling.
- The agent code under `agents/` and the lab tooling under `tools/`.
- Anything personal or secret that has been committed by mistake.

## What is out of scope

- The demo application that `platform/` deploys. It is a third-party demo with faults built in on purpose.
- The AI-DLC framework files under `.claude/`. They come from [awslabs/aidlc-workflows](https://github.com/awslabs/aidlc-workflows); report problems there.

## Supported versions

Only the `main` branch.
