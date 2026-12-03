# agents

The code of the incident path. Today it is the walking skeleton as built on AWS in November 2026:

| Path | What it is |
| --- | --- |
| `contracts/` | The data shapes the parts exchange: alerts, incident records, session requests |
| `intake/` | Receives an alert and opens or updates an incident |
| `ledger/` | The incident record store |
| `notifier/` | Posts an incident's state to chat |
| `starter/` | Starts an agent session for a new incident |
| `session/` | The agent session's runtime entry point |
| `investigator/` | The skeleton's one agent: a single read-only look at the cluster through Rancher |

It still targets AWS services (Lambda, DynamoDB, SQS, Bedrock AgentCore). Steps 4 and 5 of the Azure rebuild port it to Azure Functions, Cosmos DB, Service Bus and Foundry hosted agents; the README's Status section tracks that.

The full agent graph (Triage, Investigator, Remediator, Reviewer, Verifier, Scribe) arrives in Phases 2 to 6.
