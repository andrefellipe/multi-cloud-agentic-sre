"""Tests of the Gateway client and of k8s_read's reading of the tool's answer (plan Step 35).

The Gateway is stood in for by an MCP server built with the MCP SDK's FastMCP, run
in-process behind httpx's ASGI transport: the client speaks real MCP over
streamable HTTP to it, signed as it signs for the Gateway. Failures come from
httpx mock transports. Nothing reaches a network.
"""

import asyncio
import json
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
import pytest
from botocore.credentials import ReadOnlyCredentials
from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from mcp.shared.exceptions import McpError
from mcp.types import INTERNAL_ERROR, METHOD_NOT_FOUND, ErrorData

from agents.contracts.incident import DenyReason, ReadErrorKind
from agents.investigator.gateway import (
    GatewayClient,
    GatewayError,
    SigV4Auth,
    ToolReply,
    classify,
)
from agents.investigator.k8s_read import K8sRead, UnreadableListingError, error_kind_of, pod_names
from tests.u1.session.scripted import GATEWAY_TOOL, StubGateway

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
URL = "https://gateway.test/mcp"
CREDENTIALS = ReadOnlyCredentials("AKIDEXAMPLE", "wJalrXUtnFEMIEXAMPLEKEY", "session-token-example")


def listing() -> str:
    return (FIXTURES / "gateway" / "list-pods-otel-demo.json").read_text(encoding="utf-8")


class RecordingTransport(httpx.AsyncBaseTransport):
    """Passes requests to the in-process server, and keeps their headers."""

    def __init__(self, inner: httpx.AsyncBaseTransport) -> None:
        self.inner = inner
        self.headers: list[httpx.Headers] = []

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        self.headers.append(request.headers.copy())
        return await self.inner.handle_async_request(request)


@asynccontextmanager
async def gateway_like_server(slow: bool = False) -> AsyncIterator[RecordingTransport]:
    """An MCP server with the Gateway's one tool, running for the duration of the block."""
    server = FastMCP(
        "gateway-like",
        stateless_http=True,
        json_response=True,
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )

    @server.tool(name=GATEWAY_TOOL)
    async def list_kubernetes_resources(
        cluster: str, namespace: str, kind: str, limit: int = 100
    ) -> str:
        if slow:
            await asyncio.sleep(5)
        return listing()

    app = server.streamable_http_app()
    async with server.session_manager.run():
        yield RecordingTransport(httpx.ASGITransport(app=app))


def test_req_050_gateway_calls_are_signed_and_return_the_tools_answer() -> None:
    """REQ-050, SD-3: the client reaches the one tool over MCP, every request signed.

    Inbound to the Gateway is AWS_IAM: each request carries a Signature Version 4
    signature for bedrock-agentcore in the Region, made with the caller's
    credentials, and no other secret.
    """

    async def scenario() -> tuple[tuple[str, ...], ToolReply, list[httpx.Headers]]:
        async with gateway_like_server() as transport:
            client = GatewayClient(
                URL, SigV4Auth(lambda: CREDENTIALS, "us-east-1"), transport=transport
            )
            tools = await client.list_tools()
            reply = await client.call_tool(
                GATEWAY_TOOL,
                {"cluster": "c-lab01", "namespace": "otel-demo", "kind": "Pod", "limit": 100},
            )
            return tools, reply, transport.headers

    tools, reply, headers = asyncio.run(scenario())

    assert tools == (GATEWAY_TOOL,)
    assert reply == ToolReply(is_error=False, text=listing())
    assert headers
    for sent in headers:
        authorization = sent["authorization"]
        assert authorization.startswith("AWS4-HMAC-SHA256 Credential=AKIDEXAMPLE/"), authorization
        assert "/us-east-1/bedrock-agentcore/aws4_request" in authorization
        signed = authorization.split("SignedHeaders=", 1)[1].split(",", 1)[0].split(";")
        assert {"host", "x-amz-date", "x-amz-security-token"} <= set(signed)
        assert sent["x-amz-security-token"] == "session-token-example"
        assert sent["x-amz-date"]
        assert "wJalrXUtnFEMIEXAMPLEKEY" not in str(sent)


def failing(status: int | None = None, error: Exception | None = None) -> httpx.MockTransport:
    def answer(request: httpx.Request) -> httpx.Response:
        if error is not None:
            raise error
        return httpx.Response(status or 500, json={"message": "refused by the test"})

    return httpx.MockTransport(answer)


@pytest.mark.parametrize(
    ("transport", "kind", "deny_reason"),
    [
        (failing(403), ReadErrorKind.DENIED, DenyReason.POLICY),
        (failing(401), ReadErrorKind.DENIED, DenyReason.POLICY),
        (failing(503), ReadErrorKind.UNREACHABLE, None),
        (failing(504), ReadErrorKind.TIMEOUT, None),
        (failing(400), ReadErrorKind.INVALID_RESPONSE, None),
        (failing(error=httpx.ConnectError("refused")), ReadErrorKind.UNREACHABLE, None),
    ],
)
def test_req_102_gateway_failures_are_sorted_into_read_error_kinds(
    transport: httpx.AsyncBaseTransport, kind: ReadErrorKind, deny_reason: DenyReason | None
) -> None:
    """REQ-102, BR5.5, BR5.6: what goes wrong on the way is recorded by its kind.

    A refusal of the caller is denied, by policy; a Gateway that cannot be reached
    or answers 5xx is unreachable; a gateway timeout is a timeout.
    """
    client = GatewayClient(URL, SigV4Auth(lambda: CREDENTIALS, "us-east-1"), transport=transport)

    with pytest.raises(GatewayError) as raised:
        asyncio.run(client.call_tool(GATEWAY_TOOL, {}))

    assert (raised.value.kind, raised.value.deny_reason) == (kind, deny_reason)
    assert "refused by the test" not in str(raised.value)


def test_req_120_a_call_that_takes_too_long_is_a_timeout_and_unsigned_calls_are_denied() -> None:
    """REQ-120.4, C9: a call is bounded by its time limit; without credentials, nothing is sent."""

    async def slow_call() -> GatewayError | None:
        async with gateway_like_server(slow=True) as transport:
            client = GatewayClient(
                URL,
                SigV4Auth(lambda: CREDENTIALS, "us-east-1"),
                timeout_seconds=0.5,
                transport=transport,
            )
            try:
                await client.call_tool(
                    GATEWAY_TOOL, {"cluster": "c-lab01", "namespace": "otel-demo", "kind": "Pod"}
                )
            except GatewayError as error:
                return error
            return None

    timed_out = asyncio.run(slow_call())
    assert timed_out is not None
    assert timed_out.kind is ReadErrorKind.TIMEOUT

    sent: list[httpx.Request] = []
    no_credentials = GatewayClient(
        URL,
        SigV4Auth(lambda: None, "us-east-1"),
        transport=httpx.MockTransport(lambda request: sent.append(request) or httpx.Response(200)),
    )
    with pytest.raises(GatewayError) as unsigned:
        asyncio.run(no_credentials.call_tool(GATEWAY_TOOL, {}))
    assert (unsigned.value.kind, unsigned.value.deny_reason) == (
        ReadErrorKind.DENIED,
        DenyReason.POLICY,
    )
    assert sent == []


@pytest.mark.parametrize(
    ("code", "message", "kind", "deny_reason"),
    [
        (METHOD_NOT_FOUND, "Method not found", "denied", "not_in_catalogue"),
        (-32602, "Unknown tool: k8s-read___patchKubernetesResource", "denied", "not_in_catalogue"),
        (INTERNAL_ERROR, "An internal error occurred.", "unreachable", None),
        (408, "Timed out while waiting", "timeout", None),
        (-32001, "Access denied for this tool", "denied", "policy"),
        (-32602, "Invalid arguments", "invalid_response", None),
    ],
)
def test_req_110_json_rpc_errors_are_sorted_and_an_unlisted_tool_is_not_in_catalogue(
    code: int, message: str, kind: str, deny_reason: str | None
) -> None:
    """REQ-110.1, BR7.2: a call to a tool outside the catalogue is refused as not_in_catalogue."""
    error = ErrorData(code=code, message=message)

    sorted_error = classify(ExceptionGroup("task group", [McpError(error)]))

    assert sorted_error is not None
    assert (sorted_error.kind, sorted_error.deny_reason) == (kind, deny_reason)
    assert classify(ValueError("not a Gateway error")) is None


def test_req_050_k8s_read_reads_every_shape_of_the_servers_answer(fake_clock: Any) -> None:
    """REQ-050, BR5.6: names come from the tool's answer, sorted, at most 50 kept.

    rancher-ai-mcp answers a list, "no resources found", or a list with a note.
    Anything else is invalid_response, and an error result is sorted by its words.
    """
    pods = [
        {"kind": "Pod", "metadata": {"name": f"pod-{index:02d}", "namespace": "otel-demo"}}
        for index in range(60, 0, -1)
    ]
    many = json.dumps({"llm": {"resources": pods, "note": "use offset 100 for the next page"}})
    gateway = StubGateway(
        [
            ToolReply(False, many),
            ToolReply(False, json.dumps({"llm": "no resources found"})),
            ToolReply(True, "context deadline exceeded"),
            ToolReply(True, "something else went wrong"),
        ]
    )
    read = K8sRead(gateway, GATEWAY_TOOL, "c-lab01", "otel-demo", clock=fake_clock.now)
    use = {"toolUseId": "t1", "name": "k8s_read", "input": {"namespace": "otel-demo"}}

    results = [asyncio.run(read(use)) for _ in range(4)]

    first, empty, slow, other = read.reads
    assert (first.item_count, len(first.item_names)) == (60, 50)
    assert first.item_names == tuple(f"pod-{index:02d}" for index in range(1, 51))
    assert (empty.succeeded, empty.item_count, empty.item_names) == (True, 0, ())
    assert (slow.error_kind, other.error_kind) == (
        ReadErrorKind.TIMEOUT,
        ReadErrorKind.INVALID_RESPONSE,
    )
    assert [result["status"] for result in results] == ["success", "success", "error", "error"]
    assert all("pod-" not in result["content"][0]["text"] for result in results)

    for unreadable in (
        "not json",
        json.dumps({"uiContext": []}),
        json.dumps({"llm": [{"kind": "Pod", "metadata": {}}]}),
        json.dumps({"llm": [{"kind": "Secret", "metadata": {"name": "token"}}]}),
    ):
        with pytest.raises(UnreadableListingError):
            pod_names(unreadable)
    assert pod_names(listing()) == [
        "checkout-6c86c56bd4-z2bvb",
        "flagd-6c9f848b4f-dh7vc",
        "payment-58dfcfcd67-gd9cq",
    ]
    words: Callable[[str], ReadErrorKind] = error_kind_of
    assert words('pods is forbidden: User "u-1" cannot list resource') is ReadErrorKind.DENIED
    assert words("dial tcp: connection refused") is ReadErrorKind.UNREACHABLE
