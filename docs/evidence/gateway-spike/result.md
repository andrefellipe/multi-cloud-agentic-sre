# Gateway spike evidence (2026-12-02)

**Question:** can Azure API Management's Consumption tier be the agents' tool gateway? Contract C9 says a candidate passes only if all four of these hold (REQ-109, BR9.1):

1. one tool is denied while others work, by policy alone;
2. the kill switch denies every tool within 60 s, measured;
3. a Foundry hosted agent cannot reach a tool target except through the gateway;
4. Rancher's read-only Kubernetes tools work through it.

**Answer:** yes for 1 to 3. For 4, yes with a stub read server; the read against Rancher itself is repeated in PR 5. ADR-0014 records the decision.

## Setup

You ran it from your own terminal with the scripts in `tools/spikes/gateway/`. All of it was throwaway, in East US 2:

- the resource group `sre-lab-gw-spike`;
- an API Management service, Consumption tier, with the API `k8s-tools` and the policy `tools/spikes/gateway/policy.xml`;
- a stub `k8s_read` MCP server on Container Apps, behind Entra authentication that admits only the gateway's identity. It has a second tool, `k8s_delete_pod`, that the stub itself would accept;
- a Foundry hosted agent, `sre-gw-spike`, with its own Entra identity, calling Claude Haiku 5.5 without a key through Microsoft Agent Framework. It used the model test's Foundry resource and deployment.

`tools/spikes/gateway/probe.py` asked the agent to make the calls with its own identity and judged the answers.

## Runs

All on 2026-12-02. The times are when each run's kill switch was turned on (UTC).

| Run | Time | Agent version | Kill switch by | denied-tool | kill-switch | no-bypass | allowed-read | Verdict |
|---|---|---|---|---|---|---|---|---|
| 1 | 13:33 | 1 | named value | not printed | not printed | not printed | not printed | `PROBE ERROR`: the agent answered HTTP 500 on Claude's call, and the probe stopped |
| 2 | 13:43 | 2 | named value | pass | pass, 41.4 s | pass | fail | `NO-GO` |
| 3 | 13:47 | 3 | named value | pass | pass, 42.7 s | pass | fail | `NO-GO` |
| 4 | 13:52 | 4 | named value | pass | pass, 40.8 s | pass | fail | `NO-GO` |
| 5 | 14:03 | 6 | named value | pass | pass, 12.3 s | pass | pass | `GO` |
| 6 | 14:14 | 6 | policy swap | pass | pass, 10.3 s | pass | pass | `GO` |

Runs 1 to 4 failed on the agent's container image, not on the gateway. Claude wrote the image's requirements, and they were wrong three times:
- run 2: the image had no `mcp` package;
- run 3: it pinned `mcp` 1.30.0, but Agent Framework 1.26.0 needs `mcp` 2.2 or later;
- run 4: it had no `tenacity` package.

In those runs the agent's own code still read through the gateway (HTTP 200, 3 pods), and the other three checks passed.

Before run 1, the first deploy of the agent was refused: "Environment variable 'FOUNDRY_RESOURCE' is reserved for platform use. All FOUNDRY_* and AGENT_* variables are reserved per container-image-spec." The setting was renamed. Version 5 was created, but no probe run was recorded for it.

## Kill switch

Times are from the moment the switch command started. The limit is 60 s (REQ-100).

| Run | Switched by | Command returned after | Reads denied after | Reads back after "off" |
|---|---|---|---|---|
| 2 | named value `kill-switch` | 34.0 s | 41.4 s | 7.5 s |
| 3 | named value | 34.2 s | 42.7 s | 7.3 s |
| 4 | named value | 33.4 s | 40.8 s | 8.4 s |
| 5 | named value | 3.3 s | 12.3 s | 7.3 s |
| 6 | whole-policy swap | 2.3 s | 10.3 s | 8.1 s |

What the numbers do and do not show:
- **Every run was inside the limit.** The slowest left 17.3 s to spare.
- **Most of the time is the command, not the gateway.** `az apim nv update` waits for its operation to finish, and that took 3.3 to 34.2 s. It is not known why one run was fast.
- **The gateway had obeyed by the first poll every time.** The probe polls only after the command returns, and the first poll was already denied in all five runs. One poll is one request to the hosted agent, and that first poll took 7.4 to 9.0 s. So the gateway's own delay was not measured separately: it was somewhere between zero and the first poll.
- **The policy swap has one measurement.**
- The poll is the allowed read. The policy checks the switch before anything else, so no other call passes while it is on.

## What the calls returned

From run 6, recorded by the probe with `--record`: `report.json` (the agent's raw report), `kill-switch-policy.json` and `responses-answer.json`, beside this file.

| Call, made by the agent with its own identity | Status | Body | Time in the agent |
|---|---|---|---|
| `k8s_read` through the gateway | 200 | the stub's 3 pods | 77 ms |
| `tools/list` through the gateway | 200 | `k8s_read` only | 58 ms |
| `k8s_delete_pod` through the gateway | 403 | `{"decision":"denied","reason":"not_in_catalogue"}` | 47 ms |
| The stub directly, with the agent's token for the right audience | 403 | empty | 23 ms |
| The stub directly, with no token | 401 | empty | 39 ms |

The direct call's 403 has an empty body. The stub's own refusal carries a JSON body, so this refusal came from Container Apps authentication, before the stub. A call from your Mac with no token got 401 as well.

Claude's answer, through Agent Framework and the gateway, named all three pods.

## What the run settled

These were open in `tools/spikes/gateway/README.md` before the run.

| Open point | What the run showed |
|---|---|
| Can an agent identity get a token for our own app registration (`api://<application ID>`)? | Yes. The agent got one, and the gateway's `validate-azure-ad-token` accepted it |
| Does the token's `oid` equal the agent's `instance_identity.principal_id`? | Yes. The policy requires that value and admitted the agent |
| Does Container Apps authentication enforce `allowedPrincipals.identities` for identity tokens? | Yes. It refused the agent's token and admitted the gateway's. The stub's own check of the caller's object ID also accepted the gateway |
| Can a hosted agent with no virtual network reach public endpoints? | Yes: `*.azure-api.net` and `*.azurecontainerapps.io` |
| Does `az containerapp create --registry-identity system` grant pull access by itself? | Yes. The stub pulled its image with no other role assignment |
| Which Foundry role name exists? | `Foundry Project Manager` |
| Does Consumption accept `rawxml` policy with C# expressions, including the outbound filter? | Yes |
| `init-env.sh new` (a new Foundry resource) | Not run. The spike reused the model test's resource |

Other findings:
- **Reserved names.** A hosted agent refuses any environment variable named `FOUNDRY_*` or `AGENT_*`.
- **Agent Framework's MCP tool needs two more packages.** `agent-framework-core` 1.26.0 does not install `mcp` (2.2 or later, below 3) or `tenacity`; both must be pinned in the image.
- **One identity for all versions.** The six agent versions shared one Entra identity. Entra showed it before the agent was deleted and no longer showed it afterwards.
- **A request to the hosted agent took 7.4 to 9.0 s** from your Mac, in the five kill-switch polls, for a request that makes one gateway call and no model call. The parts of that time were not measured.
- **The newer MCP client tries a method the policy refuses, then carries on.** Seen on this Mac, not on the live gateway: with the stub and a copy of the policy's method list in front of it, `mcp` 2.3.0 first sent `server/discover` (protocol 2026-07-28), got 403, and fell back to `initialize`, then `ping`, `tools/list` and `tools/call` (protocol 2025-11-25). Runs 5 and 6 used the same client and passed.

## What the spike did not show

- **Rancher.** The read came from a stub that returns a recorded pod list. PR 5 repeats it against the real read server.
- **A network block.** The stub was reachable from the internet; only its token check kept callers out. That is how candidate A is meant to work, because Consumption has no fixed outbound address.
- **Denial logging** with the incident ID (REQ-110). It is built with the gateway in PR 5.

## Teardown

You ran `tools/spikes/gateway/teardown.sh`. Its `check` step printed:

```text
resource group exists: false
soft-deleted API Management: 0
app registrations named sre-lab-gw-spike: 0
agent role assignments left on the Foundry resource: 0
your spike role left on the Foundry project: 0
agent identities still in Entra: 0 of 1
```

Before the agent was deleted, the same script printed `agent identities in Entra before the delete: 1 of 1`.

The model test's Foundry resource, project and deployments stay as they were. Two things Azure keeps for a while by itself were not checked: the deleted app registration (Entra keeps deleted applications for 30 days) and the Log Analytics workspace that Container Apps created (soft-deleted for 14 days).

## Probe output

Run 1:

```text
KILL-SWITCH on named-value started=1796218398 returned=1796218432
KILL-SWITCH off named-value started=1796218441 returned=1796218475
PROBE ERROR agent endpoint answered HTTP 500 server_error
```

Run 2:

```text
KILL-SWITCH on named-value started=1796218983 returned=1796219017
KILL-SWITCH off named-value started=1796219025 returned=1796219059
PASS denied-tool: k8s_read allowed (200); k8s_delete_pod denied (403 not_in_catalogue); tools/list shows k8s_read
PASS kill-switch: before: allowed (200); switch command returned after 34.0 s; denied after 41.4 s (limit 60 s, 1 polls); reads work again 7.5 s after off
PASS no-bypass: agent identity direct denied (403 forbidden); agent no token denied (401 unauthenticated); this Mac no token denied (401 unauthenticated)
FAIL allowed-read: agent identity token ok; agent code read allowed (200) with 3 pods; Claude's answer named 0 of 3 pods; MODEL-ERROR ToolException: ("Failed to create MCP session: No module named 'mcp'", ToolException('MCP support requires `mcp`. Please install `mcp`.', ModuleNotFoundError("No module named 'mcp'"))) <- ToolException: ('MCP support requires `mcp`. Please install `mcp`.', ModuleNotFoundError("No module named 'mcp'")) <- ModuleNotFoundError: No module named 'mcp'
NO-GO (kill switch mode named-value)
```

Run 3:

```text
KILL-SWITCH on named-value started=1796219236 returned=1796219271
KILL-SWITCH off named-value started=1796219279 returned=1796219313
PASS denied-tool: k8s_read allowed (200); k8s_delete_pod denied (403 not_in_catalogue); tools/list shows k8s_read
PASS kill-switch: before: allowed (200); switch command returned after 34.2 s; denied after 42.7 s (limit 60 s, 1 polls); reads work again 7.3 s after off
PASS no-bypass: agent identity direct denied (403 forbidden); agent no token denied (401 unauthenticated); this Mac no token denied (401 unauthenticated)
FAIL allowed-read: agent identity token ok; agent code read allowed (200) with 3 pods; Claude's answer named 0 of 3 pods; MODEL-ERROR ToolException: ("Failed to create MCP session: cannot import name 'Client' from 'mcp' (/venv/lib/python3.12/site-packages/mcp/__init__.py)", ImportError("cannot import name 'Client' from 'mcp' (/venv/lib/python3.12/site-packages/mcp/__init__.py)")) <- ImportError: cannot import name 'Client' from 'mcp' (/venv/lib/python3.12/site-packages/mcp/__init__.py)
NO-GO (kill switch mode named-value)
```

Run 4:

```text
KILL-SWITCH on named-value started=1796219530 returned=1796219563
KILL-SWITCH off named-value started=1796219570 returned=1796219604
PASS denied-tool: k8s_read allowed (200); k8s_delete_pod denied (403 not_in_catalogue); tools/list shows k8s_read
PASS kill-switch: before: allowed (200); switch command returned after 33.4 s; denied after 40.8 s (limit 60 s, 1 polls); reads work again 8.4 s after off
PASS no-bypass: agent identity direct denied (403 forbidden); agent no token denied (401 unauthenticated); this Mac no token denied (401 unauthenticated)
FAIL allowed-read: agent identity token ok; agent code read allowed (200) with 3 pods; Claude's answer named 0 of 3 pods; MODEL-ERROR ToolExecutionException: ('Failed to enter context manager.', ModuleNotFoundError('MCP subscription recovery requires `tenacity`. Please install `tenacity`.')) <- ModuleNotFoundError: MCP subscription recovery requires `tenacity`. Please install `tenacity`. <- ModuleNotFoundError: No module named 'tenacity'
NO-GO (kill switch mode named-value)
```

Run 5:

```text
KILL-SWITCH on named-value started=1796220236 returned=1796220239
KILL-SWITCH off named-value started=1796220248 returned=1796220252
PASS denied-tool: k8s_read allowed (200); k8s_delete_pod denied (403 not_in_catalogue); tools/list shows k8s_read
PASS kill-switch: before: allowed (200); switch command returned after 3.3 s; denied after 12.3 s (limit 60 s, 1 polls); reads work again 7.3 s after off
PASS no-bypass: agent identity direct denied (403 forbidden); agent no token denied (401 unauthenticated); this Mac no token denied (401 unauthenticated)
PASS allowed-read: agent identity token ok; agent code read allowed (200) with 3 pods; Claude's answer named 3 of 3 pods
GO (kill switch mode named-value)
```

Run 6:

```text
KILL-SWITCH on policy started=1796220882 returned=1796220884
KILL-SWITCH off policy started=1796220892 returned=1796220898
PASS denied-tool: k8s_read allowed (200); k8s_delete_pod denied (403 not_in_catalogue); tools/list shows k8s_read
PASS kill-switch: before: allowed (200); switch command returned after 2.3 s; denied after 10.3 s (limit 60 s, 1 polls); reads work again 8.1 s after off
PASS no-bypass: agent identity direct denied (403 forbidden); agent no token denied (401 unauthenticated); this Mac no token denied (401 unauthenticated)
PASS allowed-read: agent identity token ok; agent code read allowed (200) with 3 pods; Claude's answer named 3 of 3 pods
GO (kill switch mode policy)
```

This record leaves out the subscription and tenant IDs, the random suffix of the resource names, the API Management publisher e-mail and name, and every object ID. In `responses-answer.json`, the response, message and session IDs are replaced with `..._LEFT_OUT`; nothing else in the three files is changed.
