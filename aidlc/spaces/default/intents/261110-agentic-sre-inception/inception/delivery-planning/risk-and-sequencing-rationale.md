# Risk and Sequencing Rationale

This file explains why the Bolts in `bolt-plan.md` run in the order they do. A **Bolt** is one build pass over a piece of the work that ends in something that runs. The order is a path through the dependency DAG (directed acyclic graph) in `inception/units-generation/unit-of-work-dependency.md`, chosen in `delivery-planning-questions.md` Q2.

## Heuristics used

1. **Walking skeleton first** (Cockburn). The skeleton is the thinnest end-to-end slice, built first to prove the pieces connect.
   - It is required by the affirmed team practice (`inception/practices-discovery/team-practices.md`).
   - B1 proves the riskiest integration seams before features pile on them:
     - Azure, Rancher and AKS;
     - the telemetry and alert path;
     - the Foundry hosted agent, keyless Claude, and the tool gateway (the gateway spike runs first, as B1 PR 0).
2. **Risk-first for safety controls** (Boehm).
   - B2 (guardrails) comes immediately after B1, because every later Bolt is code written by the coding agent.
   - The interim read-only profile (Q1) covers the gap during B1.
3. **Phase-gate order for the rest** (Q2).
   - Each phase gate lands with something demoable. Since the move to Azure (repository ADR-0013), the gates have no fixed dates: each happens when its Bolt's work is done (Q6). The old dates (Dec 13, Dec 23, Jan 17) are dropped.
   - The phase gates are the plan's main defence against scope creep. Its top risk is never finishing, so each stop must be worth showing.

We did not use formal WSJF scoring (Weighted Shortest Job First: value plus urgency plus risk reduction, divided by size). The DAG leaves little freedom, and with no gate dates there is no time criticality to weigh.

## Deviation from topological order

There is none. The chosen order u1, u2, u3, u4, u5, u6, u7 is one valid topological order of the DAG:
- u2 depends on nothing, so it could come first. It is placed after u1 because the skeleton must be the first unit.
- u3 and u4 could swap. u3 goes first so the Phase 1 gate lands before agent work.

## Sequencing risks

| # | Risk | Likelihood | Impact | Mitigation | Bolt |
|---|---|---|---|---|---|
| S1 | Coding agent acts unsafely before B2's guardrails exist | Medium | High | Interim read-only profile by hand (Q1); the hook already blocks apply, destroy and force-push; B2 is next | B1 |
| S2 | B1 is extra-large (now with the gateway spike and the Azure rebuild) and drags on | High | Medium | Five independently mergeable PRs, the spike first (Q3); B3 can absorb the gate demo if B1 runs late | B1, B3 |
| S3 | The gateway spike fails: no product passes C9's go/no-go criteria, or the Foundry hosted agent can reach tools around the gateway | Medium | High | C9's fallback: Container Apps for the agents, then the next gateway product, then stop and write an ADR; `rancher-ai-mcp` or the generic Kubernetes MCP behind whichever gateway passes | B1 |
| S8 | No fixed gate dates lets the phases stretch (Q6) | Medium | Medium | Each Bolt still ends in a demoable, merged result; the gate is held as soon as its Bolt is done | All |
| S9 | The Claude quota is withdrawn, as Bedrock access and the first Foundry quota were | Medium | High | Recheck the quota before B1 PR 4 and before each gate (D3); deployments sized to the quota | B1, B5 to B7 |
| S4 | Agent write tools exist before the kill switch | Medium | High | `writes_enabled` off by default (C9); you turn it on only after B7's kill-switch test | B6, B7 |
| S5 | A break in the work (such as the holidays) splits B6 and B7 | Medium | Low | B6 is fully replay-based, so it can pause safely; B7 needs live runs after the break | B6, B7 |
| S6 | Contract-review findings accepted as risk (write idempotency, lost webhooks, revert loop, lock lease) surface late in B6 or B7 | Medium | High | Revisit them in Functional Design for u6 and u7 before code; listed in the phase check | B6, B7 |
| S7 | You are the only reviewer and merger, so PRs queue | Medium | Medium | One Bolt at a time (Q4); small PRs | All |
