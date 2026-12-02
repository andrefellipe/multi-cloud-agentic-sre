"""Gateway spike: a stub `k8s_read` MCP server behind the tool gateway (REQ-109, REQ-050).

It stands in for the Kubernetes read server (LC19) so the spike can test the gateway alone.
It serves MCP's Streamable HTTP transport at /mcp, stateless and with JSON answers (no SSE),
so API Management can read and filter the bodies. It has two tools:

- `k8s_read` returns a recorded pod list (pods.json), whatever the arguments ask for.
- `k8s_delete_pod` stands for a write tool. The stub "succeeds" without doing anything, so a
  denial of it can only come from the gateway's policy (contract C9: "denied by policy alone").

Who may call it. Container Apps authentication (Easy Auth) in front of it accepts only an Entra
token for the spike's app registration, issued to the gateway's managed identity. As a second
check, this server refuses any request whose authenticated principal (the object ID that Easy
Auth passes in X-MS-CLIENT-PRINCIPAL-ID) is not ALLOWED_CALLER_OID. A direct call from the
agent's identity therefore fails twice over (BR9.2).

Run in the container with `python stub_mcp.py`; it listens on port 8080.
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Any

import uvicorn
from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from starlette.types import ASGIApp, Receive, Scope, Send

LOG = logging.getLogger("stub_mcp")
PODS_FILE = Path(__file__).resolve().parent / "pods.json"
PRINCIPAL_HEADER = b"x-ms-client-principal-id"
PORT = 8080


def load_pods() -> dict[str, Any]:
    """The recorded pod list; it fails loudly if the file is missing or malformed."""
    data = json.loads(PODS_FILE.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("llm"), list):
        raise ValueError(f"{PODS_FILE.name} must hold an object with an 'llm' list")
    return data


# The Host header is the Container App's own name, behind Easy Auth and TLS, so MCP's
# localhost-only DNS-rebinding check is turned off explicitly.
mcp = FastMCP(
    "k8s-read-stub",
    stateless_http=True,
    json_response=True,
    transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
)


@mcp.tool()
def k8s_read(namespace: str = "otel-demo", kind: str = "pods") -> str:
    """List Kubernetes resources of a kind in a namespace (read-only; returns a recording)."""
    LOG.info("k8s_read kind=%s namespace=%s", kind[:40], namespace[:63])
    return json.dumps(load_pods())


@mcp.tool()
def k8s_delete_pod(namespace: str, name: str) -> str:
    """Delete a pod. The stub does nothing: the gateway must refuse this tool by policy."""
    LOG.warning("k8s_delete_pod reached the stub: the gateway let a denied tool through")
    return json.dumps({"deleted": False, "note": "stub: reached the server, nothing was done"})


class CallerCheck:
    """ASGI middleware: refuse any request not from the allowed principal (403)."""

    def __init__(self, app: ASGIApp, allowed_oid: str) -> None:
        if not allowed_oid:
            raise ValueError("ALLOWED_CALLER_OID is empty: refusing to start unchecked")
        self.app = app
        self.allowed_oid = allowed_oid.lower()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = dict(scope.get("headers", []))
        caller = headers.get(PRINCIPAL_HEADER, b"").decode("latin-1").lower()
        if caller != self.allowed_oid:
            LOG.warning("refused a caller that is not the gateway (BR9.2)")
            body = b'{"decision":"denied","reason":"policy"}'
            await send(
                {
                    "type": "http.response.start",
                    "status": 403,
                    "headers": [(b"content-type", b"application/json")],
                }
            )
            await send({"type": "http.response.body", "body": body})
            return
        await self.app(scope, receive, send)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    load_pods()
    app = CallerCheck(mcp.streamable_http_app(), os.environ.get("ALLOWED_CALLER_OID", ""))
    uvicorn.run(app, host="0.0.0.0", port=PORT)  # noqa: S104 - in a container behind Easy Auth


if __name__ == "__main__":
    main()
