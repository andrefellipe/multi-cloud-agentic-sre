# Tool gateway fixtures (API Management in front of the read server)

Synthetic answers of the tool gateway's MCP endpoint, for the session's tests
(plan Step 31). They follow what the gateway spike (PR 0, ADR-0014) recorded:
the read server answers `tools/call` with a JSON-RPC result, not an event
stream, and the gateway answers a refused call with contract C9's deny body.
The tool result's text is a `PodListing` (`agents/contracts/k8s_read.py`). Pod
names, request IDs and messages are made up; no address, identity or token is in
them.

- `tools-call-listed.json`: three pods of `otel-demo`, in name order.
- `tools-call-rancher-denied.json`: the read server's answer when Rancher refused the token.
- `tools-call-other-namespace.json`: a listing for a namespace the session did not ask for.
- `denied-kill-switch.json`, `denied-not-in-catalogue.json`: C9 deny bodies (HTTP 403).
- `unauthorized.json`: the gateway's answer to a token it does not accept (HTTP 401).
