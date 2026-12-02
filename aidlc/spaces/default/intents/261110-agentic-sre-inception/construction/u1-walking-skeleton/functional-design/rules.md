# Business rules: u1-walking-skeleton

The business rules for the walking skeleton. The YAML block below is the source of truth; the table after it is a summary.

Sources:
- the unit definition in `inception/units-generation/unit-of-work.md` and its story map in `unit-of-work-story-map.md`;
- the acceptance criteria in `inception/user-stories/stories.md`;
- the requirements in `inception/requirements-analysis/requirements.md`;
- the components in `inception/domain-design/components.md` and the ADRs in `inception/domain-design/decisions.md`;
- the contracts in `inception/contract-design/contract-summary.md`;
- your answers in `functional-design-questions.md`, cited as `[Q1]` to `[Q6]`.

Entities are defined in `entities.md`; the workflows and the incident state machine are in `functional-spec.md`.

```yaml
rules:
  # BR1. Intake: acceptance and validation
  - id: BR1.1
    statement: Only notifications from the configured lab topic are processed.
    category: authorization
    applies_to: AlertNotification
    trigger: a notification arrives at the intake
    logic: The lab topic is the Service Bus queue "alerts". The intake webhook puts a notification on it only after validating an Entra token from the lab's alert action group identity; a request without a valid token gets 401 and is logged, and nothing is queued. IF a queued notification's topic is not the configured lab topic THEN discard it, log the topic, and count it as rejected.
    violation: discarded and logged; no incident change, no dead-letter item
    source: [REQ-030, ADR-003, C1]
  - id: BR1.2
    statement: A notification that cannot be read is kept whole in the dead-letter queue without retries.
    category: validation
    applies_to: AlertNotification
    trigger: a notification arrives from the lab topic
    logic: IF the body is not valid JSON, or lacks status or a non-empty alerts list (contract C1) THEN move it whole to the dead-letter queue with reason invalid_payload.
    violation: dead-lettered; the dead-letter notice follows by BR6.3
    source: [REQ-033, REQ-140, C1]
  - id: BR1.3
    statement: Each alert in a readable notification is handled on its own; one bad alert never blocks the others.
    category: validation
    applies_to: AlertPayload
    trigger: a readable notification is processed
    logic: IF an alert lacks its fingerprint, its start time, or any of the labels alertname, severity, service, cluster or cloud THEN dead-letter that alert alone with reason invalid_payload, and process the rest.
    violation: the bad alert is dead-lettered; the others continue
    source: [REQ-140, C1]
  - id: BR1.4
    statement: Only the fields the skeleton needs are kept, and long values are cut.
    category: validation
    applies_to: AlertPayload
    trigger: an alert is read
    logic: Keep the fingerprint, start time, status and the labels alertname, severity, service, cluster and cloud. Drop annotations and every other label. IF a kept label is longer than 256 characters THEN cut it to 256 and name it in truncated_labels.
    violation: none; values are trimmed, not rejected
    source: [C1, REQ-030]
  - id: BR1.5
    statement: Service names are opaque and compared exactly.
    category: constraint
    applies_to: AlertPayload.service, Incident.service
    trigger: an alert is matched to an incident
    logic: Compare service values character for character, keeping case and spacing; never normalize them.
    violation: not applicable
    source: [REQ-031]
  - id: BR1.6
    statement: An alert's status is its own status, or the notification's when it has none.
    category: calculation
    applies_to: AlertPayload.status
    trigger: an alert is read
    logic: IF the alert carries a status THEN use it ELSE use the notification's status.
    violation: not applicable
    source: [C1]
  - id: BR1.7
    statement: An implausible start time is kept but flagged and left out of latency figures.
    category: validation
    applies_to: AlertRef.starts_at
    trigger: an alert is recorded
    logic: IF the start time is more than 5 minutes after the intake received it, or earlier than 2000-01-01 THEN record it with starts_at_suspect set to true.
    violation: flagged; latency reports skip suspect values
    source: [REQ-121, REQ-120]

  # BR2. Idempotency
  - id: BR2.1
    statement: Each alert notification has one idempotency key.
    category: calculation
    applies_to: InboundEvent.idempotency_key
    trigger: an alert is read
    logic: key = sha256 of fingerprint, start time and status (contract C1). Azure Monitor's common alert schema carries no Prometheus fingerprint, so the intake derives it when normalizing: fingerprint = sha256 of the alert rule's resource ID plus the alert's Prometheus labels, sorted by name. The same alert's firing and resolved notifications therefore share it.
    violation: not applicable
    source: [REQ-032, REQ-141, C1]
  - id: BR2.2
    statement: An alert whose key is already stored adds nothing to any incident; the key is stored in the same all-or-nothing write as the change it caused.
    category: constraint
    applies_to: InboundEvent, Incident
    trigger: an alert is applied
    logic: IF an InboundEvent with this key exists THEN the alert is a duplicate; it adds no alert and changes no severity or timestamp, and only the recovery checks of BR2.5 run ELSE write the InboundEvent together with the incident change, so either both are saved or neither is.
    violation: a duplicate adds nothing and is logged as a duplicate
    source: [REQ-032, REQ-141, Q4]
  - id: BR2.3
    statement: Keys are kept for 14 days.
    category: policy
    applies_to: InboundEvent.expires_at
    trigger: an InboundEvent is written
    logic: expires_at = received_at + idempotency_ttl_days (default 14), enforced by the Cosmos DB item time-to-live set on the InboundEvent item. Within that window a redelivered notification changes nothing.
    violation: not applicable
    source: [REQ-141, Q4]
  - id: BR2.4
    statement: Alerts in one notification are applied in a fixed order.
    category: constraint
    applies_to: AlertNotification.alerts
    trigger: a readable notification is processed
    logic: Apply alerts in order of start time, then fingerprint.
    violation: not applicable
    source: [REQ-031, REQ-032]
  - id: BR2.5
    statement: A repeated alert, or the recovery sweep, frees a stuck incident or retries its session start.
    category: policy
    applies_to: Incident
    trigger: a duplicate alert arrives (BR2.2), or the recovery sweep runs (every recovery_sweep_minutes, default 5)
    logic: Find the incident the stored key points to (for the sweep, every incident in open or investigating). IF that incident is stale (BR3.10) THEN escalate it with reason session_lost. ELSE IF it is open, at a session severity, with no session_started and no request in the last session_start_deadline_seconds THEN request a session (BR4.2). Otherwise nothing changes. Azure Monitor sends a firing alert once and does not repeat it, so the sweep, a timer-triggered Azure Function, bounds how long a stuck incident waits.
    violation: not applicable
    source: [REQ-034, REQ-140, Q3]

  # BR3. Incident grouping and lifecycle (contract C3, owned by u1)
  - id: BR3.1
    statement: A service has at most one non-terminal incident at a time.
    category: constraint
    applies_to: OpenIncidentMarker, Incident
    trigger: an incident is created, or becomes terminal
    logic: Create the service's OpenIncidentMarker only if none exists, in the same all-or-nothing write that creates the incident. Remove it in the same write that makes the incident terminal.
    violation: a second create for the same service fails its condition and becomes an attach (BR3.3)
    source: [REQ-031, C3]
  - id: BR3.2
    statement: A firing alert for a service with no non-terminal incident creates a new incident.
    category: policy
    applies_to: Incident
    trigger: a firing alert with a new key arrives
    logic: IF the service has no OpenIncidentMarker THEN create an incident with status open, this alert, and its timestamps (BR4.6), plus the marker and the InboundEvent with outcome created.
    violation: not applicable
    source: [REQ-030, REQ-121]
  - id: BR3.3
    statement: A firing alert for a service with a non-terminal incident attaches to it.
    category: policy
    applies_to: Incident
    trigger: a firing alert with a new key arrives
    logic: IF the service has an OpenIncidentMarker THEN add the alert to that incident and write the InboundEvent with outcome attached. Attaching never starts a second session (BR4.4).
    violation: not applicable
    source: [REQ-031]
  - id: BR3.4
    statement: An incident's severity is the highest severity among its alerts.
    category: calculation
    applies_to: Incident.severity
    trigger: an alert is added to an incident
    logic: Rank severities by severity_order (critical, then warning, then info). A value not in that list ranks below info and is flagged on the incident. severity = the highest-ranked alert severity.
    violation: not applicable
    source: [REQ-035, Q2]
  - id: BR3.5
    statement: A resolved notification finds its incident through the stored record of its firing alert, records the resolution, and never changes the incident's status in u1.
    category: policy
    applies_to: AlertRef.resolved_at
    trigger: an alert with status resolved and a new key arrives
    logic: Compute the firing key from the same fingerprint and start time with status firing (BR2.1), and read the InboundEvent stored under it. IF it exists THEN set resolved_at on the matching alert of the incident it points to, whatever that incident's status, and write the InboundEvent with outcome resolved_recorded; IF that incident is stale (BR3.10), also escalate it with reason session_lost. IF the alert is not listed because of BR3.9, only the InboundEvent is written. ELSE (no firing record, for example after 14 days) create nothing and write the InboundEvent with outcome resolved_unmatched.
    violation: not applicable
    source: [Q3, C1]
  - id: BR3.6
    statement: Terminal statuses are final in u1.
    category: constraint
    applies_to: Incident.status
    trigger: any status change
    logic: escalated, recovered, not_remediated and closed_no_action are terminal. A terminal incident never changes status again in u1, and the next firing alert with a new key for its service creates a new incident. Setting resolved_at on a terminal incident's alert (BR3.5) is not a status change and is allowed.
    violation: refused with TransitionNotAllowed
    source: [Q3, REQ-031, C3]
  - id: BR3.7
    statement: Status changes follow the incident state machine.
    category: constraint
    applies_to: Incident.status
    trigger: any status change
    logic: IF the transition is not in the state machine in functional-spec.md THEN refuse it.
    violation: refused with TransitionNotAllowed; the caller logs it
    source: [C3, ADR-002]
  - id: BR3.8
    statement: No incident change is silently lost when two writers act at once.
    category: constraint
    applies_to: Incident.version
    trigger: any incident write
    logic: Every write is conditional on the version read. IF the condition fails THEN re-read and re-apply, up to 3 times, then treat as store_unavailable (BR6.1).
    violation: retried; finally dead-lettered
    source: [REQ-031, C3]
  - id: BR3.9
    statement: An incident lists at most 100 alerts.
    category: constraint
    applies_to: Incident.alerts
    trigger: an alert is attached
    logic: IF the incident already lists 100 alerts THEN increase alert_count without listing the new alert; its key is still stored.
    violation: not applicable
    source: [REQ-031]
  - id: BR3.10
    statement: An incident whose session died without a result is released by the next notification that reaches it.
    category: policy
    applies_to: Incident
    trigger: a new firing alert for its service (BR3.3), a repeated alert (BR2.5) or a resolved notification (BR3.5) reaches an incident that is investigating
    logic: The incident is stale IF its session started more than stale_session_minutes ago (default 15) and has no ended result. A stale incident is marked escalated with reason session_lost, and its marker is removed, in one all-or-nothing write. IF the notification was a new firing alert, the same write also creates a new incident for it.
    violation: not applicable
    source: [Q3, REQ-034]

  # BR4. Session start
  - id: BR4.1
    statement: Critical and warning alerts start sessions by default; the list is configuration.
    category: policy
    applies_to: SkeletonSettings.session_severities
    trigger: start-up
    logic: session_severities defaults to critical and warning.
    violation: not applicable
    source: [REQ-035, Q1]
  - id: BR4.2
    statement: An incident at a session severity that has no session gets one.
    category: policy
    applies_to: Incident, SessionStartRequest
    trigger: an alert is recorded on a non-terminal incident
    logic: IF the incident's severity is in session_severities AND it has no session_started AND no session was requested in the last session_start_deadline_seconds THEN set session_requested and send a SessionStartRequest. This covers a new incident, a severity rise on an open incident, and a retry after a failed start.
    violation: not applicable
    source: [REQ-034, Q2]
  - id: BR4.3
    statement: Alerts below the session severities are recorded without a session.
    category: policy
    applies_to: Incident
    trigger: an alert is recorded
    logic: IF the incident's severity is not in session_severities THEN record the alert only.
    violation: not applicable
    source: [REQ-035, Q1]
  - id: BR4.4
    statement: An incident gets at most one incident session in u1.
    category: constraint
    applies_to: Session
    trigger: a SessionStartRequest arrives
    logic: IF the incident already has session_started, or a live session of the same kind THEN ignore the request.
    violation: ignored and logged
    source: [REQ-034, C4]
  - id: BR4.5
    statement: A session start that keeps failing is kept, not lost.
    category: policy
    applies_to: SessionStartRequest, DeadLetterItem
    trigger: the runtime does not accept a start
    logic: Retry up to session_start_attempts (3) within session_start_deadline_seconds (120). IF all fail THEN dead-letter the request with reason session_start_failed; the incident stays open, and the next alert for its service, a repeat of the same alert included (BR2.5), requests again (BR4.2).
    violation: dead-lettered; notice by BR6.3
    source: [REQ-034, REQ-140, C4]
  - id: BR4.6
    statement: The latency timestamps are measured from the alert that made the incident need a session.
    category: calculation
    applies_to: IncidentTimestamps
    trigger: an incident is created, or its severity reaches a session severity
    logic: The triggering alert is the first alert that put the incident at a session severity, or the first alert when none has. alert_fired = its start time; record_created = when it was recorded, by creation or attach. WHEN a severity rise makes a later alert the triggering alert, alert_fired and record_created are replaced by that alert's values; the incident's created_at and each alert's own starts_at and recorded_at keep the earlier values. session_requested is set when the intake sends the first SessionStartRequest. session_started is set by the session itself, in the write that advances the incident from open to investigating (functional-spec.md, W3 step 2).
    violation: not applicable
    source: [REQ-121, REQ-030, REQ-034]

  # BR5. The skeleton session
  - id: BR5.1
    statement: The skeleton session makes one read, chosen by the model, with one tool.
    category: policy
    applies_to: Session
    trigger: a session starts
    logic: Give the small-tier model one fixed instruction, to list the pods in demo_namespace, and exactly one tool, k8s_read.
    violation: not applicable
    source: [REQ-050, Q5]
  - id: BR5.2
    statement: The model receives no incident text.
    category: constraint
    applies_to: Session
    trigger: a session starts
    logic: The instruction is fixed and carries no alert label, annotation, service name or other incident data.
    violation: not applicable
    source: [REQ-054, Q5]
  - id: BR5.3
    statement: The session stops after a few steps.
    category: constraint
    applies_to: Session.steps_used
    trigger: each model step
    logic: IF steps_used reaches skeleton_step_cap (3) without a successful read THEN end the session with step_cap_reached.
    violation: session ends; incident escalated (BR5.7)
    source: [REQ-101, Q5]
  - id: BR5.4
    statement: A model that makes no tool call is a failed session.
    category: policy
    applies_to: Session
    trigger: the model returns without calling k8s_read
    logic: End the session with model_made_no_call.
    violation: session ends; incident escalated (BR5.7)
    source: [Q5]
  - id: BR5.5
    statement: Every tool call goes through the Gateway, with read-only verbs and a time limit.
    category: authorization
    applies_to: ToolCallRecord
    trigger: the model calls a tool
    logic: The call goes to the tool gateway chosen by the spike (BR9); k8s_read allows get, list and watch only, and never Secrets. Each call times out after 30 seconds and a read is retried at most 2 times.
    violation: a timeout or refusal is recorded on the read (BR5.6)
    source: [REQ-050, REQ-102, C9]
  - id: BR5.6
    statement: The read evidence comes from the tool's response, never from the model's text.
    category: policy
    applies_to: ReadCheck
    trigger: k8s_read returns or fails
    logic: Record succeeded, item_count and up to 50 pod names in name order from the tool response, or the error_kind. Names are stored as data and never interpreted.
    violation: not applicable
    source: [REQ-050, REQ-054]
  - id: BR5.7
    statement: Every skeleton session ends by escalating its incident to you.
    category: policy
    applies_to: Incident
    trigger: the session ends, whether the read succeeded or not
    logic: In one write, record the session summary, tokens, steps and the ReadCheck, set status escalated with the matching escalation_reason, set timestamps.escalated, and remove the service's marker.
    violation: IF this write fails after retries THEN the incident stays investigating and BR3.10 releases it later
    source: [REQ-034, Q3, ADR-007]
  - id: BR5.8
    statement: Nothing is posted to Slack when a skeleton incident is escalated.
    category: policy
    applies_to: Notifier
    trigger: an incident is escalated in Phase 1
    logic: Post nothing. Escalation messages arrive with the output sanitizer (u4).
    violation: not applicable
    source: [ADR-006, Q3]
  - id: BR5.9
    statement: The model is named in configuration, not code.
    category: constraint
    applies_to: SkeletonSettings.skeleton_model_id
    trigger: start-up
    logic: Read skeleton_model_id from configuration; a missing value stops start-up with an error naming it.
    violation: start-up error
    source: [REQ-106]
  - id: BR5.10
    statement: Every model and tool call is traced with the incident ID.
    category: policy
    applies_to: Session
    trigger: each model or tool call
    logic: Emit a trace span carrying the incident ID for every model call and tool call.
    violation: not applicable
    source: [REQ-104]

  # BR6. Dead letters and the Phase 1 notice
  - id: BR6.1
    statement: An alert the ledger cannot store is kept in the dead-letter queue.
    category: policy
    applies_to: DeadLetterItem
    trigger: a ledger write fails
    logic: Retry up to ledger_write_attempts (3) with jittered backoff. IF all fail THEN dead-letter the alert with reason store_unavailable.
    violation: dead-lettered; notice by BR6.3
    source: [REQ-033, REQ-140, C3]
  - id: BR6.2
    statement: An unexpected processing error dead-letters the alert instead of dropping it.
    category: policy
    applies_to: DeadLetterItem
    trigger: any unexpected error while an alert is processed
    logic: Dead-letter the alert with reason unexpected_error and log the error class, never the message content.
    violation: dead-lettered
    source: [REQ-140]
  - id: BR6.3
    statement: You are told when work lands in the dead-letter queue, with a fixed message and no alert content.
    category: policy
    applies_to: DeadLetterNotice
    trigger: the dead-letter queue goes from empty to holding items
    logic: Post one DeadLetterNotice per alarm period (default 5 minutes) while items remain, carrying only the queue label, the message count and the oldest item's age.
    violation: not applicable
    source: [REQ-033, ADR-006, C7]
  - id: BR6.4
    statement: The Slack webhook URL is read from Azure Key Vault when needed and never written anywhere else.
    category: constraint
    applies_to: Notifier
    trigger: a notice is sent
    logic: Read the URL from the secret store at send time; never log, trace or store it.
    violation: not applicable
    source: [REQ-103]
  - id: BR6.5
    statement: A failed notice never breaks the caller.
    category: policy
    applies_to: Notifier
    trigger: a Slack post fails
    logic: Retry up to notifier_attempts (3) with capped backoff. IF all fail THEN log the failure and return without raising; the dead-letter alert stays visible in Azure Monitor.
    violation: logged
    source: [REQ-091, C7]
  - id: BR6.6
    statement: A dead-lettered item can be replayed without double effects.
    category: policy
    applies_to: DeadLetterItem
    trigger: you replay an item after fixing its cause
    logic: IF the item is an alert_notification or alert THEN it passes through the intake again (W1), so idempotency (BR2.2) prevents double effects. IF it is a session_start THEN the ledger first checks that the incident is still non-terminal with no session_started; if so the SessionStartRequest is sent to the runtime again (W2 step 2), where BR4.4 refuses a second start; otherwise the replay is dropped and logged.
    violation: a dropped replay is logged with its reason
    source: [REQ-140, REQ-141, C4]

  # BR7. Proof that the agent cannot write (Q6)
  - id: BR7.1
    statement: The agent's Rancher identity is refused every write and every Secret read.
    category: authorization
    applies_to: DenialCheckResult.access_reviews
    trigger: the skeleton verification runs
    logic: Access reviews with the agent's token must answer no for each of 8 checks, in the demo namespace and again cluster-wide, 16 answers in all. The 8 checks are delete, patch and create on pods; delete and patch on deployments; and get, list and watch on Secrets.
    violation: any yes fails the verification
    source: [REQ-050, REQ-102, Q6]
  - id: BR7.2
    statement: The Gateway refuses a tool that is not in its catalogue, and logs it.
    category: authorization
    applies_to: DenialCheckResult.gateway_refusal
    trigger: the skeleton verification runs
    logic: A call to a tool name absent from the catalogue must return decision denied with reason not_in_catalogue, and a denial log entry must exist.
    violation: an allowed call, or a missing log entry, fails the verification
    source: [REQ-102, C9, Q6]
  - id: BR7.3
    statement: The proof changes nothing and reveals nothing.
    category: policy
    applies_to: DenialCheckResult
    trigger: the skeleton verification runs
    logic: Use access reviews and the Gateway refusal only. Make no real write attempt and no Secret read.
    violation: not applicable
    source: [Q6]
  - id: BR7.4
    statement: The access review runs only where the agent's token already is.
    category: constraint
    applies_to: DenialCheckResult
    trigger: the skeleton verification runs
    logic: The coding agent's read-only role may not read secret values (REQ-013), so the access review runs in your terminal or inside the lab, never in the coding agent's session.
    violation: not applicable
    source: [REQ-013, REQ-103]

  # BR8. Lab platform constraints
  - id: BR8.1
    statement: The lab virtual network has no NAT gateway, and AKS runs a Kubernetes version in standard support, in East US 2.
    category: constraint
    applies_to: LabInfrastructure
    trigger: a Terraform plan is proposed
    logic: The plan must show zero azurerm_nat_gateway resources, the AKS cluster in East US 2, and a Kubernetes version in AKS standard support (not long-term support).
    violation: the PR is not mergeable until fixed
    source: [REQ-020]
  - id: BR8.2
    statement: Lab cloud resources change only through a reviewed plan that you apply.
    category: policy
    applies_to: LabInfrastructure
    trigger: any change to lab cloud resources
    logic: A Terraform plan is proposed in a PR; CI plans with a read-only role through GitHub OIDC; you apply from the merged main. Nobody else applies.
    violation: not applicable
    source: [REQ-020, REQ-152]
  - id: BR8.3
    statement: Rancher answers only over TLS, only to allow-listed addresses, and only after single sign-on with MFA.
    category: authorization
    applies_to: LabInfrastructure (Rancher host)
    trigger: any connection to Rancher
    logic: IF the source is not allow-listed, or the connection is not TLS, or the login has no MFA THEN refuse it.
    violation: refused
    source: [REQ-021]
  - id: BR8.4
    statement: The cluster changes only through Fleet from main.
    category: policy
    applies_to: PlatformBundles
    trigger: a commit lands on main under platform/
    logic: Fleet deploys the bundles to clusters labelled cloud=azure and reports them Ready at that commit.
    violation: a bundle not Ready is reported by Fleet
    source: [REQ-022]
  - id: BR8.5
    statement: The demo's base flag values live in Git, and the running values match them after each sync.
    category: constraint
    applies_to: FlagSetting
    trigger: Fleet syncs the demo bundle
    logic: The running flag values equal the base values in Git.
    violation: a mismatch is drift, visible in Fleet
    source: [REQ-023]
  - id: BR8.6
    statement: All telemetry carries the cluster and cloud labels and reaches its stores and the dashboard.
    category: constraint
    applies_to: PlatformBundles (Collector)
    trigger: the Collector exports telemetry
    logic: Every series and record carries cluster and cloud=azure; metrics go to Azure Monitor managed Prometheus, logs and traces to Log Analytics, and one Azure Managed Grafana dashboard shows them.
    violation: not applicable
    source: [REQ-024]
  - id: BR8.7
    statement: Every alert rule carries the five required labels and reaches only the lab topic.
    category: constraint
    applies_to: AlertRule
    trigger: an alert rule is defined
    logic: Each rule sets alertname, severity, service, cluster and cloud, and routes to the lab's alert action group, whose Entra identity is the only one the intake accepts (BR1.1).
    violation: a rule without these labels is rejected in review
    source: [REQ-030, ADR-003, C1]

  # BR9. The tool gateway and its spike (US3.11, added 2026-12-01 for ADR-0013)
  - id: BR9.1
    statement: The gateway product is chosen only by passing the spike's go/no-go criteria.
    category: policy
    applies_to: ToolCatalogue
    trigger: B1 PR 0, before any other agent work
    logic: A candidate passes only if one tool is denied while others work, by policy alone; the kill switch denies every tool within 60 seconds, measured; a Foundry hosted agent cannot reach a tool target except through the gateway; and the Rancher read-only Kubernetes tools work through it. The result and the chosen product are recorded in an ADR.
    violation: IF no candidate passes THEN try Azure Container Apps for the agents, then the next gateway product; IF none passes, stop agent work and record an ADR (contract C9)
    source: [REQ-109, REQ-100, AC3.11.1, C9]
  - id: BR9.2
    statement: An agent cannot reach a tool except through the gateway.
    category: authorization
    applies_to: Session
    trigger: the agent's identity calls a tool target directly
    logic: Tool credentials (the Rancher token) are readable in Key Vault only by the gateway's identity, and the tool targets accept calls only from the gateway; a direct call from the agent's network identity fails.
    violation: the direct call fails and the verification records it as a failed check
    source: [REQ-109, REQ-102, REQ-103, AC3.11.2, C9]
  - id: BR9.3
    statement: The gateway denies and logs any tool not in its catalogue.
    category: authorization
    applies_to: ToolCatalogue
    trigger: an agent calls a tool not in the catalogue
    logic: Deny the call and log it with the incident ID; the agent receives the deny response from contract C9.
    violation: not applicable
    source: [REQ-109, REQ-102, AC3.11.2]

  # BR10. Keyless model access (US3.10, added 2026-12-01 for ADR-0013)
  - id: BR10.1
    statement: The session calls Claude only with an Entra token from its managed identity.
    category: authorization
    applies_to: Session
    trigger: each model call
    logic: Get the token with the scope https://ai.azure.com/.default (Microsoft's "Use Claude models in Foundry" page; the scope the 2026-12-01 model test used successfully) from the managed identity and call the Foundry deployment named in configuration. No API key exists in code, configuration or the environment, and the lab's Foundry resource has key authentication turned off. A refused, throttled or unreachable model call is retried at most 2 times with capped backoff inside the step cap; after that the session ends with model_unavailable.
    violation: a key call is refused by Foundry; a missing token fails the session with model_unavailable
    source: [REQ-107, AC3.10.1, AC3.10.2]
  - id: BR10.2
    statement: Only Azure-hosted, US data-zone deployments are used.
    category: constraint
    applies_to: SkeletonSettings.skeleton_model_id
    trigger: start-up
    logic: The configured deployment must be one of the Terraform-declared Claude deployments (Haiku 5.5, Sonnet 5.5, Opus 5.5; version 2, Data Zone Standard). The skeleton uses the small tier, Haiku 5.5.
    violation: start-up stops with an error naming the setting
    source: [REQ-108, REQ-106, AC3.10.1, AC3.10.3]
```

## Summary

| Group | Rules | What they settle |
|---|---|---|
| BR1 Intake acceptance | BR1.1 to BR1.7 | Lab topic only; bad notifications and bad alerts are dead-lettered, never dropped; only five labels kept; suspect start times flagged |
| BR2 Idempotency | BR2.1 to BR2.5 | One key per alert notification, stored with the incident change in one write, kept 14 days (Q4); a repeat adds nothing but still frees a stuck incident or retries its session start |
| BR3 Incident lifecycle | BR3.1 to BR3.10 | One open incident per service; attach; severity ranking; resolved notifications found through their firing record and recorded only; terminal is final; conditional writes; stale sessions released by any notification that reaches them |
| BR4 Session start | BR4.1 to BR4.6 | Critical and warning start sessions (Q1); a severity rise starts one (Q2); one session per incident; failed starts kept; latency timestamps |
| BR5 Skeleton session | BR5.1 to BR5.10 | The model makes one read with one tool (Q5); no incident text to the model; evidence from the tool response; every session ends escalated, with nothing posted (Q3) |
| BR6 Dead letters and notice | BR6.1 to BR6.6 | No lost alert; one fixed-template notice per alarm period; secret URL custody; replay is safe |
| BR7 Denial proof | BR7.1 to BR7.4 | Access reviews and a Gateway refusal, with no real write attempt (Q6) |
| BR9 Tool gateway | BR9.1 to BR9.3 | The spike's go/no-go criteria and fallback; no tool reachable around the gateway; unlisted tools denied and logged |
| BR10 Keyless model access | BR10.1 to BR10.2 | Entra token only, key auth off; only the Azure-hosted, US data-zone deployments |
| BR8 Lab platform | BR8.1 to BR8.7 | No NAT, current Kubernetes, human-applied Terraform, hardened Rancher, Fleet from main, flags in Git, labelled telemetry, labelled alert rules |
