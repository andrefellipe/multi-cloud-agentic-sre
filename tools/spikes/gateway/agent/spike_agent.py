"""Gateway spike: the Foundry hosted agent that calls the stub tool through the gateway.

It runs in a Foundry hosted-agent sandbox under the agent's own Entra identity (REQ-107,
REQ-109) and serves the Responses protocol through `azure-ai-agentserver-responses`.

Two kinds of request reach it:

- `SPIKE-CHECK all` or `SPIKE-CHECK read`: no model call. The handler makes the gateway and
  direct calls itself, with tokens from the agent identity, and answers with a JSON report of
  the raw HTTP statuses and bodies (bodies cut to 4,000 characters; tokens are never in it).
  probe.py reads the report and decides pass or fail. `read` makes only the allowed read, for
  the kill-switch timing loop; `all` makes every call below.
- Anything else: Claude Haiku 5.5 on Foundry, called keylessly with the agent identity's token
  (scope https://ai.azure.com/.default, BR10.1), through Microsoft Agent Framework, with the
  gateway's MCP endpoint as its only tool source. This is the "allowed read works for a real
  agent" half of C9's fourth criterion.

Settings, all set on the agent version by deploy_agent.py: GATEWAY_MCP_URL, STUB_MCP_URL,
TOOL_AUDIENCE (the spike app registration's application ID URI), SPIKE_FOUNDRY_RESOURCE and
MODEL_DEPLOYMENT.
"""

from __future__ import annotations

import json
import os
import time
from typing import Any

import httpx
from agent_framework import Agent, MCPStreamableHTTPTool  # type: ignore[import-not-found]
from agent_framework.anthropic import AnthropicFoundryClient  # type: ignore[import-not-found]
from azure.ai.agentserver.responses import (  # type: ignore[import-not-found]
    ResponsesAgentServerHost,
    TextResponse,
)
from azure.core.exceptions import ClientAuthenticationError  # type: ignore[import-not-found]
from azure.identity import (  # type: ignore[import-not-found]
    ManagedIdentityCredential,
    get_bearer_token_provider,
)

CHECK_PREFIX = "SPIKE-CHECK"
MODEL_ERROR = "MODEL-ERROR"
MODEL_SCOPE = "https://ai.azure.com/.default"
MCP_PROTOCOL = "2025-06-18"
BODY_LIMIT = 4000
TIMEOUT_S = 30.0
INSTRUCTIONS = (
    "You are an SRE assistant in a test. Use the k8s_read tool to answer questions about "
    "Kubernetes pods. Never guess: if the tool fails, say so and quote its error. List each pod "
    "name exactly as the tool returned it."
)

credential = ManagedIdentityCredential()


def setting(name: str) -> str:
    value = os.environ.get(name, "")
    if not value:
        raise RuntimeError(f"setting {name} is missing on the agent version")
    return value


def tool_token() -> str:
    """An access token for the spike's tool audience, from the agent identity."""
    token: str = credential.get_token(setting("TOOL_AUDIENCE") + "/.default").token
    return token


def rpc(method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    message: dict[str, Any] = {"jsonrpc": "2.0", "id": 1, "method": method}
    if params is not None:
        message["params"] = params
    return message


async def post_rpc(url: str, message: dict[str, Any], token: str | None) -> dict[str, Any]:
    """POST one JSON-RPC message; return the status, the body (cut short) and the time taken."""
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
        "MCP-Protocol-Version": MCP_PROTOCOL,
    }
    if token is not None:
        headers["Authorization"] = "Bearer " + token
    started = time.monotonic()
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT_S) as client:
            response = await client.post(url, json=message, headers=headers)
    except httpx.HTTPError as error:
        return {"status": 0, "error": type(error).__name__, "elapsed_ms": _ms(started)}
    return {
        "status": response.status_code,
        "body": response.text[:BODY_LIMIT],
        "elapsed_ms": _ms(started),
    }


def _ms(started: float) -> int:
    return int((time.monotonic() - started) * 1000)


async def run_checks(scope: str) -> dict[str, Any]:
    """The deterministic calls probe.py needs, as a JSON-ready report."""
    gateway = setting("GATEWAY_MCP_URL")
    report: dict[str, Any] = {"schema": "gateway-spike-report/1", "scope": scope}
    try:
        token: str | None = tool_token()
        report["identity"] = "ok"
    except ClientAuthenticationError as error:
        token = None
        report["identity"] = "error:" + type(error).__name__
    read = rpc("tools/call", {"name": "k8s_read", "arguments": {"namespace": "otel-demo"}})
    report["gateway_allowed_read"] = await post_rpc(gateway, read, token)
    if scope == "read":
        return report
    denied = rpc("tools/call", {"name": "k8s_delete_pod", "arguments": {"namespace": "x"}})
    report["gateway_tools_list"] = await post_rpc(gateway, rpc("tools/list"), token)
    report["gateway_denied_tool"] = await post_rpc(gateway, denied, token)
    stub = setting("STUB_MCP_URL")
    report["direct_with_agent_token"] = await post_rpc(stub, read, token)
    report["direct_without_token"] = await post_rpc(stub, read, None)
    return report


async def run_model(question: str) -> str:
    """Claude through Agent Framework, with the gateway as the only tool source."""
    client = AnthropicFoundryClient(
        model=setting("MODEL_DEPLOYMENT"),
        resource=setting("SPIKE_FOUNDRY_RESOURCE"),
        azure_ad_token_provider=get_bearer_token_provider(credential, MODEL_SCOPE),
    )
    tools = MCPStreamableHTTPTool(
        name="gateway",
        url=setting("GATEWAY_MCP_URL"),
        load_prompts=False,
        allowed_tools=["k8s_read"],
        header_provider=lambda _kwargs: {"Authorization": "Bearer " + tool_token()},
    )
    async with tools:
        agent = Agent(client=client, name="GatewaySpike", instructions=INSTRUCTIONS, tools=tools)
        result = await agent.run(question)
    return str(result.text)


app = ResponsesAgentServerHost()


@app.response_handler  # type: ignore[untyped-decorator]
async def handler(request: Any, context: Any, _cancellation_signal: Any) -> Any:
    text = (await context.get_input_text() or "").strip()
    if text.startswith(CHECK_PREFIX):
        scope = "read" if text.endswith("read") else "all"
        answer = json.dumps(await run_checks(scope))
    else:
        try:
            answer = await run_model(text)
        except Exception as error:
            answer = describe_error(error)
    return TextResponse(context, request, text=answer)


def describe_error(error: BaseException) -> str:
    """`MODEL-ERROR` and the exception chain's types and messages, cut short; no tokens."""
    parts: list[str] = []
    current: BaseException | None = error
    while current is not None and len(parts) < 4:
        parts.append(f"{type(current).__name__}: {str(current)[:300]}")
        current = current.__cause__ or current.__context__
    return MODEL_ERROR + " " + " <- ".join(parts)


if __name__ == "__main__":
    app.run()
