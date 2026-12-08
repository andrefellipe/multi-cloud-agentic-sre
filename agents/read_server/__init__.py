"""The Kubernetes read server (LC19): one MCP tool, ``k8s_read``, behind the tool gateway.

It runs on Azure Container Apps (the decision of 2026-12-08; ADR-0022 records it
with plan Step 33) and is reachable only through the gateway (BR9.2):

- :mod:`agents.read_server.settings`: what it is wired to;
- :mod:`agents.read_server.rancher`: the read itself, through Rancher's
  Kubernetes proxy for the lab cluster, over TLS with Rancher's certificate
  checked (ADR-0002, ADR-0007);
- :mod:`agents.read_server.server`: the MCP server (stateless, JSON answers) and
  its caller check, and ``main()``, the container's entry point.
"""
