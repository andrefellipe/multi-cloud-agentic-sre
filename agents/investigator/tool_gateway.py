"""The tool gateway (LC7, API Management) as a one-request MCP client (contract C9, BR9, SD-4).

The session reaches its one tool only through the gateway (BR9.2). Each call is
one HTTPS ``POST`` of a JSON-RPC ``tools/call`` message to the gateway's MCP
address, with no session: the read server behind it is stateless and answers
JSON, not an event stream, so the gateway's policy can read the bodies (ADR-0014).
The gateway's policy accepts the methods ``initialize``, ``notifications/*``,
``ping``, ``tools/list`` and ``tools/call``; this client sends only the last.

Who calls. The request carries an Entra access token of the hosted agent's own
identity for the gateway's audience (``api://...``), which the gateway checks,
with the agent identity's object ID, before anything else. No tool credential
travels on this hop: the gateway adds the Rancher token on its own hop to the
read server (SD-4). The request also names the incident, in the header
``X-Sre-Incident-Id``, so the gateway can log a denial with it (C9, BR9.3).

Each call takes 30 seconds at most, token included (C9). What can go wrong is
sorted into the kinds a ReadCheck records (BR5.6):

- ``timeout``: the time limit passed, or the gateway answered 408 or 504;
- ``denied``: the gateway refused the call (401 or 403). A 403 carries C9's deny
  body, ``{"decision": "denied", "reason": ...}``, whose reason is kept
  (``kill_switch``, ``not_in_catalogue``, ``policy``...);
- ``unreachable``: no token for the gateway, no connection, or the gateway
  answered 404, 429 or 5xx;
- ``invalid_response``: anything else that came back unreadable.

Messages name a status or an error class, never a request or response body, and
never the token.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final

import httpx

from agents.contracts.incident import DenyReason, ReadErrorKind

if TYPE_CHECKING:
    from azure.core.credentials import TokenCredential

__all__ = [
    "CALL_TIMEOUT_SECONDS",
    "INCIDENT_HEADER",
    "MCP_PROTOCOL_VERSION",
    "GatewayClient",
    "GatewayError",
    "TokenSource",
    "ToolReply",
    "gateway_token",
]

CALL_TIMEOUT_SECONDS: Final = 30.0
"""C9: each tool call through the gateway takes 30 seconds at most."""

MCP_PROTOCOL_VERSION: Final = "2025-06-18"
"""The MCP revision the read server and the gateway spike were tested with."""

INCIDENT_HEADER: Final = "X-Sre-Incident-Id"
MAX_ANSWER_BYTES: Final = 256 * 1024
"""A pod listing of 50 names is a few kilobytes; anything far larger is not one."""

_TIMEOUT_STATUSES: Final = frozenset({408, 504})
_UNREACHABLE_STATUSES: Final = frozenset({404, 429})

TokenSource = Callable[[], str]
"""Returns a bearer token for the gateway. It may block, so it runs in a worker thread."""


class GatewayError(Exception):
    """A gateway call that returned no tool result, sorted into a ReadCheck error kind."""

    def __init__(
        self, kind: ReadErrorKind, detail: str, deny_reason: DenyReason | None = None
    ) -> None:
        super().__init__(f"{kind}: {detail}")
        self.kind = kind
        self.detail = detail
        self.deny_reason = deny_reason


@dataclass(frozen=True)
class ToolReply:
    """What a tool call returned: its text content, and whether the server flagged an error."""

    is_error: bool
    text: str


def gateway_token(credential: TokenCredential, audience: str) -> TokenSource:
    """The agent identity's token for the gateway's audience, e.g. ``api://<app ID>``."""
    scope = audience.rstrip("/") + "/.default"

    def token() -> str:
        return str(credential.get_token(scope).token)

    return token


def _deny_reason(response: httpx.Response) -> DenyReason:
    """C9's deny body names the reason; a body without one is a policy denial."""
    try:
        reason = response.json().get("reason")
        return DenyReason(reason)
    except (ValueError, AttributeError, TypeError):
        return DenyReason.POLICY


def _from_status(response: httpx.Response) -> GatewayError:
    status = response.status_code
    if status == 401:
        return GatewayError(ReadErrorKind.DENIED, "HTTP 401", DenyReason.POLICY)
    if status == 403:
        reason = _deny_reason(response)
        return GatewayError(ReadErrorKind.DENIED, f"HTTP 403 {reason}", reason)
    if status in _TIMEOUT_STATUSES:
        return GatewayError(ReadErrorKind.TIMEOUT, f"HTTP {status}")
    if status in _UNREACHABLE_STATUSES or status >= 500:
        return GatewayError(ReadErrorKind.UNREACHABLE, f"HTTP {status}")
    return GatewayError(ReadErrorKind.INVALID_RESPONSE, f"HTTP {status}")


def _reply(document: Any) -> ToolReply:
    """The tool result of a JSON-RPC answer, or GatewayError when it holds none."""
    if not isinstance(document, dict) or document.get("jsonrpc") != "2.0":
        raise GatewayError(ReadErrorKind.INVALID_RESPONSE, "not a JSON-RPC answer")
    error = document.get("error")
    if isinstance(error, dict):
        raise GatewayError(ReadErrorKind.INVALID_RESPONSE, f"JSON-RPC error {error.get('code')}")
    result = document.get("result")
    content = result.get("content") if isinstance(result, dict) else None
    if not isinstance(result, dict) or not isinstance(content, list):
        raise GatewayError(ReadErrorKind.INVALID_RESPONSE, "no tool result")
    texts = [
        item["text"]
        for item in content
        if isinstance(item, dict)
        and item.get("type") == "text"
        and isinstance(item.get("text"), str)
    ]
    if not texts:
        raise GatewayError(ReadErrorKind.INVALID_RESPONSE, "no text in the tool result")
    return ToolReply(is_error=result.get("isError") is True, text=texts[0])


class GatewayClient:
    """Calls one tool through the gateway, one request a call."""

    def __init__(
        self,
        url: str,
        token: TokenSource,
        *,
        timeout_seconds: float = CALL_TIMEOUT_SECONDS,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        if not url.startswith("https://"):
            raise ValueError("the gateway's address must be an https URL")
        self._url = url
        self._token = token
        self._timeout = timeout_seconds
        self._transport = transport

    async def call_tool(
        self, name: str, arguments: Mapping[str, object], *, incident_id: str | None = None
    ) -> ToolReply:
        """Call ``name`` with ``arguments``; raise GatewayError when no tool result comes back."""
        try:
            async with asyncio.timeout(self._timeout):
                return await self._call(name, arguments, incident_id)
        except TimeoutError as error:
            raise GatewayError(ReadErrorKind.TIMEOUT, "no answer in time") from error

    async def _call(
        self, name: str, arguments: Mapping[str, object], incident_id: str | None
    ) -> ToolReply:
        try:
            token = await asyncio.to_thread(self._token)
        except Exception as error:  # the identity endpoint gave no token: nothing was sent
            raise GatewayError(
                ReadErrorKind.UNREACHABLE, f"no token for the gateway: {type(error).__name__}"
            ) from error
        message = {
            "jsonrpc": "2.0",
            "id": str(uuid.uuid4()),
            "method": "tools/call",
            "params": {"name": name, "arguments": dict(arguments)},
        }
        headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/json, text/event-stream",
            "Content-Type": "application/json",
            "MCP-Protocol-Version": MCP_PROTOCOL_VERSION,
        }
        if incident_id:
            headers[INCIDENT_HEADER] = incident_id
        try:
            async with httpx.AsyncClient(
                transport=self._transport,
                timeout=httpx.Timeout(self._timeout),
                follow_redirects=False,
            ) as client:
                response = await client.post(
                    self._url, content=json.dumps(message).encode("utf-8"), headers=headers
                )
        except httpx.TimeoutException as error:
            raise GatewayError(ReadErrorKind.TIMEOUT, type(error).__name__) from error
        except httpx.TransportError as error:
            raise GatewayError(ReadErrorKind.UNREACHABLE, type(error).__name__) from error
        if response.status_code != 200:
            raise _from_status(response)
        if len(response.content) > MAX_ANSWER_BYTES:
            raise GatewayError(ReadErrorKind.INVALID_RESPONSE, "the answer is too large")
        if not response.headers.get("content-type", "").startswith("application/json"):
            raise GatewayError(ReadErrorKind.INVALID_RESPONSE, "the answer is not JSON")
        try:
            document = response.json()
        except ValueError as error:
            raise GatewayError(ReadErrorKind.INVALID_RESPONSE, "the answer is not JSON") from error
        return _reply(document)
