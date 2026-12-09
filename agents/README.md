# agents

The code of the incident path: the walking skeleton, on Azure. The alert pipeline runs on Azure Functions, Service Bus and Cosmos DB; the agent session is a Foundry hosted agent that reads the cluster through the tool gateway and the read server.

| Path | What it is | Runs on |
| --- | --- | --- |
| `contracts/` | The data shapes the parts exchange: alerts, incident records, session requests | Azure |
| `secure_webhook.py` | The check both HTTP entry points make: Azure Monitor's Entra token and the alert rule's owner | Azure |
| `intake/` | The webhook that accepts an alert and queues it, and the consumer that opens or updates an incident | Azure |
| `ledger/` | The incident record store: the rules, and the store on Cosmos DB | Azure |
| `sweep/` | The recovery sweep: frees incidents whose session died and asks again for sessions that never started | Azure |
| `starter/` | Hands each session start on the queue to the hosted agent | Azure |
| `notifier/` | Posts the one Slack notice of Phase 1: dead letters are waiting | Azure |
| `functions/` | The four function apps that wire the parts above to their triggers | Azure |
| `azure.py`, `ports.py` | The Azure clients, and the two small interfaces the parts call them through | Azure |
| `session/` | The hosted agent's code: the Responses host and the session it runs | Azure (Foundry) |
| `investigator/` | The skeleton's one agent: a single read-only look at the cluster through the tool gateway | Azure (Foundry) |
| `read_server/` | The Kubernetes read server behind the tool gateway: one tool, `k8s_read`, through Rancher | Azure (Container Apps) |
| `telemetry.py` | Structured logs and metrics, still in the Powertools and embedded-metric format of the AWS build until plan PR 6b ports it | Azure |

The AWS build of November 2026 left the code in plan Step 37 (ADR-0019); Git history keeps it.

The full agent graph (Triage, Investigator, Remediator, Reviewer, Verifier, Scribe) arrives in Phases 2 to 6.
