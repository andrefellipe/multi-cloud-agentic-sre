# Functional specification: u1-walking-skeleton

This is the behavioural specification of the walking skeleton. The skeleton is the thin end-to-end path the team practice requires first: an alert reaches the intake, an incident record exists, an agent session starts, and the agent makes one read through Rancher. This file is the source of truth for the workflows and the incident state machine. The entity model is in `entities.md` and the business rules are in `rules.md`; the diagram and the rules summary at the end are derived from them.

Sources:
- the unit definition in `inception/units-generation/unit-of-work.md` and its story map in `unit-of-work-story-map.md`;
- the requirements in `inception/requirements-analysis/requirements.md`;
- the components in `inception/domain-design/components.md`;
- the contracts in `inception/contract-design/contract-summary.md`;
- your answers in `functional-design-questions.md` (Q1 to Q6).

## Stories this unit implements

From `inception/user-stories/stories.md`, in the unit's order:
- US2.1: provision the lab from a reviewed plan;
- US2.2: reach the cluster through a hardened Rancher;
- US2.3: run the demo app and see its telemetry;
- US2.6: turn an alert into exactly one incident record;
- US3.1: an incident opens an agent session that reads through Rancher.

## Decisions taken in this stage

| Question | Your answer | Where it lands |
|---|---|---|
| Q1. Which severities start a session | `critical` and `warning`, as configuration | BR4.1, BR4.3 |
| Q2. A later alert raises an open incident's severity | A session starts then, once | BR3.4, BR4.2 |
| Q3. How a skeleton incident ends | The session marks it `escalated` after its read; the next alert opens a new incident; nothing posted to Slack | BR3.5, BR3.6, BR5.7, BR5.8 |
| Q4. Where already-seen alerts are recorded | In the incident store, in the same write as the incident change, kept 14 days. On Cosmos DB the Incident, the service marker and the InboundEvent share the partition key `service`, so that write is one transactional batch; the 14 days are an item time-to-live | BR2.2, BR2.3 |
| Q5. How the one read is made | The small-tier model, one fixed instruction, only `k8s_read`, at most 3 steps | BR5.1 to BR5.4 |
| Q6. How the token's limits are proven | Access reviews and a Gateway refusal, with no real write attempt | BR7.1 to BR7.4 |

## Components involved

Of the components in `components.md`, u1 builds or starts:
- EventIntake: the alert path only (webhooks come in u7);
- IncidentLedger: create, attach, advance and the state machine;
- AgentSession: session start and the end write;
- InvestigatorAgent: the one fixed read;
- ToolGovernance: the read-only `k8s_read` target and its policy;
- Notifier: the dead-letter notice only;
- LabInfrastructure and PlatformBundles: the lab, the demo, telemetry and alert rules.

## Workflows

### W1. Receive an alert notification

Actor: EventIntake, calling IncidentLedger. Trigger: a message on the lab topic.

1. Record `received_at`.
2. IF the topic is not the configured lab topic, discard the message and log it (BR1.1). Stop.
3. IF the body cannot be read as a notification, dead-letter it whole with reason `invalid_payload` (BR1.2). Stop.
4. Order the alerts by start time, then fingerprint (BR2.4). For each alert:
   1. IF a required field or label is missing, dead-letter this alert alone and continue with the next (BR1.3).
   2. Keep the needed fields, cut long labels, take the alert's status, and flag a suspect start time (BR1.4, BR1.6, BR1.7).
   3. Compute the idempotency key (BR2.1).
   4. Ask the ledger to apply the alert. The ledger does all of the following in one all-or-nothing write:
      - IF the key is already stored, the alert is a duplicate and adds nothing (BR2.2). Only the recovery checks run on the incident the key points to: a stale incident is escalated with `session_lost`, and an open incident at a session severity with no session gets a new request (BR2.5).
      - IF the alert is resolved, find its incident through the record stored under its firing key, and set `resolved_at` on the matching alert, whatever the incident's status. IF that incident is stale, also escalate it with `session_lost`. With no firing record, record the alert as unmatched (BR3.5).
      - IF the alert is firing and the service has an open incident:
        - IF that incident is stale (`investigating`, session started over 15 minutes ago, no result), escalate it with `session_lost` and create a new incident (BR3.10);
        - otherwise attach the alert, update the severity and count (BR3.3, BR3.4, BR3.9).
      - IF the alert is firing and the service has no open incident, create the incident, its marker and its timestamps (BR3.1, BR3.2, BR4.6).
      - Store the InboundEvent with its outcome and expiry (BR2.2, BR2.3).
   5. IF the write fails, retry it (BR3.8, BR6.1). After 3 failed attempts, dead-letter the alert with reason `store_unavailable`.
   6. IF the incident now needs a session, request one through W2 (BR4.2). IF its severity is below the session severities, stop here (BR4.3).
5. IF anything unexpected fails while an alert is processed, dead-letter that alert with reason `unexpected_error` (BR6.2).

### W2. Request a session

Actor: EventIntake, then AgentSession. Trigger: W1 step 4.6.

1. The ledger sets `session_requested`, only if the incident has no `session_started` and no request in the last 120 seconds (BR4.2).
2. Send a SessionStartRequest (contract C4) to the agent runtime. IF the runtime refuses, retry, up to 3 attempts within 120 seconds (BR4.5).
3. IF every attempt fails, dead-letter the request with reason `session_start_failed`. The incident stays `open`, and the next alert for its service, a repeat of the same alert included, requests again (BR4.5, BR2.5, BR4.2).
4. The runtime accepts the request and starts W3.

### W3. Run the skeleton session

Actor: AgentSession with InvestigatorAgent, through ToolGovernance. Trigger: an accepted SessionStartRequest.

1. Read the incident. IF it is not `open`, or already has `session_started`, ignore the request (BR4.4). Stop.
2. Advance the incident from `open` to `investigating` and set `session_started` in the same write. This write is the session's start time, the one AC3.1.1 measures (BR3.7, BR4.6).
3. Give the small-tier model, named in configuration, one fixed instruction: list the pods in the demo namespace. Give it exactly one tool, `k8s_read`. The instruction carries no incident data (BR5.1, BR5.2, BR5.9).
4. Trace every model call and tool call with the incident ID (BR5.10).
5. Let the model take up to 3 steps (BR5.3). When it calls `k8s_read`, the call goes through the tool gateway (BR9) to the Rancher proxy. Only get, list and watch are allowed, never on Secrets. Each call has a 30-second limit and at most 2 retries (BR5.5).
6. Build the ReadCheck from the tool's response: success, the pod count, and up to 50 pod names; or the kind of error (BR5.6).
7. Choose the ending:
   - the read succeeded: `read_ok`, escalation reason `skeleton_read_done`;
   - the read failed: `read_failed`;
   - the model made no call: `model_made_no_call` (BR5.4);
   - the model could not be called (no Entra token, or Foundry refused the call): `model_unavailable` (BR10.1);
   - the step cap was reached: `step_cap_reached`;
   - anything unexpected: `session_error`.
8. In one write, record the session summary, tokens, steps and the ReadCheck, set the status to `escalated` with its reason and `timestamps.escalated`, and remove the service's marker (BR5.7).
9. Post nothing to Slack (BR5.8).
10. IF the write in step 8 fails after its retries, the incident stays `investigating`, and BR3.10 releases it when the next alert for the service arrives.

### W4. Send the dead-letter notice

Actor: Notifier. Trigger: the dead-letter queue goes from empty to holding items.

1. Build the fixed notice: the queue label, the item count and the oldest item's age. Use no text from any message (BR6.3).
2. Read the Slack webhook URL from Azure Key Vault. Never log, trace or store it (BR6.4).
3. Post it. IF the post fails, retry up to 3 times with capped backoff. IF every attempt fails, log the failure and return without raising; the alert stays visible in Azure Monitor (BR6.5).
4. While items remain, post at most one notice per 5-minute period (BR6.3).

### W5. Replay a dead-lettered item

Actor: you. Trigger: the cause of a dead letter is fixed.

1. IF the item is an alert notification or an alert, send its original message to the intake again. It passes through W1 and its idempotency rules, so a message that was partly applied has no double effect (BR6.6, BR2.2).
2. IF the item is a session start, the ledger first checks that the incident is still non-terminal and has no `session_started`. If so, the SessionStartRequest is sent to the runtime again (W2 step 2), where a second start is refused (BR4.4). Otherwise the replay is dropped and logged with its reason (BR6.6).

## Incident state machine

This is the full lifecycle of the incident record. u1 owns contract C3, so the ledger enforces every transition in this table and refuses any other (BR3.7). u1 uses only the rows marked u1; later units use the rest. They may add transitions as an additive change; removing one is a breaking change that needs an ADR (contract ownership rules).

| From | To | When | Used by |
|---|---|---|---|
| (none) | open | A firing alert arrives for a service with no open incident | u1 |
| open | investigating | The skeleton session starts | u1 |
| investigating | escalated | The skeleton session ends, or a stale session is released | u1 |
| open | triaged | Triage decides `act` | u5 |
| open | closed_no_action | Triage decides `no_action` or `duplicate` | u5 |
| triaged | investigating | The Investigator starts | u5 |
| investigating | pr_open | The Remediator opens the PR | u6 |
| pr_open | awaiting_merge | The Reviewer passes the PR | u6 |
| pr_open | escalated | The Reviewer rejects the PR twice | u6 |
| awaiting_merge | verifying | You merge the PR | u7 |
| awaiting_merge | not_remediated | You close the PR without merging | u7 |
| verifying | recovered | Fleet synced and the alert cleared | u7 |
| verifying | escalated | Recovery failed and the one revert PR is opened | u7 |
| open, triaged, investigating, pr_open, awaiting_merge, verifying | escalated | Session error, budget cap or kill switch | u5 to u7 |

Terminal statuses: `escalated`, `recovered`, `not_remediated`, `closed_no_action` (BR3.6).

```mermaid
stateDiagram-v2
    [*] --> open
    open --> investigating: skeleton session starts - u1
    investigating --> escalated: session ends or stale - u1
    open --> triaged: Triage act - u5
    open --> closed_no_action: Triage no action or duplicate - u5
    triaged --> investigating: Investigator starts - u5
    investigating --> pr_open: PR opened - u6
    pr_open --> awaiting_merge: Reviewer passes - u6
    pr_open --> escalated: two rejections - u6
    awaiting_merge --> verifying: you merge - u7
    awaiting_merge --> not_remediated: you close unmerged - u7
    verifying --> recovered: synced and cleared - u7
    verifying --> escalated: revert opened - u7
    escalated --> [*]
    recovered --> [*]
    not_remediated --> [*]
    closed_no_action --> [*]
```

<!-- Text fallback: An incident starts open. In u1, open goes to investigating when the skeleton session starts, and investigating goes to escalated when the session ends or a stale session is released. Later units add: open to triaged or closed_no_action (u5), triaged to investigating (u5), investigating to pr_open (u6), pr_open to awaiting_merge or escalated (u6), awaiting_merge to verifying or not_remediated (u7), verifying to recovered or escalated (u7). From u5 on, every non-terminal status (open, triaged, investigating, pr_open, awaiting_merge, verifying) may also go to escalated on a session error, budget cap or kill switch; the diagram leaves those edges out for readability. Terminal statuses are escalated, recovered, not_remediated and closed_no_action. -->

## Scenarios

| # | Scenario | Expected behaviour | Rules |
|---|---|---|---|
| S1 | A critical alert fires for a service with no open incident | A new `open` incident within 60 s; a session within 2 min; one `k8s_read` of the demo namespace; incident `escalated` with `skeleton_read_done` and the pod list | BR3.2, BR4.2, BR4.6, BR5.1, BR5.7 |
| S2 | The action group (or Service Bus) delivers the same notification twice | The second delivery changes nothing; the incident shows one alert | BR2.1, BR2.2 |
| S3 | A second alert for the same service arrives while the incident is open | It attaches; no second session | BR3.3, BR4.4 |
| S4 | An `info` alert, then a `warning` alert for the same service | The first is recorded with no session; the second attaches, raises the severity and starts one session | BR4.3, BR3.4, BR4.2 |
| S5 | A resolved notification arrives, usually after the incident was escalated | Its incident is found through the record of its firing alert; `resolved_at` is set on the matching alert; the status does not change | BR3.5, BR3.6 |
| S6 | The incident table rejects writes | 3 attempts, then the alert is in the dead-letter queue and you get the fixed Slack notice | BR6.1, BR6.3 |
| S7 | A notification is not valid JSON | It is dead-lettered whole, with no retries | BR1.2 |
| S8 | One alert in a notification lacks its `service` label | That alert is dead-lettered; the others are processed | BR1.3 |
| S9 | The agent runtime refuses three start attempts | The request is dead-lettered; the incident stays `open`; the next alert for the service, a repeat of the same alert included, requests again | BR4.5, BR2.5, BR4.2 |
| S10 | The Rancher proxy is unreachable | The read records `unreachable`; the incident is escalated with `read_failed` | BR5.5, BR5.6, BR5.7 |
| S11 | The model answers without calling the tool | The incident is escalated with `model_made_no_call` | BR5.4, BR5.7 |
| S12 | The session process dies after starting | The incident stays `investigating`. More than 15 minutes after the session started, the next notification that reaches it escalates it with `session_lost`: a new alert for the service (which also opens a new incident), a repeat of the same alert, or its resolved message | BR3.10, BR2.5, BR3.5 |
| S13 | Two different alerts for one service arrive at the same moment | One incident is created; the other alert attaches to it | BR3.1, BR3.8 |
| S14 | Slack is down, or the webhook secret is missing | The notice is retried, then logged; the alert stays in Azure Monitor; the intake is not affected | BR6.5 |
| S15 | The same firing notification is redelivered after the incident was escalated | Same key, so it adds nothing; the incident is terminal, so the recovery checks find nothing to do; no new incident | BR2.3, BR2.5 |
| S16 | The verification checks the agent's token and the gateway | Every access review answers no; the tool gateway refuses an unlisted tool and logs it; a direct call from the agent's identity to the Rancher target, bypassing the gateway, fails | BR7.1, BR7.2, BR7.3, BR9.2, BR9.3 |
| S17 | The model cannot be called (no Entra token, Foundry refuses, throttles or is unreachable) | The call is retried at most 2 times; then the session ends with `model_unavailable` and the incident is escalated with that reason; no key is ever tried | BR10.1, BR5.7 |

## Skeleton acceptance scenario

This is the end-to-end check the skeleton must pass, following the Bolt plan's expected demo. The command that runs it is chosen with you in Code Generation; this section says what it must show.

1. You set a demo flag out of band to cause a fault.
2. The alert rule fires, the action group delivers it to the intake with its Entra token, and the intake queues it on the lab topic (the Service Bus queue "alerts").
3. The incident record exists, and `record_created` minus `alert_fired` is 60 seconds or less (AC2.6.1).
4. `session_started` minus `alert_fired` is 2 minutes or less (AC3.1.1).
5. The trace for the incident shows one allowed `k8s_read` call, and the ReadCheck succeeded with at least one pod (AC3.1.2).
6. The incident is `escalated` with `skeleton_read_done`.
7. In your terminal, the access reviews with the agent's token all answer no, and the Gateway refuses an unlisted tool and logs it (AC3.1.3, BR7.4).

The duplicate, attach, below-threshold and dead-letter cases (S2, S3, S4, S6) are proven by tests with recorded fixtures, not in the live demo.

## Assumptions

| # | Assumption | Why it is safe for now | Checked when |
|---|---|---|---|
| A-01 | The action group sends the Azure Monitor common alert schema, and the alert's Prometheus labels (alertname, severity, service, cluster, cloud) are in its alert context; the intake normalizes it to the contract C1 shape and derives the fingerprint (BR2.1) | Azure Monitor fixes the schema; the label mapping is ours | Code Generation records a real notification as a test fixture before the mapping is coded |
| A-02 | A resolved notification arriving before its firing one is rare; it is recorded as unmatched, and the later firing one opens an incident | The action group and Service Bus do not guarantee order, but the two are minutes apart in practice | Replay tests |
| A-03 | Reopening is not defined in u1; REQ-034's "reopened" case has no trigger yet | Terminal incidents are final in u1 (Q3) | A later unit defines it if needed |
| A-04 | The demo namespace is `otel-demo` | It is a setting; PlatformBundles in u1 fixes the real name | Code Generation |
| A-05 | `k8s_read` is served by `rancher-ai-mcp` or by the generic Kubernetes MCP server through the Rancher proxy, behind the tool gateway | This design is the same either way (contract C9) | The gateway spike (BR9.1) and its ADR, which also reviews ADR-0002 |
| A-06 | Severity values are `critical`, `warning` and `info` | The alert rules are written in u1 | Code Generation |
| A-07 | Azure Monitor does not re-send a still-firing alert, so the recovery sweep (every 5 minutes) bounds how long a stuck incident waits for release or a session retry (BR2.5) | A new alert or a resolved message releases it sooner | Infrastructure Design confirms the sweep's schedule |

## Left to later stages

- **Infrastructure Design (u1):** where Rancher's TLS certificate comes from, which sign-in provider gives single sign-on with MFA, and the allow-listed address ranges (BR8.3).
- **Infrastructure Design (u1):** where the access review runs, and how it reaches the agent's token without the coding agent reading it (BR7.4).
- **Infrastructure Design (u1):** the recovery sweep's schedule, which bounds the recovery in BR2.5 (assumption A-07).
- **NFR stages (u1):** the defaults set here, such as the 14-day key expiry, the 15-minute stale window and the 5-minute notice period, can be tuned.
- **Code Generation (u1):** you choose the verification command for the skeleton checkpoint.

## Entity relationships (derived from entities.md)

```mermaid
erDiagram
    AlertNotification ||--|{ AlertPayload : contains
    InboundEvent }o--o| Incident : "affected"
    Incident ||--|{ AlertRef : holds
    Incident ||--|| IncidentTimestamps : has
    OpenIncidentMarker |o--|| Incident : "points to"
    Incident ||--o| SessionSummary : keeps
    Incident ||--o| ReadCheck : keeps
    Session }o--|| Incident : "works on"
    Session ||--o{ ToolCallRecord : makes
```

<!-- Text fallback: An AlertNotification contains one or more AlertPayloads. Each InboundEvent affected zero or one Incident. An Incident holds one or more AlertRefs and one IncidentTimestamps, and keeps zero or one SessionSummary and zero or one ReadCheck. An OpenIncidentMarker points to exactly one Incident, and an Incident has at most one marker. Many Sessions may work on one Incident (u1 runs at most one), and each Session makes zero or more ToolCallRecords. -->

## Rules summary (derived from rules.md)

- **BR1, intake acceptance:** only the lab topic; unreadable notifications and bad alerts are dead-lettered, never dropped; five labels kept, long values cut; suspect start times flagged.
- **BR2, idempotency:** one key per alert notification, stored with the incident change in one write, kept 14 days; fixed processing order; a repeat adds nothing but still frees a stuck incident or retries its session start.
- **BR3, incident lifecycle:**
  - one open incident per service;
  - a new firing alert creates an incident; a further alert attaches to it;
  - the highest severity wins;
  - resolved notifications find their incident through the firing record and are only recorded;
  - terminal statuses are final;
  - writes are conditional, at most 100 alerts are listed, and stale sessions are released by any notification that reaches them.
- **BR4, session start:**
  - critical and warning start sessions;
  - a severity rise starts one;
  - one session per incident;
  - failed starts are kept and retried by the next alert;
  - timestamps follow the triggering alert.
- **BR5, the skeleton session:**
  - the model makes one read with one tool, takes no incident text, and has at most 3 steps;
  - the evidence comes from the tool response;
  - every session ends escalated, and nothing is posted.
- **BR6, dead letters:** no lost alert; one fixed notice per period; the webhook URL stays in Azure Key Vault; a failed notice never breaks the caller; replay is safe.
- **BR9, tool gateway:** the spike picks the product only if it passes the go/no-go criteria (one tool denied, kill switch within 60 s, no tool reachable around it, Rancher reads work), with contract C9's fallback; unlisted tools are denied and logged.
- **BR10, keyless model access:** Claude on Foundry with the managed identity's Entra token only, key authentication off; only the Azure-hosted, US data-zone deployments, Haiku 5.5 for the skeleton.
- **BR7, denial proof:** access reviews and a Gateway refusal; no real write attempt; run only where the token already is.
- **BR8, lab platform:** no NAT gateway; standard-support Kubernetes; human-applied Terraform; hardened Rancher; Fleet from main; flags in Git; labelled telemetry and alert rules.
