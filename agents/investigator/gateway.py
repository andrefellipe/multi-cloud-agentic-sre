"""The AgentCore Gateway as an MCP client (contract C9, SD-3, ADR-0002).

The Gateway's inbound authorizer is AWS_IAM: every request to it is signed with
Signature Version 4 for the service ``bedrock-agentcore``, with the caller's own
credentials, read when the request is sent. In the lab the caller is the agent
runtime's role; the skeleton verification probes the Gateway with your admin
profile. No secret travels on this hop: the Gateway adds the Rancher token itself,
from its credential provider, on its own hop to the server (ADR-0002).

Each call opens one MCP session over streamable HTTP, initializes it, makes the
call and closes it, all within one time limit (C9: 30 seconds a call). What can
go wrong is sorted into the kinds a ReadCheck records (BR5.6):

- ``timeout``: the time limit passed;
- ``denied``: the Gateway refused the caller (HTTP 401 or 403), or the tool is not
  in its catalogue (``not_in_catalogue``, BR7.2);
- ``unreachable``: no connection, or the Gateway answered 404, 429, 5xx or an
  internal error, which it does when it cannot reach its target;
- ``invalid_response``: anything else that came back unreadable.

Messages name a status or an error class, never a request or response body.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Generator, Iterator, Mapping
from dataclasses import dataclass
from datetime import timedelta
from typing import TYPE_CHECKING, Final

import anyio
import httpx
from botocore.auth import SigV4Auth as BotocoreSigV4Auth
from botocore.awsrequest import AWSRequest
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from mcp.shared.exceptions import McpError
from mcp.types import (
    CONNECTION_CLOSED,
    INTERNAL_ERROR,
    METHOD_NOT_FOUND,
    CallToolResult,
    Implementation,
    PaginatedRequestParams,
    TextContent,
)

from agents.contracts.incident import DenyReason, ReadErrorKind

if TYPE_CHECKING:
    import boto3
    from botocore.credentials import ReadOnlyCredentials

GATEWAY_SERVICE: Final = "bedrock-agentcore"
CALL_TIMEOUT_SECONDS: Final = 30.0
"""C9: each tool call through the Gateway takes 30 seconds at most."""

CLIENT_INFO: Final = Implementation(name="sre-lab-skeleton", version="1.0.0")
_SIGNATURE_HEADERS: Final = ("Authorization", "X-Amz-Date", "X-Amz-Security-Token")
_UNKNOWN_TOOL_WORDS: Final = (
    "unknown tool",
    "tool not found",
    "no such tool",
    "not found in the catalog",
    "invalid tool",
)
_REQUEST_TIMEOUT: Final = 408
_SESSION_TERMINATED: Final = 32600


class GatewayError(Exception):
    """A Gateway call that returned no result, sorted into a ReadCheck error kind."""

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


CredentialSource = Callable[[], "ReadOnlyCredentials | None"]


def session_credentials(session: boto3.Session) -> CredentialSource:
    """The session's current credentials, read at each request, so refreshed ones are used."""

    def read() -> ReadOnlyCredentials | None:
        credentials = session.get_credentials()
        return credentials.get_frozen_credentials() if credentials is not None else None

    return read


class SigV4Auth(httpx.Auth):
    """Signs each request with Signature Version 4: the Gateway's AWS_IAM inbound auth (SD-3)."""

    requires_request_body = True

    def __init__(
        self, credentials: CredentialSource, region: str, service: str = GATEWAY_SERVICE
    ) -> None:
        self._credentials = credentials
        self._region = region
        self._service = service

    def auth_flow(self, request: httpx.Request) -> Generator[httpx.Request, httpx.Response, None]:
        credentials = self._credentials()
        if credentials is None:
            raise GatewayError(
                ReadErrorKind.DENIED, "no AWS credentials to sign with", DenyReason.POLICY
            )
        headers = {}
        if "content-type" in request.headers:
            headers["Content-Type"] = request.headers["content-type"]
        unsigned = AWSRequest(
            method=request.method, url=str(request.url), data=request.content, headers=headers
        )
        BotocoreSigV4Auth(credentials, self._service, self._region).add_auth(unsigned)
        for name in _SIGNATURE_HEADERS:
            value = unsigned.headers.get(name)
            if value is not None:
                request.headers[name] = value
        yield request


def _leaves(error: BaseException) -> Iterator[BaseException]:
    """Every exception inside ``error``: through exception groups, and through causes."""
    pending = [error]
    seen: set[int] = set()
    while pending:
        current = pending.pop(0)
        if id(current) in seen:
            continue
        seen.add(id(current))
        if isinstance(current, BaseExceptionGroup):
            pending.extend(current.exceptions)
            continue
        yield current
        if current.__cause__ is not None:
            pending.append(current.__cause__)


def _from_status(status: int) -> GatewayError:
    if status in (401, 403):
        return GatewayError(ReadErrorKind.DENIED, f"HTTP {status}", DenyReason.POLICY)
    if status in (_REQUEST_TIMEOUT, 504):
        return GatewayError(ReadErrorKind.TIMEOUT, f"HTTP {status}")
    if status in (404, 429) or status >= 500:
        return GatewayError(ReadErrorKind.UNREACHABLE, f"HTTP {status}")
    return GatewayError(ReadErrorKind.INVALID_RESPONSE, f"HTTP {status}")


def names_unknown_tool(text: str) -> bool:
    """Whether an error's words say the tool is not in the catalogue (BR7.2).

    The Gateway may refuse an unlisted tool with a JSON-RPC error, or with a tool
    result flagged as an error; both say so in words like these.
    """
    lowered = text.lower()
    return any(words in lowered for words in _UNKNOWN_TOOL_WORDS)


def _from_mcp_error(error: McpError) -> GatewayError:
    code = error.error.code
    message = error.error.message.lower()
    if code == _REQUEST_TIMEOUT:
        return GatewayError(ReadErrorKind.TIMEOUT, "no answer within the time limit")
    if code == METHOD_NOT_FOUND or names_unknown_tool(message):
        return GatewayError(
            ReadErrorKind.DENIED, "the tool is not in the catalogue", DenyReason.NOT_IN_CATALOGUE
        )
    if any(words in message for words in ("unauthorized", "forbidden", "access denied")):
        return GatewayError(ReadErrorKind.DENIED, f"JSON-RPC {code}", DenyReason.POLICY)
    if code in (INTERNAL_ERROR, CONNECTION_CLOSED, _SESSION_TERMINATED):
        return GatewayError(ReadErrorKind.UNREACHABLE, f"JSON-RPC {code}")
    return GatewayError(ReadErrorKind.INVALID_RESPONSE, f"JSON-RPC {code}")


def classify(error: BaseException) -> GatewayError | None:
    """Sort what a Gateway call raised into a ReadCheck error kind; None for anything else."""
    for leaf in _leaves(error):
        if isinstance(leaf, GatewayError):
            return leaf
        if isinstance(leaf, TimeoutError | httpx.TimeoutException):
            return GatewayError(ReadErrorKind.TIMEOUT, "no answer within the time limit")
        if isinstance(leaf, httpx.HTTPStatusError):
            return _from_status(leaf.response.status_code)
        if isinstance(leaf, httpx.TransportError):
            return GatewayError(ReadErrorKind.UNREACHABLE, type(leaf).__name__)
        if isinstance(leaf, McpError):
            return _from_mcp_error(leaf)
    return None


def _reply(result: CallToolResult) -> ToolReply:
    texts = [item.text for item in result.content if isinstance(item, TextContent)]
    return ToolReply(is_error=bool(result.isError), text="\n".join(texts))


class GatewayClient:
    """MCP calls to the Gateway: one session per call, signed, within the time limit."""

    def __init__(
        self,
        url: str,
        auth: httpx.Auth,
        *,
        timeout_seconds: float = CALL_TIMEOUT_SECONDS,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._url = url
        self._auth = auth
        self._timeout = timeout_seconds
        self._transport = transport

    async def call_tool(self, name: str, arguments: Mapping[str, object]) -> ToolReply:
        """Call one tool. Raises GatewayError when no result came back."""

        async def call(session: ClientSession) -> ToolReply:
            result = await session.call_tool(
                name, dict(arguments), read_timeout_seconds=timedelta(seconds=self._timeout)
            )
            return _reply(result)

        return await self._run(call)

    async def list_tools(self) -> tuple[str, ...]:
        """The names of every tool in the Gateway's catalogue, as the caller sees them."""

        async def names(session: ClientSession) -> tuple[str, ...]:
            found: list[str] = []
            params: PaginatedRequestParams | None = None
            while True:
                page = await session.list_tools(params=params)
                found.extend(tool.name for tool in page.tools)
                if not page.nextCursor:
                    return tuple(found)
                params = PaginatedRequestParams(cursor=page.nextCursor)

        return await self._run(names)

    async def _run[T](self, use: Callable[[ClientSession], Awaitable[T]]) -> T:
        try:
            with anyio.fail_after(self._timeout):
                async with (
                    httpx.AsyncClient(
                        auth=self._auth,
                        transport=self._transport,
                        timeout=httpx.Timeout(self._timeout),
                        follow_redirects=False,
                    ) as http,
                    streamable_http_client(self._url, http_client=http) as (read, write, _),
                    ClientSession(read, write, client_info=CLIENT_INFO) as session,
                ):
                    await session.initialize()
                    return await use(session)
        except (Exception, BaseExceptionGroup) as error:
            sorted_error = classify(error)
            if sorted_error is None:
                raise
            raise sorted_error from error
