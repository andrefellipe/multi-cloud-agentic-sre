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
| REQ-130.1 | THE SYSTEM SHALL keep u1's running cost within about US$75 a month at about 110 lab hours a month. This is an estimate, based on us-east-1 list prices. It was US$60 until Infrastructure Design added Managed Grafana, two load balancers and a domain, at your choice (`infrastructure-design/infrastructure-specification.md`). | Estimate below plus those items; the AWS bill once the lab runs | Cost Explorer by project tag after the first month |
| REQ-130.2 | THE SYSTEM SHALL cap telemetry volume. Metrics are limited to an allow-list of at most 2,000 active series at a 60-second interval. Demo logs reach CloudWatch at warning level and above, with 3-day retention. Traces are sampled at 10% or less, and at most about 1 million traces a month are recorded. | Telemetry together at about US$10 a month or less | AMP and CloudWatch usage metrics |
| REQ-130.3 | THE SYSTEM SHALL cap the intake's concurrency at 10, so that a storm cannot run up cost or overload the incident table. Deliveries over the cap would be held by Lambda's own retry queue, whose backoff ignores the deadlines, so the cap must never be reached in the burst (arithmetic in `performance-requirements.md`). | Reserved concurrency of 10; zero throttled invocations in the burst test of REQ-120.5 | Terraform plan review; burst test |
| REQ-131.1 | THE SYSTEM SHALL tag every u1 resource with the project and a teardown policy. Resources billed by the hour (cluster, nodes, Rancher host, public addresses, volumes) go in the lab layer, which teardown removes. The permanent layer, which teardown never touches (Q2), holds the incident table, the dead-letter queue and their alarms, plus the notifier function and the Slack secret, so that dead-letter notices still reach you while the lab is down. | Every resource tagged; the two layers in separate Terraform root modules | Tag scan; Terraform layout review |

## Cost estimate behind REQ-130.1

At about 110 lab hours a month: 15 to 20 working hours a week from `docs/plan.md`, plus idle time before teardown.

| Item | Basis | Estimate |
|---|---|---|
| EKS control plane | US$0.10 an hour | US$11 |
| Two nodes, 8 GiB each | t3.large at about US$0.083 an hour each | US$18 |
| Rancher host | t3.large at about US$0.083 an hour, plus a 30 GiB volume | US$10 |
| Public IPv4 addresses | 3 at US$0.005 an hour | US$2 |
| Managed Prometheus | 2,000 series at 60 s, about 13 million samples | US$1 |
| CloudWatch logs, traces and alarms | REQ-130.2 caps | US$10 |
| Lambda, DynamoDB, SNS, SQS, Secrets Manager | low volume; two secrets at US$0.40 | US$2 |
| AgentCore Runtime and Gateway, Bedrock Haiku 4.5 | short sessions; a few thousand tokens each | US$1 |
| **Total** | | **about US$55** |

Two things change this estimate:
- **Left running.** The same lab running all month costs about US$250, well over the US$150 budget. Until u3 builds the teardown commands and the nightly job, you destroy the lab layer by hand after each session.
- **Grafana.** Amazon Managed Grafana adds about US$9 a month per active editor. Running Grafana in the cluster adds nothing. Infrastructure Design chooses.

## Not in scope here

- The budget and its 50%, 80% and 100% alerts (REQ-130) and the scheduled teardown (REQ-131): u3.
- Model cost per incident (REQ-132): u5, which adds the estimate; u1 records tokens and steps only.
