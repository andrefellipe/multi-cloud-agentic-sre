# Functional Design questions: u1-walking-skeleton

These questions cover only what Inception left open for the walking skeleton. Sources:
- the unit in `inception/units-generation/unit-of-work.md` and its stories in `unit-of-work-story-map.md`;
- the stories in `inception/user-stories/stories.md`;
- the requirements in `inception/requirements-analysis/requirements.md`;
- the components in `inception/domain-design/components.md`;
- the contracts in `inception/contract-design/contract-summary.md`.

These are already settled, so they are not asked again:
- the idempotency key formula (contract C1);
- the retry counts and timeouts (contracts C1, C3, C4, C9);
- the 60-second and 2-minute deadlines (REQ-030, REQ-034);
- the fixed-template-only Slack notice in Phase 1 (ADR-006);
- the incident fields and status values (contract C3).

## Q1. [Operations] Which alert severities start an agent session?

Every alert is recorded on an incident, but only some alerts should start an agent session, because each session spends model tokens (REQ-035). The requirements proposed `critical` and `warning` and left the final answer to this stage. The threshold is a configured value, so it can change later without a code change.

A. `critical` only. Fewest sessions and the lowest cost; warnings are recorded on the incident without a session.
B. `critical` and `warning`, as the requirements proposed. More incidents get a session. (Recommended)
C. Every severity, including `info`.
X. Other (please specify)

[Answer]: B

## Q2. [Operations] When a later alert raises an open incident's severity, should a session start then?

An incident can be opened by an alert below the threshold, which is recorded without a session. If a second alert for the same service then arrives at or above the threshold, it attaches to that same incident (REQ-031). REQ-034 starts sessions only when an incident is created or reopened, so this case is not covered yet.

A. Yes. The incident takes the higher severity and a session starts then, once. A real problem is not missed because a warning arrived first. (Recommended)
B. No. Only a new incident starts a session.
C. Close the below-threshold incident and open a new one for the higher-severity alert.
X. Other (please specify)

[Answer]: A

## Q3. [Operations] How should a walking-skeleton incident end?

u1 has no Triage or Verifier yet, so nothing would ever close an incident. While an incident stays open, every later alert for the same service attaches to it (REQ-031), so the next demo run for that service would not start a new session. Until the output sanitizer exists, Slack gets only the dead-letter notice (ADR-006).

A. After its one read, the session records what it read and marks the incident `escalated`, meaning handed to you. An escalated incident is finished, so the next alert for that service opens a new incident and a new session. Nothing is posted to Slack in Phase 1. Each demo run is independent and repeatable. (Recommended)
B. The incident stays `investigating` and closes as `closed_no_action` once every alert on it has resolved, using Alertmanager's `resolved` notifications.
C. The incident stays open until you close it by hand; later alerts keep attaching to it.
X. Other (please specify)

[Answer]: A

## Q4. [Architecture] Where should the record of already-seen alerts be kept?

The intake must record each alert once, even when SNS delivers it twice (REQ-032, REQ-141). It remembers an idempotency key for each alert notification. Contract design left open where those keys are stored (contract C3, domain-design review finding R-04).

A. In the incident table. The incident ledger writes the key in the same all-or-nothing write that creates or updates the incident, so a crash can never save one without the other. Keys expire after 14 days. This also stops Alertmanager's repeat notifications of a still-firing alert from opening a second incident. (Recommended)
B. In a separate table owned by the intake, checked before the ledger write. Ownership is clearer, but the two writes are not atomic, so a crash between them needs a recovery rule.
C. No stored key. The ledger refuses to attach an alert the open incident already holds, matched on fingerprint and start time. A repeat notification after the incident has ended would open a new incident.
X. Other (please specify)

[Answer]: A

## Q5. [Architecture] How should the skeleton's one Rancher read be made?

The skeleton must prove that an agent session can read the cluster through AgentCore Gateway and the Rancher proxy (AC3.1.2). The read can be chosen by the model, or made directly by the session's own code. Bedrock access to the Claude models is already in place.

A. The model makes it. The small-tier model (Haiku 4.5) gets one fixed instruction, to list the pods in the demo namespace, and only the `k8s_read` tool, with at most 3 steps. This proves the whole model to Gateway to Rancher path that later agents use. If the model makes no call, the session records a failure. (Recommended)
B. The session's code calls `k8s_read` through the Gateway directly, with no model call. Fully predictable, but the model-to-tool path is first tested in u5.
C. Both. The code makes the read first, then the model makes the same read, and the session records both.
X. Other (please specify)

[Answer]: A

## Q6. [Security] How should the skeleton prove the agent's token cannot write or read Secrets?

AC3.1.3 asks that the same Rancher token be refused a write and a Secret read. A real write attempt would change the cluster if the role were misconfigured, and a real Secret read would print a secret. The project rules also keep the coding agent from running kubectl write commands.

A. Ask Kubernetes without acting. An access review (`kubectl auth can-i`) with the agent's token checks deleting and patching pods and deployments, creating pods, and reading Secrets; each must answer "no". One call to a tool that is not in the Gateway's catalogue must be refused and logged. Nothing changes even if the role is wrong. (Recommended)
B. Real attempts against objects that do not exist, run by you in your own terminal: delete a pod named `does-not-exist` and read a Secret named `does-not-exist`. "Forbidden" proves the denial; "not found" means the role is wrong, and nothing is harmed.
C. Both A and B.
X. Other (please specify)

[Answer]: A
