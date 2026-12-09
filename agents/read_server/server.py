"""The read server's MCP endpoint (LC19): one tool, ``k8s_read``, and no write tool.

Built up from the gateway spike's stub (``tools/spikes/gateway/stub_server``). It
serves MCP's Streamable HTTP transport at ``/mcp``, stateless and with JSON
answers, never an event stream, so the gateway can read and filter the bodies
(ADR-0014). Its only tool, ``k8s_read(namespace)``, lists the pods of a
namespace in :attr:`ReadServerSettings.allowed_namespaces` and answers with a
:class:`~agents.contracts.k8s_read.PodListing` as the tool result's text. A read
that failed is a listing with its error kind and ``isError`` set. A namespace
outside the list is refused, ``denied``, without a call to Rancher.

Who may call it (BR9.2). Container Apps authentication in front of it admits
only an Entra token issued to the gateway's managed identity. As a second check,
:class:`CallerCheck` refuses, with C9's deny body and 403, any request whose
authenticated principal (the object ID that Container Apps passes in
``X-MS-CLIENT-PRINCIPAL-ID``) is not ``ALLOWED_CALLER_OID``. A direct call from
the agent's identity therefore fails twice over (S16).

The Rancher token arrives with each call from the gateway, in ``X-Rancher-Token``
(SD-4). A call without it is refused, ``denied``. The server logs each read's
outcome, namespace, count or error kind, duration and incident ID (from the
gateway's ``X-Sre-Incident-Id``): never a pod name, never the token.

Its logs and metrics go to Application Insights as ``read-server``, signed in as
its own identity: ``APPLICATIONINSIGHTS_CONNECTION_STRING`` and ``AZURE_CLIENT_ID``
(ADR-0024). Without them it serves and exports nothing.

Run in its container with ``python -m agents.read_server.server``; it listens on
port 8080.
"""

from __future__ import annotations

import os
import re
import time
from typing import TYPE_CHECKING, Any, Final

import uvicorn
from mcp.server.fastmcp import Context, FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import CallToolResult, TextContent
from pydantic import ValidationError

from agents.contracts.incident import ReadErrorKind
from agents.contracts.k8s_read import TOOL_NAME, PodListing
from agents.read_server.rancher import RancherReader
from agents.read_server.settings import ReadServerSettings
from agents.telemetry import Telemetry, configure_export, flush

if TYPE_CHECKING:
    from starlette.types import ASGIApp, Receive, Scope, Send

PORT: Final = 8080
PRINCIPAL_HEADER: Final = b"x-ms-client-principal-id"
RANCHER_HEADER: Final = "x-rancher-token"
"""The header the gateway sets from its Key Vault named value (SD-4)."""
INCIDENT_HEADER: Final = "x-sre-incident-id"
DENIED_BODY: Final = b'{"decision":"denied","reason":"policy"}'
_INCIDENT_ID: Final = re.compile(r"^[0-9A-Za-z-]{1,64}$")


class CallerCheck:
    """ASGI middleware: refuse any request not from the allowed principal (403, BR9.2)."""

    def __init__(self, app: ASGIApp, allowed_oid: str, telemetry: Telemetry) -> None:
        if not allowed_oid:
            raise ValueError("ALLOWED_CALLER_OID is empty: refusing to start unchecked")
        self.app = app
        self.allowed_oid = allowed_oid.lower()
        self.telemetry = telemetry

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = dict(scope.get("headers", []))
        caller = headers.get(PRINCIPAL_HEADER, b"").decode("latin-1").strip().lower()
        if caller != self.allowed_oid:
            self.telemetry.log(
                "refused a caller that is not the gateway (BR9.2)",
                level="WARNING",
                outcome="denied",
                reason="policy",
            )
            await send(
                {
                    "type": "http.response.start",
                    "status": 403,
                    "headers": [(b"content-type", b"application/json")],
                }
            )
            await send({"type": "http.response.body", "body": DENIED_BODY})
            return
        await self.app(scope, receive, send)


def _result(listing: PodListing | None) -> CallToolResult:
    """The listing as the tool result; None for a namespace that is not even a name."""
    text = listing.model_dump_json() if listing is not None else "denied: namespace not allowed"
    return CallToolResult(
        content=[TextContent(type="text", text=text)],
        isError=listing is None or not listing.succeeded,
    )


def _refused(namespace: str) -> PodListing | None:
    try:
        return PodListing.failed(namespace, ReadErrorKind.DENIED)
    except ValidationError:
        return None


def _header(context: Context[Any, Any, Any], name: str) -> str:
    request = context.request_context.request
    headers = getattr(request, "headers", None)
    value = headers.get(name, "") if headers is not None else ""
    return value.strip() if isinstance(value, str) else ""


def create_server(
    settings: ReadServerSettings, reader: RancherReader, telemetry: Telemetry
) -> FastMCP:
    """The MCP server with its one tool. The Host header is the app's own name, behind
    Container Apps authentication and TLS, so MCP's localhost-only DNS-rebinding
    check is turned off explicitly, as in the spike."""
    server = FastMCP(
        "k8s-read",
        stateless_http=True,
        json_response=True,
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )
    allowed = frozenset(settings.allowed_namespaces)

    @server.tool(
        name=TOOL_NAME,
        description=(
            "List the pods of one Kubernetes namespace in the lab cluster, read-only. "
            "Returns the pod count and the first 50 pod names in name order."
        ),
    )
    async def k8s_read(namespace: str, ctx: Context[Any, Any, Any]) -> CallToolResult:
        began = time.monotonic()
        incident = _header(ctx, INCIDENT_HEADER)
        incident_id = incident if _INCIDENT_ID.fullmatch(incident) else None
        token = _header(ctx, RANCHER_HEADER)
        listing: PodListing | None
        if namespace not in allowed:
            listing, reason = _refused(namespace), "namespace_not_allowed"
        elif not token:
            listing, reason = _refused(namespace), "no_rancher_token"
        else:
            listing = await reader.list_pods(namespace, token)
            reason = listing.error_kind.value if listing.error_kind else "listed"
        succeeded = listing is not None and listing.succeeded
        telemetry.log(
            "k8s_read listed the pods" if succeeded else "k8s_read failed",
            level="INFO" if succeeded else "WARNING",
            outcome="ok" if succeeded else "failed",
            reason=reason,
            incident_id=incident_id,
            duration_ms=int((time.monotonic() - began) * 1000),
        )
        return _result(listing)

    return server


def create_app(
    settings: ReadServerSettings,
    *,
    reader: RancherReader | None = None,
    telemetry: Telemetry | None = None,
) -> tuple[ASGIApp, FastMCP]:
    """The ASGI app (caller check, then MCP) and its MCP server, whose session manager
    the app's lifespan runs."""
    telemetry = telemetry or Telemetry("read_server")
    reader = reader or RancherReader(
        settings.rancher_url,
        settings.cluster_name,
        cluster_id=settings.cluster_id,
        timeout_seconds=settings.timeout_seconds,
        address=settings.rancher_address,
    )
    server = create_server(settings, reader, telemetry)
    app = CallerCheck(server.streamable_http_app(), settings.allowed_caller_oid, telemetry)
    return app, server


SERVICE_NAME: Final = "read-server"
"""The role name its telemetry carries in Application Insights."""


def main() -> None:
    """Read the settings and serve on port 8080, behind Container Apps authentication."""
    configure_export(service_name=SERVICE_NAME)
    app, _ = create_app(ReadServerSettings.from_environ(os.environ))
    try:
        uvicorn.run(app, host="0.0.0.0", port=PORT)  # noqa: S104 - in a container behind its ingress
    finally:
        flush()


if __name__ == "__main__":
    main()
