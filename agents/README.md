# agents

The code of the incident path: the walking skeleton. The alert pipeline runs on Azure (Azure Functions, Service Bus, Cosmos DB); the agent session is still the AWS build of November 2026.

| Path | What it is | Runs on |
| --- | --- | --- |
| `contracts/` | The data shapes the parts exchange: alerts, incident records, session requests | both |
| `secure_webhook.py` | The check both HTTP entry points make: Azure Monitor's Entra token and the alert rule's owner | Azure |
| `intake/` | The webhook that accepts an alert and queues it, and the consumer that opens or updates an incident | Azure |
| `ledger/` | The incident record store: the rules, and one store each for Cosmos DB and DynamoDB | Azure; DynamoDB only for the session |
| `sweep/` | The recovery sweep: frees incidents whose session died and asks again for sessions that never started | Azure |
| `starter/` | Hands each session start on the queue to the hosted agent. The call to the agent is not connected yet | Azure |
| `notifier/` | Posts the one Slack notice of Phase 1: dead letters are waiting | Azure |
| `functions/` | The four function apps that wire the parts above to their triggers | Azure |
| `azure.py`, `ports.py` | The Azure clients, and the two small interfaces the parts call them through | Azure |
| `session/` | The agent session's runtime entry point | AWS |
| `investigator/` | The skeleton's one agent: a single read-only look at the cluster through Rancher | AWS |

Step 5 of the Azure rebuild ports `session/` and `investigator/` to a Foundry hosted agent and connects the starter to it; the README's Status section tracks that. The AWS modules that are left go with it.

The full agent graph (Triage, Investigator, Remediator, Reviewer, Verifier, Scribe) arrives in Phases 2 to 6.
