"""The hosted agent's entry point (LC6): the Responses protocol, in background mode (PD-2).

The session starter calls the hosted agent's Responses endpoint with the
SessionStartRequest as the input text, the incident's own session as
``agent_session_id``, and ``background: true`` (:mod:`agents.starter.hosted_agent`).
The host (``azure-ai-agentserver-responses``) answers such a call as soon as
the handler has emitted ``response.created``, and keeps running the handler
after that, keeping the session's compute alive while it runs.

The handler uses that to do PD-2's split in one request:

1. before ``response.created`` it calls :meth:`SkeletonSession.accept`: the
   incident check and the ``session_started`` write (W3 steps 1 and 2). Its
   answer, ``accepted`` or ``ignored`` with a reason, goes into the response's
   ``metadata`` (:class:`agents.contracts.session.SessionStartAnswer`), which the
   starter reads from the answer to its call. When the incident store cannot be
   reached, the handler fails before ``response.created``; the starter gets a
   ``failed`` response and its queue retries (BR4.5);
2. after it, the read and the end write run (:meth:`SkeletonSession.run`), and
   the response completes with one line naming the ending. The line carries no
   pod name and no text from the cluster.

The model client is ``AnthropicFoundry`` with the agent identity's Entra token
(BR10.1): 20 seconds a call and at most 2 retries with the SDK's capped backoff
(PD-5). Agent Framework's tool loop is limited to the step cap.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator, Mapping
from typing import TYPE_CHECKING, Any, Final

import httpx
import httpx2
from agent_framework.anthropic import AnthropicFoundryClient
from anthropic import AsyncAnthropicFoundry
from azure.ai.agentserver.core import configure_observability
from azure.ai.agentserver.responses import ResponseEventStream, ResponsesAgentServerHost
from azure.identity import ManagedIdentityCredential, get_bearer_token_provider

from agents import azure
from agents.investigator.k8s_read import K8sRead
from agents.investigator.skeleton import SkeletonInvestigator
from agents.investigator.tool_gateway import GatewayClient, gateway_token
from agents.ledger.errors import StoreUnavailable
from agents.ledger.ledger import IncidentLedger
from agents.session.session import AcceptedStart, SkeletonSession
from agents.session.settings import MODEL_SCOPE, TELEMETRY_SETTING, SessionSettings
from agents.telemetry import Telemetry, export_through_host, flush

if TYPE_CHECKING:
    from azure.ai.agentserver.responses import ResponseProviderProtocol
    from azure.core.credentials import TokenCredential

    from agents.ledger.store import LedgerStore

MODEL_CALL_TIMEOUT_SECONDS: Final = 20.0
"""PD-5: a model call takes 20 seconds at most."""

MODEL_RETRIES: Final = 2
"""BR10.1, PD-5: a refused, throttled or unreachable model call is retried at most twice."""


def agent_identity(environ: Mapping[str, str]) -> TokenCredential:
    """Foundry's agent identity, or the identity that ``AZURE_CLIENT_ID`` names."""
    client_id = environ.get("AZURE_CLIENT_ID", "").strip()
    return (
        ManagedIdentityCredential(client_id=client_id) if client_id else ManagedIdentityCredential()
    )


def foundry_client(
    settings: SessionSettings,
    credential: TokenCredential,
    *,
    http_client: httpx2.AsyncClient | None = None,
) -> AnthropicFoundryClient:
    """Claude on Foundry, called with the identity's Entra token and never a key (BR10.1)."""
    token = get_bearer_token_provider(credential, MODEL_SCOPE)

    async def entra_token() -> str:
        return await asyncio.to_thread(token)

    anthropic_client = AsyncAnthropicFoundry(
        base_url=settings.claude_base_url,
        azure_ad_token_provider=entra_token,
        timeout=MODEL_CALL_TIMEOUT_SECONDS,
        max_retries=MODEL_RETRIES,
        http_client=http_client,
    )
    return AnthropicFoundryClient(
        model=settings.model_id,
        anthropic_client=anthropic_client,
        function_invocation_configuration={"max_iterations": settings.skeleton.skeleton_step_cap},
    )


def build_session(
    environ: Mapping[str, str],
    *,
    credential: TokenCredential | None = None,
    store: LedgerStore | None = None,
    foundry_http: httpx2.AsyncClient | None = None,
    gateway_transport: httpx.AsyncBaseTransport | None = None,
    telemetry: Telemetry | None = None,
) -> SkeletonSession:
    """Wire the session from the environment; the keyword arguments replace clients in tests."""
    settings = SessionSettings.from_environ(environ)
    credential = credential or agent_identity(environ)
    telemetry = telemetry or Telemetry("session")
    ledger = IncidentLedger(
        store or azure.ledger_store(environ, credential), settings.skeleton, metrics=telemetry
    )
    gateway = GatewayClient(
        settings.gateway_url,
        gateway_token(credential, settings.gateway_audience),
        transport=gateway_transport,
    )
    client = foundry_client(settings, credential, http_client=foundry_http)

    def read(incident_id: str, session_id: str) -> K8sRead:
        return K8sRead(
            caller=gateway,
            namespace=settings.skeleton.demo_namespace,
            incident_id=incident_id,
            session_id=session_id,
        )

    investigator = SkeletonInvestigator(
        client=lambda: client,
        model=settings.model_id,
        read=read,
        step_cap=settings.skeleton.skeleton_step_cap,
    )
    return SkeletonSession(ledger, investigator, metrics=telemetry, telemetry=telemetry)


def _session_id(request: Any) -> str | None:
    """The ``agent_session_id`` the starter sent: the incident's own session."""
    value = request.get("agent_session_id") if hasattr(request, "get") else None
    return value.strip() if isinstance(value, str) and value.strip() else None


def _summary(start: AcceptedStart, ending: object) -> str:
    """The response's one line: the ending, or why the start was ignored. No cluster text."""
    if start.accepted:
        return f"session ended: {getattr(ending, 'value', 'unknown')}"
    return f"start ignored: {start.answer.reason}"


async def session_events(
    session: SkeletonSession, request: Any, context: Any, telemetry: Telemetry
) -> AsyncIterator[Any]:
    """The Responses events of one session start: accept, answer, read, complete."""
    text = await context.get_input_text()
    session_id = _session_id(request)
    try:
        start = await asyncio.to_thread(session.accept, text, session_id)
    except StoreUnavailable as error:
        telemetry.log(
            "session start not recorded; the starter's queue retries it",
            level="ERROR",
            outcome="not_recorded",
            session_id=session_id,
            error_class=error.last_error,
        )
        raise
    stream = ResponseEventStream(response_id=context.response_id, request=request)
    stream.response["metadata"] = start.answer.metadata()
    yield stream.emit_created()
    yield stream.emit_in_progress()
    ending = await session.run(start)
    # The session's counts are held in memory until the next export; send them
    # now, before the idle session can be stopped (ADR-0024).
    await asyncio.to_thread(flush)
    message = stream.add_output_item_message()
    yield message.emit_added()
    content = message.add_text_content()
    yield content.emit_added()
    line = _summary(start, ending)
    yield content.emit_delta(line)
    yield content.emit_text_done(line)
    yield content.emit_done()
    yield message.emit_done()
    yield stream.emit_completed()


AUTH_MODE_VARIABLE: Final = "APPLICATIONINSIGHTS_AUTH_MODE"
"""Where the host reads how to sign in to Application Insights; ``Entra`` makes it
export with the managed identity instead of the connection string's key."""


def observability_without_content(
    *, connection_string: str | None = None, log_level: str | None = None, **_: Any
) -> None:
    """The host's own telemetry setup, with message content kept out of the traces.

    The host's default turns Agent Framework's recording of prompts, tool
    arguments and tool results on unless the environment says otherwise. The
    session never asks for it (BR5.6, REQ-054.1): the spans carry the incident
    and session IDs, the model and the token count, and no content.

    With a connection string, the export signs in with the agent's Entra
    identity: the lab's Application Insights refuses its key. Foundry keeps
    ``APPLICATIONINSIGHTS_AUTH_MODE`` out of a version's settings, so the
    session sets it in its own process, before the host reads it.

    Then the session's own ``sre`` logs go through the logger provider the
    host has just installed, and its metrics through a provider of its own that
    keeps their names (ADR-0024).
    """
    if connection_string:
        os.environ[AUTH_MODE_VARIABLE] = "Entra"
    configure_observability(
        connection_string=connection_string, log_level=log_level, enable_sensitive_data=False
    )
    export_through_host(connection_string)


def create_app(
    session: SkeletonSession,
    *,
    store: ResponseProviderProtocol | None = None,
    telemetry: Telemetry | None = None,
    observability: bool = True,
    telemetry_connection_string: str | None = None,
) -> ResponsesAgentServerHost:
    """The hosted agent's Responses host, with the session as its one handler.

    ``telemetry_connection_string`` is where the spans go (REQ-104), read from
    ``SRE_TELEMETRY_CONNECTION_STRING``; given, it wins over any connection
    string Foundry's project monitoring would inject. ``observability=False``
    leaves OpenTelemetry's exporters alone, for tests.
    """
    app = ResponsesAgentServerHost(
        store=store,
        configure_observability=observability_without_content if observability else None,
        applicationinsights_connection_string=telemetry_connection_string,
    )
    log = telemetry or Telemetry("session")

    @app.response_handler
    async def handle(request: Any, context: Any, cancellation_signal: Any) -> AsyncIterator[Any]:
        async for event in session_events(session, request, context, log):
            yield event

    return app


def serve() -> None:
    """Start the hosted agent: read the settings, wire the session, and serve on port 8088."""
    telemetry = Telemetry("session")
    create_app(
        build_session(os.environ, telemetry=telemetry),
        telemetry=telemetry,
        telemetry_connection_string=os.environ.get(TELEMETRY_SETTING, "").strip() or None,
    ).run()


__all__ = [
    "MODEL_CALL_TIMEOUT_SECONDS",
    "MODEL_RETRIES",
    "agent_identity",
    "build_session",
    "create_app",
    "foundry_client",
    "observability_without_content",
    "serve",
    "session_events",
]
