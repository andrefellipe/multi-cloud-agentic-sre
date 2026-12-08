# ADR-0022: The read server runs on Container Apps behind the gateway, and reaches Rancher privately

- Status: Accepted
- Date: 2026-12-08
- Requirements: REQ-109, REQ-102, REQ-103, REQ-110, REQ-110.2, REQ-100, REQ-050, REQ-107; contract C9; business rules BR9.1 to BR9.3; security design SD-4

## Context

[ADR-0014](0014-tool-gateway-choice.md) chose API Management, Consumption tier, as the agents' tool gateway, and left two things for PR 5 to decide before its Terraform was written:

- **Where the read server runs.** The design assumed the Rancher VM ([ADR-0007](0007-read-server-on-the-rancher-host.md), from the AWS build). The spike proved the access control only for a server on Container Apps: the platform admitted the gateway's identity and refused every other one, with no code of ours.
- **How the read server reaches Rancher.** Rancher's API is open only to your allowlist on its public address. Consumption has no fixed outbound address, and neither does a Container Apps environment unless it is given a NAT gateway.

It also left the gateway's own build to PR 5: the catalogue policy against the real read server, the kill switch, the Entra token check, the Rancher token's path (SD-4), and a decision record for every refusal, with the incident ID (REQ-110).

Constraints:

- the Azure budget of US$200 a month, with u1 well inside it (REQ-130);
- no path around the gateway (REQ-109, BR9.2), and the Rancher token readable by the gateway's identity alone (REQ-103, SD-4);
- every change through Terraform, applied by you; the coding agent's sign-in is read-only.

## Decision

1. **Our own read server.** The read server is `agents/read_server` (LC19), built up from the spike's stub: one tool, `k8s_read`, that lists the pods of an allowed namespace through Rancher, and no write tool. It answers JSON, never an event stream, so the gateway can read and filter its bodies. It runs as the container app `ca-read-server` on Container Apps, one replica kept up while the lab exists, pulled by digest from the permanent layer's registry with its own identity.

2. **Network option (a).** The Container Apps environment `cae-sre-lab` is a workload-profiles environment on its own /27, `snet-read-server`, delegated to `Microsoft.App/environments`, in the lab's virtual network. Its ingress is external, so the gateway can reach it. There is no NAT gateway. Rancher's NSG gets one rule: TCP 443 from that /27 alone to Rancher's private address. The read server connects to that address and sends Rancher's host name as the TLS server name (`RANCHER_ADDRESS` beside `RANCHER_URL`), so the certificate is checked as usual and no Private DNS zone is needed.

3. **Only the gateway may call it.** Container Apps authentication on the read server returns 401 to a call without a token, and admits only a token for the `sre-lab-mcp` audience issued to the gateway's managed identity (`allowedPrincipals.identities`). The server checks the caller's object ID again itself.

4. **The Rancher token's path (SD-4).** The gateway sends the agent's Rancher token to the read server in `X-Rancher-Token`, from the named value `rancher-token`, which is backed by the Key Vault secret `rancher-agent-token`. The gateway's identity holds Key Vault Secrets User on that one secret. The agent's identity holds no role on the vault. Request tracing stays off: the API takes no subscription, so no caller can ask for a trace, and the diagnostic logs no header but the incident ID and no body. The gateway refreshes its copy every four hours; after the Rancher script issues a new token, the runbook refreshes it at once.

5. **The read server's address.** The permanent layer creates the named value `read-server-url` with a placeholder, `https://read-server.invalid`, and never sets it again. The lab layer writes the read server's address into it with `azapi_update_resource` on each apply, so the permanent layer never depends on the lab.

6. **The gateway's policy (`infra/azure/permanent/policies/tool-gateway.xml`).** Written by hand, since Consumption has no native MCP features. For every call, in this order:
   1. the incident ID from `X-Sre-Incident-Id`, kept only when it has the shape of one;
   2. the kill switch, the named value `kill-switch`: anything but `off` refuses with `kill_switch`;
   3. the JSON-RPC method, among the six the spike proved, and for `tools/call` the tool, among the catalogue named value `tool-catalogue` (`k8s_read` alone); anything else is refused with `policy` or `not_in_catalogue`;
   4. the caller's Entra token for the gateway's audience, whose `oid` must be the hosted agent's identity (the named value `agent-oid`), else 401;
   5. the backend call, with the gateway's own token for the read server and the Rancher token.

   Every refusal, and every allowed `tools/call`, writes a trace to `appi-sre-lab` with the decision, the reason, the method, the tool and the incident ID. That log is kept 30 days in the permanent layer's Log Analytics workspace (REQ-110.2). The answer to `tools/list` is cut down to the catalogue.

7. **The kill switch's value is yours.** Terraform creates `kill-switch` as `off` and ignores its value afterwards, so an apply never turns a switch you turned on back off.

8. **The hosted agent's roles wait for its identity.** The agent's identity exists only once `tools/deploy/hosted_agent.py` has deployed it. Its object ID then goes into App Configuration, and a second apply of the permanent layer grants its roles, admits it at the gateway, and connects the starter to it.

## Options considered

Where the read server runs:

- **SUSE's `rancher-ai-mcp` in K3s on the Rancher VM, as on AWS (ADR-0007).** Lost: the VM's port would have to be opened to the `AzureCloud.EastUS2` service tag, which is every Azure customer in the region, because Consumption has no fixed address; and the token check in front of it would be code we write and run on the VM. Its tool names and answers would also need a new catalogue and a new filter.
- **`rancher-ai-mcp` on Container Apps, run with `--insecure`.** Lost: it would skip the check of Rancher's certificate, and still answer with its own tools and shapes. Our server is one tool, the contract C9 already describes, with the spike's access control unchanged.

How the read server reaches Rancher:

- **(b) A NAT gateway with a fixed address, allow-listed on Rancher's public NSG.** Lost: a NAT gateway and its address are billed by the hour for as long as the lab exists, and it opens Rancher's public address to one more source when a private path exists.
- **(c) A Private DNS zone that resolves Rancher's host name to its private address.** Lost: another zone and link to keep in step with the public one, for a name the read server can send itself as the TLS server name.

The order of the policy:

- **The token check first, as in the spike.** Lost: a refusal by the kill switch or the catalogue is the same for every caller and leaks nothing the public repository does not hold, and with the token check first, `tools/skeleton/verify.py` could not prove the catalogue's refusal and its decision record from your terminal, because no identity of yours is the agent's.

## Consequences

- **Two applies of the permanent layer on the first build**, around the hosted agent's deploy (runbook steps 3 and 9). Later deploys keep the same identity: all versions of one agent share it (ADR-0014).
- **PR 5 lands in two pull requests, as PR 2 did.** The lab reads outputs that the permanent layer gains with PR 5, so CI cannot plan the lab's change until the permanent layer is applied. PR 5a holds the code, the images and the permanent layer; PR 5b, once PR 5a is merged and applied, the read server's resources in the lab layer.
- **A token rotation needs a refresh.** Until the runbook's refresh, or for up to four hours, the gateway sends a token Rancher has deleted, and reads end `denied`.
- **One replica of the read server stays up while the lab exists.** A start from zero could take longer than the 30 seconds the session waits for a tool call (BR5.5) and end the skeleton's one read `read_failed`. The replica costs about US$0.008 an hour when idle, and goes with the lab at teardown.
- **The Container Apps environment has public addresses while the lab exists.** An external workload-profiles environment gets an ingress address, and outbound traffic leaves through Azure's own addresses. What that adds to the bill is checked on the first bill after the apply.
- **The policy names MCP methods one by one**, as ADR-0014 noted: a newer client can be refused until the list is updated. It fails closed.
- **Guardrails.** The policy, the gateway's named values, the NSG rule, the read server's authentication and the hosted agent's roles are safety controls: a change to any of them needs the `guardrail-change` label.

Open, for the first apply and the review:

- **The agent's role on Claude** is Cognitive Services User on the Foundry resource. A narrower custom role, with only the data actions for model inference, would be better if Foundry accepts it.
- **The starter's role on the agent** is scoped to the agent itself (`<project>/agents/sre-skeleton`). If Azure refuses a role at that scope, it moves to the project's.

## Security

- **No path around the gateway (REQ-109, BR9.2).** The read server's ingress is public, but Container Apps answers 401 to a call without a token and admits only the gateway's identity; the server checks the object ID again. The agent's own token is refused at both. `verify.py` checks the 401, the admitted identities, and that the agent holds no role on the vault.
- **Rancher stays private to the read server.** The only new path to Rancher is TCP 443 from the read server's /27 to its private address. Rancher's public address keeps its allowlist. The subnet has no default outbound access and no NAT gateway.
- **The Rancher token** lives in Key Vault and in the gateway's named value, marked secret. It travels only on the gateway's hop to the read server, over TLS, and is never logged: the diagnostic logs no body and no header but the incident ID, and neither the read server nor the session ever writes it.
- **The gateway's identity can get tokens for the read server**, so whoever can edit its policy can act as the gateway, as ADR-0014 noted. Editing it is limited to you; the CI plan identity is read-only.
- **Refusals before the token check** tell an anonymous caller whether the kill switch is on and which tools are outside the catalogue. Both are in the public repository already, and no refusal reaches the read server.

## AI involvement

Claude laid out the options for the read server, its network and the token's path in the plan for PR 5, and you chose: our own read server, network option (a), the SD-4 path through a Key Vault named value with request tracing off, and the placeholder address that the lab layer updates. Claude then wrote this ADR, the Terraform of the gateway, Foundry, the registry and the read server, the policy, the hosted agent's deploy script, the port of `tools/skeleton/verify.py` and the tests. It checked the providers' schemas at their pinned versions, the azure-ai-projects SDK's source, and Microsoft Learn; context7 refused its key.

One choice in this ADR is Claude's, made while building, for you to accept or reject at review: the order of the policy, with the refusals before the token check. Claude first scaled the read server to zero to save cost, and reversed that before review to one replica, because a cold start could outlast the session's 30-second call. You chose to split PR 5 into 5a and 5b, as PR 2 was.
