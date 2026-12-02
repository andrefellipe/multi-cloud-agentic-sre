# ADR-0014: Choose the agents' tool gateway by spike

- Status: Accepted
- Date: 2026-12-02
- Requirements: REQ-109, REQ-102, REQ-100, REQ-050; contract C9; business rules BR9.1 to BR9.3

## Context

ADR-0013 moved the system to Azure. On AWS, AgentCore Gateway stood between the agents and their tools (ADR-0002). Azure has no product with the same name and shape, so contract C9 makes the gateway product a decision for a spike, taken before any other agent work (plan PR 0, story US3.11).

The gateway carries three safety controls:

- **Tool catalogue (REQ-102, BR9.3).** An agent can call only the tools in the catalogue. Every other tool is denied and the denial is logged.
- **No path around it (REQ-109, BR9.2).** Tool credentials, starting with the Rancher token, are readable only by the gateway's identity. Tool servers accept calls only from the gateway.
- **Kill switch (REQ-100).** One switch denies every tool call within 60 seconds.

Contract C9 says a candidate passes only if all four of these hold, measured:

1. One tool is denied while others work, by policy alone.
2. The kill switch denies every tool within 60 s, measured.
3. A Foundry hosted agent cannot reach a tool target except through the gateway. A direct call from its network identity fails.
4. Rancher's read-only Kubernetes tools work through it.

If a candidate fails, C9 says: try Azure Container Apps for the agents; if the gateway product itself fails, try the next candidate. If none passes, stop agent work, write an ADR, and revisit REQ-100 and REQ-109.

Constraints:
- the Azure budget of US$200 a month, with u1 well inside it (REQ-130, REQ-130.1);
- every change through Terraform, applied by you;
- the agents' identities are keyless (REQ-107).

## Candidates

In the order the spike tries them, from `infrastructure-specification.md`:

| # | Candidate | How it would meet C9 | Cost (estimate) | Known gaps |
|---|---|---|---|---|
| A | API Management, Consumption tier | A plain HTTPS API in front of the read server's MCP endpoint. Policies validate the agent identity's Entra token, read the JSON-RPC body, allow only `k8s_read` (plus `initialize` and `tools/list`), and filter `tools/list`. A named value is the kill switch. The gateway calls the read server with its own managed identity | First million calls a month free; permanent layer | Microsoft lists the native MCP server features for every tier except Consumption, so the catalogue is hand-written policy. No fixed outbound address, so the read server must authenticate the gateway rather than allow-list it |
| B | API Management, Developer tier | Native MCP server features with per-tool policies, and a fixed public IP the read server's NSG can allow-list | About US$7 a month in the lab layer, about US$48 a month if permanent | Creating it often takes 30 minutes or more, which slows each lab rebuild. No SLA, which a lab does not need |
| C | API Management, Basic v2 | Native MCP server features | About US$23 a month in the lab layer, about US$150 a month if permanent | Too costly to keep running all month |
| D | C9's fallback | Container Apps for the agents, then the next gateway product; if none passes, stop agent work | — | — |

Candidate A's spike, in `tools/spikes/gateway/`, put these in place:
- a stub `k8s_read` MCP server with a second tool that the gateway must deny;
- a kill switch that works two ways (the named value, or a swap of the whole policy);
- a Foundry hosted agent calling Claude Haiku 5.5 keylessly through Microsoft Agent Framework.

`probe.py` checked the four criteria and printed pass or fail with timings.

## Decision

The agents' tool gateway is Azure API Management, Consumption tier (candidate A).

It passed all four of C9's criteria on 2026-12-02 (BR9.1), the fourth with a stub read server. PR 5 repeats the read against the real read server before the skeleton is signed off. If that read fails through this gateway, this ADR is reopened and candidate B is tried.

The kill switch is the named value `kill-switch`, which the policy checks before anything else. Swapping the whole policy also passed, and stays as the second way. The named value is preferred because it leaves the catalogue policy in place: a swap replaces the most safety-relevant document, and switching back means uploading the right one again.

No fallback was needed. Candidates B and C were not run.

## Result

From `docs/evidence/gateway-spike/result.md`. Six probe runs; the last two passed every check.

| C9 criterion | Candidate A | Timing or detail |
|---|---|---|
| 1. One tool denied while others work, by policy alone | Pass, in 5 of 5 judged runs | `k8s_delete_pod` got 403 `not_in_catalogue` and was hidden from `tools/list`; `k8s_read` got 200. The stub would have accepted the denied tool |
| 2. Kill switch within 60 s (named value) | Pass, in 4 of 4 runs | Reads denied 12.3 s, 40.8 s, 41.4 s and 42.7 s after the command started. The command itself took 3.3 to 34.2 s |
| 2. Kill switch within 60 s (policy swap) | Pass, in 1 run | Reads denied after 10.3 s; the command took 2.3 s |
| 3. No path around the gateway | Pass, in 5 of 5 judged runs | The agent's own token, for the right audience, got 403 at the stub. No token got 401, from the agent and from your Mac |
| 4. Read-only tools work through it | Pass, in 2 runs, with a stub | The agent's code read 3 pods through the gateway, and Claude named all 3 through Agent Framework. Rancher is owed in PR 5 |

The first four runs did not pass criterion 4. The cause was the agent's container image, which Claude had built without packages that Agent Framework's MCP tool needs. In those runs the agent's own code still read through the gateway.

What the kill-switch numbers do not show: the gateway's own delay. The probe polls only after the switch command returns, and the first poll was already denied in every run. With the named value, the command's own wait was most of the time, so the slowest run left 17.3 s of the 60.

The spike also settled these, which Microsoft's pages do not say:
- an agent identity can get a token for our own app registration, and its `oid` claim is the agent's identity;
- Container Apps authentication refuses any identity that is not on its allowed list, before the request reaches the server;
- a hosted agent with no virtual network reaches public endpoints;
- Consumption accepts the policy's C# expressions, including the filter on `tools/list`.

## Consequences

- **Permanent layer.** The gateway goes in the permanent Terraform layer at no hourly cost. Its host name `<name>.azure-api.net` stays fixed, so the hosted agent's immutable versions keep working across lab rebuilds.
- **Hand-written catalogue.** The tool catalogue is hand-written policy on the JSON-RPC body (`policy.xml` is its first version). It is safety-relevant (contract C9): changes to it need the `guardrail-change` label.
- **The policy names MCP methods one by one.** A newer MCP client or protocol can therefore be refused until the list is updated. It fails closed. This was seen once already, on this Mac: `mcp` 2.3.0 first sends `server/discover`, is refused, and falls back to `initialize`.
- **Policy limits.** The policy must read response bodies to filter `tools/list`. So the read server must answer with JSON, not server-sent events.
- **The kill switch has a thin margin when the command waits.** PR 5 sends the named-value change without waiting for the operation to finish, and measures again on the real gateway. Terraform must not reset the value on its next apply.
- **Where the read server runs is still open.** `infrastructure-specification.md` left it to this spike, and the spike answers only half. It proved the access control for a read server on Container Apps: the platform admitted the gateway's identity and nothing else, with no code of ours. It did not test a read server on the Rancher VM, which is the design's working assumption. That one needs its port opened to the `AzureCloud.EastUS2` service tag, because Consumption has no fixed outbound address, and a token check we would have to add on the VM. PR 5 decides this before its Terraform is written. The Rancher API itself keeps its allow-list either way.
- **Logging.** Denial logging with the incident ID (REQ-110) was not part of the spike. It is built with the gateway's Terraform in PR 5.

For the hosted agent, also built in PR 5:
- **Reserved names.** A hosted agent refuses environment variables named `FOUNDRY_*` or `AGENT_*`. The agents' settings must avoid both prefixes.
- **Packages.** `agent-framework-core` does not install what its MCP tool needs. The image must pin `mcp` (2.2 or later, below 3) and `tenacity`.
- **Identity.** All six versions of the spike's agent shared one Entra identity, and deleting the agent removed it from Entra. Role assignments made to it were removed by the spike's teardown, not by Azure.
- **Request time.** A request to the hosted agent that made one gateway call and no model call took 7.4 to 9.0 s from your Mac. The gateway calls inside it took 47 to 77 ms. PR 5 measures this against the 120 s budget (REQ-120.2).

**Security.**
- The gateway's managed identity can get tokens for the read server, so whoever can edit the API Management policy can act as the gateway. Editing policy is limited to you (Owner) and the Terraform plan identity, which is read-only.
- The agent identity has no role on the read server or on the Rancher token's Key Vault secret.
- In the spike, the stub was reachable from the internet and its token check was its only protection. A read server reached through this gateway is in the same position unless PR 5 puts it on a private network.

## Options considered

The candidates above, in order. A passed, so B and C were not run; B is the next one to try if the Rancher read fails in PR 5. Choosing B would move the gateway to the lab layer, add about US$7 a month, and replace the service-tag exception with an allow-list of the gateway's single IP.

Two others were set aside before the spike:

- **Microsoft Foundry's own tool connections and Toolbox MCP endpoint.**
  - They authenticate tools with the agent identity, but the docs describe no kill switch that denies every tool, and no per-tool deny policy outside the agent's own code.
  - A control inside the agent's code is the kind C9 rules out ("by policy alone").
- **No gateway: the agent calls the read server directly with a narrow token.**
  - This fails REQ-109, because nothing outside the agent enforces the catalogue or the kill switch.

## AI involvement

Claude wrote this ADR, the spike scripts, the probe and their tests:
- It checked the API Management tier limits, the policy support on the Consumption gateway, and the hosted-agent identity and deployment APIs against Microsoft Learn on 2026-12-01.
- It listed what the docs do not settle in the spike's README. The spike then answered each point but one, which was not run.
- Its first agent image was wrong four times: a reserved setting name, a missing `mcp` package, the wrong `mcp` version, and a missing `tenacity` package. Each cost you a rebuild and a probe run.
- Before the teardown it rewrote the role-removal step, which knew only the latest agent version's identity.

You ran every create, probe and teardown step on 2026-12-02, and accepted this ADR the same day. You changed or rejected nothing in it.
