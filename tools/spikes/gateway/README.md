# Gateway spike scripts

The gateway spike asks whether Azure API Management's Consumption tier can be the agents' tool gateway: contract C9's go/no-go criteria, business rule BR9.1, REQ-109, REQ-100 and REQ-102. It runs before any other agent work (plan PR 0, story US3.11). ADR-0014 records the candidates and the result.

**Result: GO on 2026-12-02.** All four checks passed, the fourth with a stub read server. The evidence is in `docs/evidence/gateway-spike/result.md`, and the resources are deleted.

These are the scripts for the spike. Nothing here runs on its own. The resources are throwaway: you create them, run the probe, and delete them, all from your own terminal.

## What it builds

| Piece | What it is | Why |
|---|---|---|
| Resource group `sre-lab-gw-spike` | East US 2, tagged `purpose=gateway-spike` | One place to delete |
| App registration `sre-lab-gw-spike` | Application ID URI `api://<application ID>` | The token audience of both the gateway and the stub |
| API Management `apim-sre-gw-<suffix>` | Consumption tier, system-assigned identity | Candidate A in `infrastructure-specification.md` |
| API `k8s-tools` | Plain HTTPS API at `/tools/mcp`, no subscription key, `policy.xml` | Consumption has no native MCP server feature, so the policy enforces the catalogue on the JSON-RPC body |
| Container App `ca-k8s-read-stub` | `stub_server/stub_mcp.py`: tools `k8s_read` (a recorded pod list) and `k8s_delete_pod` (does nothing) | Stands in for the read server (LC19) |
| Container registry `acrsregw<suffix>` | Basic | Images for the stub and the agent, built in Azure (no local Docker) and pinned by digest |
| Foundry hosted agent `sre-gw-spike` | `agent/spike_agent.py`, Responses protocol, 0.5 vCPU and 1 GiB | The caller, under its own Entra agent identity |
| Foundry resource, project, Haiku 5.5 | Reused from the model test, or new with key authentication off | Claude for the agent (BR10) |

## How each criterion is tested

| C9 criterion | How the spike tests it | Probe check |
|---|---|---|
| One tool denied while others work, by policy alone | The stub would accept `k8s_delete_pod`; only `policy.xml` refuses it (`not_in_catalogue`) and hides it from `tools/list` | `denied-tool` |
| Kill switch denies every tool within 60 s, measured | `killswitch.sh on` sets the named value `kill-switch` (or, with `--mode policy`, swaps in `policy-deny-all.xml`); the probe times from the start of that command to the first `kill_switch` denial | `kill-switch` |
| No tool target reachable except through the gateway | The stub sits behind Container Apps authentication that admits only the gateway's identity, and checks the caller's object ID itself. The agent calls the stub directly with its own token, and without one; the probe also calls it from your Mac | `no-bypass` |
| Read-only tools work through it | The agent's code calls `k8s_read` through the gateway with its own identity, and Claude, through Agent Framework, lists the pods with the same tool | `allowed-read` |

The read is from a stub, not from Rancher. PR 5's skeleton verification repeats the read against the real read server (LC19) behind the chosen gateway.

## Who runs what

- **You run every write**, from your own terminal, signed in with `az login` as an owner of the lab subscription who can also create app registrations. Claude does not run any of these commands.
- **Personal values stay local.** API Management needs a publisher e-mail and name; a new Claude deployment needs a billing name and country. `init-env.sh` asks for them and keeps them only in `~/sre-lab-gateway-spike/env` (mode 600). Later steps keep IDs and URLs in `~/sre-lab-gateway-spike/state`.
- **Nothing prints a personal value.** Every write uses `-o none`, and the scripts print only `OK ...`, `FAIL ...`, counts or the probe's results. One exception is harmless noise: each policy upload prints the policy XML back, which holds only the names of named values.
- **The probe switches the kill switch.** Running `probe.py` turns the kill switch on, then always back off. That is one of your writes.

## What you need

- Azure CLI 2.80 or later, `jq`, `openssl`, `uv`;
- Claude quota for Haiku 5.5 in East US 2 (the model test's deployment counts);
- for `init-env.sh reuse`, the model test's `~/sre-lab-foundry-test/env`.

## Commands

Run every block from the repository root, one block at a time, and go on only when its last line starts with `OK`. If a line starts with `FAIL`, send back that line only.

### 1. Settings

Use `reuse` to use the model test's Foundry resource and Haiku 5.5 deployment, or `new` for a new one with key authentication off.

```bash
bash tools/spikes/gateway/init-env.sh reuse
```

### 2. Create

```bash
bash tools/spikes/gateway/spike.sh providers
```

```bash
bash tools/spikes/gateway/spike.sh base
```

```bash
bash tools/spikes/gateway/spike.sh entra
```

`apim` takes a few minutes.

```bash
bash tools/spikes/gateway/spike.sh apim
```

```bash
bash tools/spikes/gateway/spike.sh stub
```

```bash
bash tools/spikes/gateway/spike.sh api
```

Only for `init-env.sh new`. Deployments on one Foundry resource run one after another, so wait until the Haiku deployment reads `Succeeded` in the portal before the next block.

```bash
bash tools/spikes/gateway/spike.sh foundry
```

```bash
bash tools/spikes/gateway/spike.sh roles
```

```bash
bash tools/spikes/gateway/spike.sh agent-image
```

`agent` waits for the agent version to become `active`; that can take several minutes. Send back its last line.

```bash
bash tools/spikes/gateway/spike.sh agent
```

### 3. Probe

Send back the lines that start with `PASS`, `FAIL`, `GO`, `NO-GO`, `INCOMPLETE` or `PROBE ERROR`. None holds a personal value. If Claude's call fails, the `allowed-read` line carries `MODEL-ERROR` and the error, and the other three checks are still printed.

```bash
uv run python tools/spikes/gateway/probe.py
```

To measure the whole-policy swap as well, or if the kill switch fails with the named value:

```bash
uv run python tools/spikes/gateway/probe.py --mode policy
```

Add `--record build/gateway-spike-record` to either command to save what the checks judged: the agent's raw report, the kill-switch samples and Claude's raw answer. Those files become the evidence and the test fixtures, after a scan for IDs.

### 4. Teardown

Run each block only after the last line of the one before it started with `OK`.

`agent` first saves the identity of every agent version, so that `roles` can remove each one's role assignments. If it cannot read the versions, it deletes nothing. Send back its line that starts `agent identities in Entra before the delete`.

```bash
bash tools/spikes/gateway/teardown.sh agent
```

```bash
bash tools/spikes/gateway/teardown.sh roles
```

```bash
bash tools/spikes/gateway/teardown.sh rg
```

```bash
bash tools/spikes/gateway/teardown.sh apim-purge
```

Only for `init-env.sh new`:

```bash
bash tools/spikes/gateway/teardown.sh foundry-purge
```

```bash
bash tools/spikes/gateway/teardown.sh entra
```

Send back every line this prints. The first should end in `false`, each count should be `0`, and the last should read `0 of` the number of identities.

```bash
bash tools/spikes/gateway/teardown.sh check
```

```bash
bash tools/spikes/gateway/teardown.sh local
```

## Cost

An estimate, not a quote: about US$1 to US$2 for a day of spiking. API Management Consumption has its first million calls a month free. The stub keeps one 0.25 vCPU replica running; the registry is Basic. The hosted agent bills its 0.5 vCPU and 1 GiB while a session runs, up to its idle timeout (15 minutes by default). Haiku is called a few times.

## What the docs confirmed, and what the spike found

Checked against Microsoft Learn on 2026-12-01; found by the run of 2026-12-02.

Confirmed:
- API Management's MCP server features (expose an existing MCP server) apply to Developer, Basic, Basic v2, Standard, Standard v2, Premium and Premium v2, not Consumption ("Connect and govern existing MCP server").
- `validate-azure-ad-token` and `authentication-managed-identity` both work on the Consumption gateway (their policy reference pages).
- Hosted agents run in East US 2, get their own Entra agent identity at deploy time, and get tokens for it through `ManagedIdentityCredential` inside the sandbox ("Hosted agents", "Hosted agent token service reference").
- The Python SDK `azure-ai-projects` 2.11.0 has `HostedAgentDefinition`, `ContainerConfiguration`, `ProtocolVersionRecord`, and `instance_identity` with `principal_id` and `client_id` on an agent version (checked by importing the package).
- `AnthropicFoundryClient` in `agent-framework-anthropic` 1.0.0b261112 takes `azure_ad_token_provider`, and `MCPStreamableHTTPTool` takes `header_provider` and `allowed_tools` (checked by importing the packages).
- The pinned stub image and packages run: `stub_mcp.py` was exercised in process with `mcp` 1.30.0. The agent's image pins `mcp` 2.3.0, which is what Agent Framework 1.26.0 needs; the two speak to each other.

Not in the docs; the run showed each one:
- **A named value or policy change reaches a Consumption gateway within 60 s.** Reads were denied 12.3 to 42.7 s after the named-value command started (4 runs), and 10.3 s after a policy swap (1 run). Most of the longer times was the `az` command waiting; the gateway had obeyed by the first poll each time.
- **An agent identity can get a token for a custom app registration** (`api://<application ID>`), and the gateway accepted it.
- **The token's `oid` claim equals `instance_identity.principal_id`.**
- **Container Apps authentication enforces `allowedPrincipals.identities` for identity tokens.** It refused the agent's token with an empty 403 before the stub saw it, and admitted the gateway's.
- **A hosted agent without a virtual network reaches public endpoints** (`*.azure-api.net`, `*.azurecontainerapps.io`).
- **`az containerapp create --registry-identity system` grants pull access by itself.**
- **The Foundry role is named `Foundry Project Manager`.**
- **Consumption accepts `rawxml` policy with C# expressions,** including the outbound filter on `tools/list`.

Not run: `init-env.sh new`, so the `--allow-project-management` flag of `az cognitiveservices account create` is still unconfirmed.

Learned the hard way, and needed again in PR 5:
- **A hosted agent refuses environment variables named `FOUNDRY_*` or `AGENT_*`.** They are reserved for the platform.
- **Agent Framework's MCP tool needs `mcp` (2.2 or later, below 3) and `tenacity`.** `agent-framework-core` 1.26.0 installs neither. Without them the model call fails at run time, not at build time.
- **`mcp` 2.3.0 first sends `server/discover`,** which `policy.xml` refuses, then falls back to `initialize`. Seen on this Mac with the stub and a copy of the policy's method list; the live runs with the same client passed.
- **All versions of one agent shared one Entra identity,** and deleting the agent removed it from Entra.

## Tests

No network and no cloud in either file:
- `tests/spikes/gateway/test_probe.py` tests the probe's four checks, its kill-switch timing loop and its `--record` output against the answers recorded from the live run, with a fake clock. `tests/spikes/gateway/fixtures/README.md` says where each recorded answer comes from.
- `tests/spikes/gateway/test_deploy_agent.py` tests that the agent script saves every version's identity before it deletes the agent, and deletes nothing when it cannot read them.
