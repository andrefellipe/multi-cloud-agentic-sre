# Scalability and cost requirements: u1-walking-skeleton

Sources:
- the cost and latency requirements in `inception/requirements-analysis/requirements.md` (REQ-120, REQ-130, REQ-131);
- the contracts in `inception/contract-design/contract-summary.md`;
- the u1 design in `construction/u1-walking-skeleton/functional-design/functional-spec.md` and `rules.md`;
- your answer to Q2 in `nfr-requirements-questions.md`: the incident history is kept across teardowns.

The lab has one operator and one small workload cluster, so scale here means surviving an alert storm and staying inside the budget, not growth.

## Load the skeleton must handle

| Measure | Expected | Design limit |
|---|---|---|
| Alerts | a few an hour in normal use | a burst of 200 alerts in one minute (REQ-120.5) |
| Services with alerts at once | 1 to 3 | every demo service at once, about 15 |
| Incidents | under 50 a day | 500 a day |
| Concurrent skeleton sessions | 1 | 15, one per service (BR3.1, BR4.4) |
| Alerts listed on one incident | a handful | 100, then counted only (BR3.9) |

## Requirements

The burst target itself, REQ-120.5, is defined once, in `performance-requirements.md`, with the arithmetic behind the cap below.

| ID | Requirement (EARS) | Target | Verified by |
|---|---|---|---|
| REQ-130.1 | THE SYSTEM SHALL keep u1's running cost, Claude calls included, well inside the US$200 a month Azure budget (REQ-130) at about 110 lab hours a month. The estimate is redone at East US 2 list prices in Infrastructure Design; the AWS estimate below is kept only as the earlier baseline. | Infrastructure Design's Azure estimate at or under about US$100 a month for u1, leaving room for later units; the Azure bill once the lab runs | Cost Management by project tag after the first month |
| REQ-130.2 | THE SYSTEM SHALL cap telemetry volume. Metrics are limited to an allow-list of at most 2,000 active series at a 60-second interval. Demo logs reach Log Analytics at warning level and above, with the shortest retention Log Analytics offers. Traces are sampled at 10% or less, and at most about 1 million traces a month are recorded. | Telemetry together at about US$15 a month or less | Azure Monitor workspace and Log Analytics usage |
| REQ-130.3 | THE SYSTEM SHALL cap the intake consumer's total concurrency at 10, so that a storm cannot run up cost or overload the incident store. The cap is total, not per instance: the consumer's function app has a maximum instance count of 1 and the Service Bus trigger's maximum concurrent calls is 10. Deliveries over the cap wait in the Service Bus queue, which is durable, so the cap delays alerts but never loses them; the cap must still not be reached in the burst (arithmetic in `performance-requirements.md`). | At most 10 concurrent Service Bus deliveries in total; the burst test of REQ-120.5 meets its deadlines | Terraform plan and host settings review; burst test |
| REQ-131.1 | THE SYSTEM SHALL tag every u1 resource with the project and a teardown policy. Resources billed by the hour (cluster, nodes, Rancher host, public addresses, volumes) go in the lab layer, which teardown removes. The permanent layer, which teardown never touches (Q2), holds the incident table, the dead-letter queue and their alarms, plus the notifier function and the Slack secret, so that dead-letter notices still reach you while the lab is down. | Every resource tagged; the two layers in separate Terraform root modules | Tag scan; Terraform layout review |

## Cost estimate behind REQ-130.1

The AWS estimate from November (about US$55 a month at 110 lab hours) no longer applies and is removed. REQ-130.1 and REQ-130.2 are budget ceilings, not estimates: Infrastructure Design produces the Azure estimate at East US 2 list prices and shows that it fits them, or raises the gap with you. It covers:
- the AKS control plane (free tier) and two nodes;
- the Rancher VM and its disk;
- public addresses;
- the Azure Monitor workspace, Log Analytics and Application Insights;
- Azure Managed Grafana;
- the Functions, Cosmos DB serverless, Service Bus and Key Vault;
- the tool gateway;
- the Foundry hosted agent;
- Claude Haiku 5.5 tokens.

The estimate assumes about 110 lab hours a month: 15 to 20 working hours a week from `docs/plan.md`, plus idle time before teardown.

Two things change it:
- **Left running.** A lab left running all month would be far over budget. Until u3 builds the teardown commands and the nightly job, you destroy the lab layer by hand after each session.
- **Grafana.** Azure Managed Grafana was chosen in requirements Q17; its monthly cost goes into the Azure estimate.

## Not in scope here

- The budget and its 50%, 80% and 100% alerts (REQ-130) and the scheduled teardown (REQ-131): u3.
- Model cost per incident (REQ-132): u5, which adds the estimate; u1 records tokens and steps only.
