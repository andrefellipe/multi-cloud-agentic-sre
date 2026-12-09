# ADR-0008: The agent may get its cluster records in Rancher's own cluster

- Status: Accepted for the AWS build; not carried to Azure. On 2026-12-09 the Azure read server (ADR-0022) listed the lab cluster's pods without the `agent-cluster-lookup` role: it looks the cluster up by name through `/v3/clusters`, which the agent's membership of the lab cluster allows, and reads through `/k8s/clusters/<ID>`, not Rancher's own cluster. So on Azure `sre-agent` gets no `local` record, and `tools/skeleton/verify.py` expects `get` on it to answer no.
- Date: 2026-11-15
- Requirements: REQ-050 (REQ-050.1)

## Context

The first live read through the Gateway, on 2026-11-15 after PR 4 (#27), failed in the read server with `get cluster ID error:` and nothing after it.

- **What the read server does.** The session passes the lab cluster's Rancher ID. Before any read, `rancher-ai-mcp` v1.2.0-alpha.5 looks that ID up (`GetClusterID` in `pkg/client/client.go`). It gets the cluster's record, `clusters.management.cattle.io/<ID>`, from Rancher's own cluster through `/k8s/clusters/local`, with the caller's token. Only `local` itself skips the lookup.
- **What Rancher allows.** Rancher v2.15.3 lets a request for a management resource through to its own cluster only when the user may `get` the `local` cluster record (`authLocalCluster` in `pkg/api/steve/proxy/proxy.go`). Otherwise it answers 403 with no body, which client-go reports as an error with an empty message.
- **What the agent had.** `sre-agent` had login access, and `agent-readonly` on the lab cluster: nothing in Rancher's own cluster (REQ-050.1). So every lookup was refused.

Spike A (ADR-0002) never met this. It bound `sre-agent` on `local` and read `local`, which the server never looks up. PR 4 listed "`sre-agent` reading the cluster record by ID" as unproven.

## Decision

`tools/lab/configure_rancher.py` gives `sre-agent` a second global role, `agent-cluster-lookup`, with one rule: `get` on `clusters.management.cattle.io`, for two records only, `local` and the lab cluster.

- Each run writes the current cluster ID into the rule, since every rebuild registers the cluster under a new one.
- Each run narrows a role widened by hand back to that rule: no other verb or record, no inherited cluster roles, no namespaced rules, and not a default for new users.
- The agent keeps login access, and `agent-readonly` on the lab cluster, as before.

Checked live on 2026-11-15, with the script run from this change's branch:
- the Gateway's one tool listed the 25 pods of `otel-demo` through Rancher, in the `{"llm": [...]}` form the session parses;
- `kubectl auth can-i`, as `sre-agent` in Rancher's own cluster, answered yes for `get` on the `local` record, and no for listing cluster records, for reading Secrets in any namespace, and for listing Rancher's users.

## Options considered

- **Bind `agent-readonly` on `local` too, as Spike A did.** Rejected. It would let the agent list the pods, events, services and nodes of Rancher's own cluster, which runs Rancher itself, and the investigations need nothing there.
- **`get` on every cluster record.** Rejected, though simpler: the rule would not change with each rebuild. It would also cover the AKS cluster and any later one, whether or not the agent is bound to it. Naming the records keeps the grant to what the lab registers. Phase 2 adds the AKS cluster's ID.
- **A read server that skips the lookup when given an ID.** Not ours to change in an alpha we pin by digest, and no later release was checked. Worth raising upstream.
- **The server's OAuth mode** (ADR-0002's fallback). It changes how the token travels, not this lookup, which runs with whatever identity the token carries.

## Consequences

- The agent's token now passes Rancher's gate to its own cluster. Behind the gate, the token reaches only what the agent's roles allow: the two cluster records, and what login access gives. The checks above found no listing of cluster records, no Secrets and no user list. The records hold the clusters' names, versions, conditions and API endpoints, not secrets.
- The 16 access reviews in `tools/skeleton/verify.py` (BR7.1) still cover the lab cluster only. Reviewing Rancher's own cluster the same way is left for a later change. Until then, the `kubectl auth can-i` checks above are the evidence.
- `configure_rancher.py` must run after every rebuild before a session can read, as it already must for the token and the cluster ID parameter.
- A later `rancher-ai-mcp` that looks clusters up differently means checking this again.

## AI involvement

Claude traced the empty error through the read server's and Rancher's source at the pinned versions, proposed this role, and wrote the change to `configure_rancher.py`, its tests and the live probe. You chose to test it on the running lab from its branch, before the pull request (2026-11-15).

You accepted it as written on 2026-11-16.
