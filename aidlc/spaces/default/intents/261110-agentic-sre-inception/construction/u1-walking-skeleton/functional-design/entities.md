# Entities: u1-walking-skeleton

The entity model for the walking skeleton. The YAML block below is the source of truth; the summary after it is for reading.

Sources:
- the unit definition in `inception/units-generation/unit-of-work.md` and its stories in `unit-of-work-story-map.md`;
- the acceptance criteria in `inception/user-stories/stories.md` (US2.1, US2.2, US2.3, US2.6, US3.1);
- the requirements in `inception/requirements-analysis/requirements.md`;
- the entity ownership in `inception/domain-design/components.md`;
- the contracts C1, C3, C4, C5, C7 and C9 in `inception/contract-design/contract-summary.md`;
- your answers in `functional-design-questions.md` (Q1 to Q6).

u1 owns contract C3 (the incident record), so the Incident entity is defined here in full, including fields that later units fill. Fields marked `additive` are new optional fields, which the contract's ownership rules allow within a phase.

```yaml
entities:
  - name: AlertNotification
    kind: value object (inbound message, contract C1)
    owner: EventIntake
    description: One notification from the Azure Monitor managed Prometheus alert rules, delivered by the lab's action group to the intake and queued on the lab topic (the Service Bus queue "alerts"). It holds one or more alerts. It is never stored whole, except inside a dead-letter item.
    attributes:
      - {name: topic, type: string, required: true, constraints: "the Service Bus queue the message was received from (set by the consumer from its binding, not read from the payload); must equal the configured lab topic (BR1.1)"}
      - {name: delivery_id, type: string, required: true, constraints: "the message ID given by Service Bus; opaque"}
      - {name: notification_status, type: enum, required: true, allowed_values: [firing, resolved]}
      - {name: alerts, type: list of AlertPayload, required: true, min: 1}
      - {name: received_at, type: instant (UTC), required: true, constraints: "set by the intake on receipt"}
    relationships:
      - {to: AlertPayload, cardinality: "1 to many", direction: "notification contains alerts"}

  - name: AlertPayload
    kind: value object (one alert inside a notification, contract C1)
    owner: EventIntake
    description: One alert as delivered. Only the fields below are read; annotations and every other label are dropped on receipt (BR1.4).
    attributes:
      - {name: fingerprint, type: string, required: true, constraints: "opaque; case and length kept"}
      - {name: starts_at, type: instant (UTC), required: true}
      - {name: status, type: enum, required: false, allowed_values: [firing, resolved], constraints: "falls back to notification_status when absent (BR1.6)"}
      - {name: alertname, type: string, required: true, max: 256}
      - {name: severity, type: string, required: true, max: 256, constraints: "ranked by BR3.4; values other than critical, warning and info rank lowest and are flagged"}
      - {name: service, type: string, required: true, max: 256, constraints: "opaque; compared exactly (BR1.5)"}
      - {name: cluster, type: string, required: true, max: 256}
      - {name: cloud, type: string, required: true, max: 256}

  - name: InboundEvent
    kind: entity
    owner: EventIntake (key derivation); stored by IncidentLedger in the same all-or-nothing write as the incident change it caused (Q4)
    description: The record that one alert notification was already applied. Its existence makes a redelivery add nothing (BR2.2). The record stored under an alert's firing key is also how a later resolved notification finds that alert's incident (BR3.5), and how a repeated alert finds the incident to check for recovery (BR2.5).
    identifier: idempotency_key
    attributes:
      - {name: idempotency_key, type: string, required: true, unique: true, constraints: "sha256 of fingerprint + starts_at + status (BR2.1)"}
      - {name: service, type: string, required: true, constraints: "the alert's service label; the Cosmos DB partition key, shared with the Incident and the service marker so they change in one transactional batch"}
      - {name: source, type: enum, required: true, allowed_values: [alert], constraints: "u7 adds github_webhook"}
      - {name: received_at, type: instant (UTC), required: true}
      - {name: outcome, type: enum, required: true, allowed_values: [created, attached, resolved_recorded, resolved_unmatched]}
      - {name: incident_id, type: string, required: false, references: Incident.incident_id, constraints: "absent only for resolved_unmatched"}
      - {name: expires_at, type: instant (UTC), required: true, constraints: "received_at + 14 days, enforced by the Cosmos DB item time-to-live (BR2.3)"}
    relationships:
      - {to: Incident, cardinality: "many to 0..1", direction: "each event affected at most one incident"}

  - name: Incident
    kind: entity (aggregate root, contract C3, schema_version 1)
    owner: IncidentLedger (only writer, ADR-002)
    description: One problem with one service, from its first alert until it reaches a terminal status. Its status follows the state machine in functional-spec.md.
    identifier: incident_id
    attributes:
      - {name: incident_id, type: string, required: true, unique: true, constraints: "ULID, sortable by creation time"}
      - {name: schema_version, type: integer, required: true, default: 1}
      - {name: service, type: string, required: true}
      - {name: status, type: enum, required: true, default: open, allowed_values: [open, triaged, investigating, pr_open, awaiting_merge, verifying, recovered, not_remediated, escalated, closed_no_action]}
      - {name: severity, type: string, required: true, constraints: "highest-ranked severity among its alerts (BR3.4)"}
      - {name: alerts, type: list of AlertRef, required: true, min: 1, max: 100, constraints: "alerts past 100 are counted in alert_count, not listed (BR3.9)"}
      - {name: alert_count, type: integer, required: true, min: 1, additive: true}
      - {name: timestamps, type: IncidentTimestamps, required: true}
      - {name: escalation_reason, type: enum, required: false, additive: true, allowed_values: [skeleton_read_done, read_failed, model_made_no_call, model_unavailable, step_cap_reached, session_error, session_lost]}
      - {name: last_session, type: SessionSummary, required: false, additive: true}
      - {name: read_check, type: ReadCheck, required: false, additive: true, constraints: "u1 evidence of the one Rancher read"}
      - {name: triage_decision, type: enum, required: false, allowed_values: [act, no_action, duplicate], constraints: "filled from u5"}
      - {name: root_cause, type: string, required: false, constraints: "from u5"}
      - {name: evidence_links, type: list of url, required: true, default: []}
      - {name: confidence, type: enum, required: false, allowed_values: [low, medium, high], constraints: "from u5"}
      - {name: injection_flags, type: list of string, required: true, default: []}
      - {name: pr_url, type: url, required: false, constraints: "from u6"}
      - {name: revert_count, type: integer, required: true, default: 0, min: 0, max: 1}
      - {name: tokens_used, type: integer, required: true, default: 0, min: 0}
      - {name: steps_used, type: integer, required: true, default: 0, min: 0}
      - {name: estimated_cost_usd, type: decimal, required: false, constraints: "from u5; labelled as an estimate (REQ-132)"}
      - {name: created_at, type: instant (UTC), required: true}
      - {name: version, type: integer, required: true, default: 1, constraints: "every write is conditional on it (BR3.8)"}
    constraints:
      - "At most one non-terminal incident per service (BR3.1), held by OpenIncidentMarker."
      - "A terminal incident never changes status again in u1 (BR3.6); setting resolved_at on one of its alerts is not a status change and is allowed (BR3.5)."
    relationships:
      - {to: AlertRef, cardinality: "1 to 1..100", direction: "incident holds its alerts"}
      - {to: OpenIncidentMarker, cardinality: "1 to 0..1", direction: "a non-terminal incident is pointed to by its service's marker"}
      - {to: SessionSummary, cardinality: "1 to 0..1", direction: "incident holds its last session's summary"}
      - {to: ReadCheck, cardinality: "1 to 0..1", direction: "incident holds the skeleton read evidence"}

  - name: AlertRef
    kind: value object (part of Incident)
    owner: IncidentLedger
    description: One alert as recorded on an incident.
    attributes:
      - {name: idempotency_key, type: string, required: true, unique: "within the incident"}
      - {name: fingerprint, type: string, required: true}
      - {name: alertname, type: string, required: true}
      - {name: severity, type: string, required: true}
      - {name: starts_at, type: instant (UTC), required: true}
      - {name: starts_at_suspect, type: boolean, required: true, default: false, constraints: "set by BR1.7"}
      - {name: recorded_at, type: instant (UTC), required: true}
      - {name: resolved_at, type: instant (UTC), required: false, constraints: "set by a resolved notification (BR3.5)"}
      - {name: truncated_labels, type: list of string, required: true, default: [], constraints: "names of labels cut at 256 characters (BR1.4)"}

  - name: IncidentTimestamps
    kind: value object (part of Incident, REQ-121)
    owner: IncidentLedger
    description: The instants used for the latency targets in REQ-120. All are UTC with offset.
    attributes:
      - {name: alert_fired, type: instant, required: true, constraints: "start time of the triggering alert; replaced when a severity rise makes a later alert the trigger (BR4.6)"}
      - {name: record_created, type: instant, required: true, constraints: "when the triggering alert was recorded; replaced together with alert_fired (BR4.6)"}
      - {name: session_requested, type: instant, required: false, additive: true, constraints: "when the intake sent the first SessionStartRequest (BR4.6)"}
      - {name: session_started, type: instant, required: false, constraints: "set by the session in the write that advances the incident to investigating (BR4.6)"}
      - {name: escalated, type: instant, required: false, additive: true}
      - {name: pr_opened, type: instant, required: false, constraints: "from u6"}
      - {name: merged, type: instant, required: false, constraints: "from u7"}
      - {name: verified, type: instant, required: false, constraints: "from u7"}

  - name: OpenIncidentMarker
    kind: entity
    owner: IncidentLedger
    description: Says which incident is the open one for a service. It exists exactly while that incident is non-terminal, and it is written and removed in the same all-or-nothing write as the incident change. On Cosmos DB it lives in the same container and partition (`service`) as the Incident and the InboundEvent, so that write is one transactional batch. It is not the remediation lock (ServiceLock, REQ-064, u6).
    identifier: service
    attributes:
      - {name: service, type: string, required: true, unique: true}
      - {name: incident_id, type: string, required: true, references: Incident.incident_id}
    relationships:
      - {to: Incident, cardinality: "0..1 to 1", direction: "marker points to the open incident"}

  - name: SessionStartRequest
    kind: value object (contract C4, schema_version 1)
    owner: EventIntake (sender); AgentSession (receiver)
    description: Asks the agent runtime to start a session for an incident.
    attributes:
      - {name: schema_version, type: integer, required: true, default: 1}
      - {name: incident_id, type: string, required: true, references: Incident.incident_id}
      - {name: kind, type: enum, required: true, allowed_values: [incident, verifier], constraints: "u1 sends incident only"}
      - {name: requested_at, type: instant (UTC), required: true}
      - {name: attempt, type: integer, required: true, min: 1, max: 3}
      - {name: merge_commit_sha, type: string, required: false, constraints: "verifier kind only (u7)"}

  - name: Session
    kind: entity
    owner: AgentSession
    description: One run of the agent runtime for one incident. In u1 it makes the one Rancher read. Its summary is written to the incident through the ledger (ADR-007); the full detail lives in the trace.
    identifier: session_id
    attributes:
      - {name: session_id, type: string, required: true, unique: true}
      - {name: incident_id, type: string, required: true, references: Incident.incident_id}
      - {name: kind, type: enum, required: true, allowed_values: [incident, verifier]}
      - {name: started_at, type: instant (UTC), required: true}
      - {name: ended_at, type: instant (UTC), required: false}
      - {name: ended_reason, type: enum, required: false, allowed_values: [read_ok, read_failed, model_made_no_call, model_unavailable, step_cap_reached, session_error]}
      - {name: model_id, type: string, required: true, constraints: "read from configuration (BR5.9)"}
      - {name: tokens_used, type: integer, required: true, default: 0, min: 0}
      - {name: steps_used, type: integer, required: true, default: 0, min: 0, max: 3}
      - {name: tool_calls, type: list of ToolCallRecord, required: true, default: []}
    relationships:
      - {to: Incident, cardinality: "many to 1", direction: "each session works on one incident"}
      - {to: ToolCallRecord, cardinality: "1 to many", direction: "session holds its tool calls"}

  - name: SessionSummary
    kind: value object (part of Incident)
    owner: IncidentLedger (written on AgentSession's behalf)
    description: What the incident keeps about its last session.
    attributes:
      - {name: session_id, type: string, required: true}
      - {name: ended_reason, type: enum, required: true, allowed_values: [read_ok, read_failed, model_made_no_call, model_unavailable, step_cap_reached, session_error, session_lost]}
      - {name: ended_at, type: instant (UTC), required: true}
      - {name: tool_calls, type: list of ToolCallRecord, required: true}

  - name: ToolCallRecord
    kind: value object (contract C5 tool_calls)
    owner: AgentSession
    attributes:
      - {name: tool, type: string, required: true}
      - {name: started_at, type: instant (UTC), required: true}
      - {name: duration_ms, type: integer, required: true, min: 0}
      - {name: decision, type: enum, required: true, allowed_values: [allowed, denied]}
      - {name: deny_reason, type: enum, required: false, allowed_values: [not_in_catalogue, path_not_allowed, writes_disabled, kill_switch, policy]}

  - name: ReadCheck
    kind: value object (part of Incident; u1 evidence)
    owner: IncidentLedger (written on AgentSession's behalf)
    description: The result of the skeleton's one Rancher read, taken from the tool's response, never from the model's text (BR5.6).
    attributes:
      - {name: tool, type: string, required: true, allowed_values: [k8s_read]}
      - {name: namespace, type: string, required: true}
      - {name: resource, type: string, required: true, allowed_values: [pods]}
      - {name: succeeded, type: boolean, required: true}
      - {name: item_count, type: integer, required: false, min: 0, constraints: "absent when the read failed; 0 means the namespace has no pods"}
      - {name: item_names, type: list of string, required: true, default: [], max: 50, constraints: "first 50 names in name order; each kept as data"}
      - {name: error_kind, type: enum, required: false, allowed_values: [timeout, denied, unreachable, invalid_response]}
      - {name: completed_at, type: instant (UTC), required: true}

  - name: DeadLetterItem
    kind: entity
    owner: EventIntake
    description: Work the intake could not finish, kept so that no alert is lost (REQ-140). You can replay it once the cause is fixed.
    identifier: dead_letter_id
    attributes:
      - {name: dead_letter_id, type: string, required: true, unique: true}
      - {name: kind, type: enum, required: true, allowed_values: [alert_notification, alert, session_start]}
      - {name: reason, type: enum, required: true, allowed_values: [invalid_payload, store_unavailable, session_start_failed, unexpected_error]}
      - {name: original, type: opaque text, required: true, constraints: "the message exactly as received (for session_start, the SessionStartRequest); never posted anywhere; replayed by BR6.6"}
      - {name: first_failed_at, type: instant (UTC), required: true}
      - {name: attempts, type: integer, required: true, min: 1}

  - name: DeadLetterNotice
    kind: value object (contract C7, kind dead_letter_alert)
    owner: Notifier
    description: The only Slack message in Phase 1. A fixed template with no free text (ADR-006).
    attributes:
      - {name: queue_label, type: string, required: true, constraints: "a fixed configured name, not taken from any message"}
      - {name: message_count, type: integer, required: true, min: 1}
      - {name: oldest_age_minutes, type: integer, required: true, min: 0}
      - {name: raised_at, type: instant (UTC), required: true}

  - name: DenialCheckResult
    kind: value object (verification evidence, Q6)
    owner: ToolGovernance
    description: The proof that the agent's identity cannot write or read Secrets, made without changing anything.
    attributes:
      - {name: subject, type: string, required: true, constraints: "the agent's Rancher user"}
      - {name: access_reviews, type: "list of {verb, resource, namespace, allowed}", required: true, min: 16, max: 16, constraints: "the 8 checks of BR7.1, in the demo namespace and cluster-wide"}
      - {name: gateway_refusal, type: "{tool_name, refused, deny_reason, logged}", required: true}
      - {name: checked_at, type: instant (UTC), required: true}

  - name: SkeletonSettings
    kind: configuration
    owner: EventIntake and AgentSession
    description: Values read at start-up. A missing or invalid value stops start-up with an error naming the key (corner checklist, configuration).
    attributes:
      - {name: lab_topic, type: string, required: true}
      - {name: session_severities, type: list of string, required: true, default: [critical, warning], constraints: "Q1"}
      - {name: severity_order, type: list of string, required: true, default: [critical, warning, info]}
      - {name: demo_namespace, type: string, required: true, default: otel-demo, constraints: "assumption A-04 in functional-spec.md"}
      - {name: skeleton_model_id, type: string, required: true, constraints: "the Foundry deployment name of the small tier, Haiku 5.5 hosted on Azure, Data Zone Standard (BR10.2)"}
      - {name: recovery_sweep_minutes, type: integer, required: true, default: 5, min: 1}
      - {name: skeleton_step_cap, type: integer, required: true, default: 3, min: 1}
      - {name: idempotency_ttl_days, type: integer, required: true, default: 14, min: 1}
      - {name: stale_session_minutes, type: integer, required: true, default: 15, min: 5}
      - {name: ledger_write_attempts, type: integer, required: true, default: 3}
      - {name: session_start_attempts, type: integer, required: true, default: 3}
      - {name: session_start_deadline_seconds, type: integer, required: true, default: 120}
      - {name: notifier_attempts, type: integer, required: true, default: 3}
      - {name: dead_letter_notice_period_minutes, type: integer, required: true, default: 5}
```

## Summary

| Entity | Kind | Owner | Role in the skeleton |
|---|---|---|---|
| AlertNotification, AlertPayload | Inbound values | EventIntake | What the alert manager sends; only five labels and three fields are read |
| InboundEvent | Entity | EventIntake, stored by IncidentLedger | Makes a redelivered alert a no-op for 14 days (Q4) |
| Incident | Aggregate root | IncidentLedger | One problem with one service; owns its alerts, timestamps, session summary and read evidence |
| AlertRef, IncidentTimestamps | Values in Incident | IncidentLedger | Alerts as recorded; the instants REQ-120 measures |
| OpenIncidentMarker | Entity | IncidentLedger | Guarantees one non-terminal incident per service |
| SessionStartRequest | Value | EventIntake to AgentSession | Contract C4 message |
| Session, SessionSummary, ToolCallRecord | Entity and values | AgentSession | One session run, and what the incident keeps from it |
| ReadCheck | Value in Incident | IncidentLedger | The skeleton's read evidence, taken from the tool response |
| DeadLetterItem, DeadLetterNotice | Entity and value | EventIntake, Notifier | No lost alert; the only Slack message in Phase 1 |
| DenialCheckResult | Value | ToolGovernance | Proof that the token cannot write or read Secrets (Q6) |
| SkeletonSettings | Configuration | EventIntake, AgentSession | Thresholds, limits and names, with defaults |
