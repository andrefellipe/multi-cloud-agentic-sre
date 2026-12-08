# ADR-0023: The hosted agent sends its telemetry under its own setting, signed in with Entra

- Status: Proposed
- Date: 2026-12-08
- Requirements: REQ-104, REQ-107, REQ-108

## Context

The skeleton's verification (step 5) reads the incident's trace in Application Insights: the session, its model calls and its one `k8s_read` call, by the incident ID on their spans (REQ-104). The session's host, `azure-ai-agentserver-core`, exports spans to Azure Monitor when it has a connection string, from `APPLICATIONINSIGHTS_CONNECTION_STRING`, and signs in with the managed identity when `APPLICATIONINSIGHTS_AUTH_MODE` is `Entra`.

PR 5a (#67) passed both names in the hosted agent version's environment. The first deploy on 2026-12-08 was refused with `invalid_payload`: Foundry reserves `APPLICATIONINSIGHTS_CONNECTION_STRING` and `APPLICATIONINSIGHTS_AUTH_MODE`, as well as `PORT`, `HOME`, `SSE_KEEPALIVE_INTERVAL`, `WS_KEEPALIVE_INTERVAL` and every `FOUNDRY_*` and `AGENT_*` name ("Configure environment variables for a hosted agent", Microsoft Learn, updated 2026-12-06). Foundry injects the connection string itself when project monitoring is on, which links an Application Insights resource to the project. Microsoft's sample makes that link a connection of category `AppInsights` with `authType: ApiKey`, with the connection string as its key.

`appi-sre-lab` has local authentication off (`local_authentication_enabled = false`): it accepts telemetry signed in with Entra only, as every function app already sends it. The documentation does not say whether project monitoring sets the sign-in to Entra.

## Decision

The session reads the connection string from a setting of our own, `SRE_TELEMETRY_CONNECTION_STRING`, and hands it to its host as `applicationinsights_connection_string`, which wins over any string Foundry injects. When it has one, it sets `APPLICATIONINSIGHTS_AUTH_MODE=Entra` in its own process before the host sets up telemetry. The export then signs in as the agent's identity, which already holds Monitoring Metrics Publisher on `appi-sre-lab` (`hosted_agent.tf`).

The deploy tool refuses an environment that sets any name Foundry reserves, before it calls Azure, and requires `SRE_TELEMETRY_CONNECTION_STRING`. Project monitoring stays off.

## Options considered

- **Foundry's project monitoring**: add the project's `AppInsights` connection and let Foundry inject the setting. It passes the connection string as a key, which the project's keyless stance (REQ-107, REQ-108) avoids. And it may not deliver at all, because `appi-sre-lab` refuses key sign-in and the documentation does not say whether Foundry sets Entra. A failure would be silent and found only at the verification. Rejected.
- **Turning local authentication back on for `appi-sre-lab`**: makes the key path work, but weakens a resource every component writes to. Rejected.
- **Configuring Azure Monitor in the session ourselves, beside the host**: duplicates the host's setup (its instrumentation, sampling and log handling), and two setups in one process would export twice. Rejected.

## Consequences

- The session image changes, so it must be rebuilt, and the hosted agent deployed from the new digest.
- The permanent layer's `hosted_agent_configuration` output changes. No resource changes, but the apply must run before the deploy, because the deploy reads that output.
- Setting a reserved name in the session's own process works because the reservation covers a version's declared environment, not the process. If Foundry ever turns project monitoring on for this project, our connection string still wins, because the host takes its argument before its environment.
- Watch at the first verification: the session's spans arrive in `appi-sre-lab` with `cloud_RoleName` set to the agent's name. The telemetry documentation says that name is fixed by the platform.

## AI involvement

Claude read the deploy error, checked Microsoft's hosted agent documentation and the host's source in the pinned package, and proposed this decision, including rejecting project monitoring. The person asked what to do after the error; this record stands on Claude's recommendation, as reported in the pull request.
