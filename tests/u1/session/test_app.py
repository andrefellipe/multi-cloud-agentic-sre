"""Tests of the hosted agent's entry point and the starter's adapter (plan Step 32).

The hosted agent is the real Responses host (``azure-ai-agentserver-responses``)
with the session wired by :func:`agents.session.app.build_session`, served
in-process behind httpx's ASGI transport with the host's in-memory response
store. Foundry and the gateway are scripted as in ``test_session.py``, and the
incident store is the in-memory Cosmos DB container. The starter's adapter,
:class:`agents.starter.hosted_agent.HostedAgentRuntime`, reads the host's own
answers. Nothing reaches a network or an account.
"""

import asyncio
import json
import os
from typing import Any

import httpx
import httpx2
import pytest
from azure.ai.agentserver.responses import InMemoryResponseProvider, ResponsesAgentServerHost
from azure.cosmos.exceptions import CosmosHttpResponseError

from agents.contracts.incident import EscalationReason, IncidentStatus
from agents.contracts.session import SessionStartRequest, runtime_session_id
from agents.contracts.settings import SettingsError
from agents.ledger.cosmos import CosmosLedgerStore
from agents.session.app import AUTH_MODE_VARIABLE, build_session, create_app
from agents.starter.hosted_agent import AGENT_SCOPE, NOT_CONNECTED, HostedAgentRuntime
from agents.starter.starter import SessionRuntimeError, StartAnswer
from agents.telemetry import Telemetry
from tests.u1.fakes.pipeline import AzurePipeline
from tests.u1.session.conftest import ENVIRON, FakeCredential, Foundry, Gateway, open_incident

TOOL_USE = (200, "tool-use-k8s-read.json")
ENDED = frozenset({"completed", "failed", "cancelled", "incomplete"})
PROJECT = "https://fdy-sre-lab-synthetic.services.ai.azure.com/api/projects/sre-lab"
RESPONSES_URL = f"{PROJECT}/agents/sre-skeleton/endpoint/protocols/openai/responses"


def hosted_agent(
    pipeline: AzurePipeline,
    foundry: Foundry,
    gateway: Gateway,
    *,
    observability: bool = False,
    telemetry_connection_string: str | None = None,
) -> Any:
    """The hosted agent as Foundry runs it, on the in-memory store and scripted clients.

    The host's OpenTelemetry exporters stay off: they would write to the console
    from their own threads after pytest has closed it.
    """
    telemetry = Telemetry("session")
    session = build_session(
        ENVIRON,
        credential=FakeCredential(),
        store=CosmosLedgerStore(pipeline.container),
        foundry_http=httpx2.AsyncClient(transport=httpx2.MockTransport(foundry.handle)),
        gateway_transport=httpx.MockTransport(gateway.handle),
        telemetry=telemetry,
    )
    return create_app(
        session,
        store=InMemoryResponseProvider(),
        telemetry=telemetry,
        observability=observability,
        telemetry_connection_string=telemetry_connection_string,
    )


def start_body(request: dict[str, Any]) -> dict[str, Any]:
    """What the starter sends: the request as input, the incident's session, background."""
    return {
        "input": json.dumps(request),
        "background": True,
        "agent_session_id": runtime_session_id(request["incident_id"]),
    }


async def _post(
    app: ResponsesAgentServerHost, body: dict[str, Any], pipeline: AzurePipeline
) -> tuple[int, dict[str, Any], dict[str, Any], list[Any]]:
    """POST a start, note the incident as the answer arrives, then wait for the end."""
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://agent") as client:
        answer = await client.post("/responses", json=body)
        document = answer.json()
        at_answer = [incident.timestamps.session_started for incident in pipeline.incidents()]
        final = document
        for _ in range(250):
            if final.get("status") in ENDED:
                break
            await asyncio.sleep(0.02)
            final = (await client.get(f"/responses/{document['id']}")).json()
        return answer.status_code, document, final, at_answer


def post(
    app: ResponsesAgentServerHost, body: dict[str, Any], pipeline: AzurePipeline
) -> tuple[int, dict[str, Any], dict[str, Any], list[Any]]:
    return asyncio.run(_post(app, body, pipeline))


def output_text(document: dict[str, Any]) -> str:
    return "".join(
        part.get("text", "")
        for item in document.get("output") or []
        for part in item.get("content") or []
    )


def answered(document: dict[str, Any], *, status: int = 200) -> HostedAgentRuntime:
    """The starter's adapter, with the hosted agent's answer replayed to it."""
    return HostedAgentRuntime(
        RESPONSES_URL,
        lambda: "synthetic-token",
        transport=httpx.MockTransport(lambda _: httpx.Response(status, json=document)),
    )


def test_req_034_background_start_is_accepted_before_the_read_and_completes_after_it(
    azure_pipeline: AzurePipeline, monkeypatch: pytest.MonkeyPatch
) -> None:
    """REQ-034, REQ-121, REQ-104, PD-2, BR4.6: the start is answered once it is recorded.

    The hosted agent answers the starter's background call with ``accepted`` in
    the response's metadata, and by then ``session_started`` is written. The
    read and the end write run after that answer, and the response completes
    with the ending. The starter's adapter reads the answer as ``accepted``. The
    host's telemetry is set up with message content off (BR5.6), and the
    session's telemetry is flushed once, when it ends (ADR-0024).
    """
    setups: list[dict[str, Any]] = []
    monkeypatch.setattr(
        "agents.session.app.configure_observability", lambda **kwargs: setups.append(kwargs)
    )
    flushes: list[str] = []
    monkeypatch.setattr("agents.session.app.flush", lambda: flushes.append("flushed"))
    foundry, gateway = Foundry([TOOL_USE]), Gateway([(200, "tools-call-listed.json")])
    app = hosted_agent(azure_pipeline, foundry, gateway, observability=True)
    request = open_incident(azure_pipeline)

    status, document, final, at_answer = post(app, start_body(request), azure_pipeline)

    assert status == 200
    assert document["status"] in {"queued", "in_progress"}
    assert document["metadata"] == {"sre_session_start": "accepted"}
    assert at_answer != [None]
    assert final["status"] == "completed"
    assert output_text(final) == "session ended: read_ok"
    (incident,) = azure_pipeline.incidents()
    assert (incident.status, incident.escalation_reason) == (
        IncidentStatus.ESCALATED,
        EscalationReason.SKELETON_READ_DONE,
    )
    assert incident.read_check is not None
    assert incident.read_check.item_count == 3
    assert "checkout-" not in json.dumps(final)
    start = SessionStartRequest.model_validate(request)
    assert answered(document).start_session(
        start, runtime_session_id(request["incident_id"])
    ) == StartAnswer("accepted")
    assert [setup["enable_sensitive_data"] for setup in setups] == [False]
    assert flushes == ["flushed"]


def test_req_104_spans_go_where_the_telemetry_setting_says_signed_in_with_entra(
    azure_pipeline: AzurePipeline, monkeypatch: pytest.MonkeyPatch
) -> None:
    """REQ-104, BR5.6: the session's own setting names where the spans go; Entra signs in.

    Foundry refuses a version that sets ``APPLICATIONINSIGHTS_*``, so the
    connection string comes from ``SRE_TELEMETRY_CONNECTION_STRING``, and the
    session sets the host's sign-in to Entra in its own process, because the
    lab's Application Insights refuses the key. Without a connection string the
    sign-in is left as it was. Message content stays off either way. Then the
    session's own logs and metrics are set up behind the host's, with the same
    connection string (ADR-0024).
    """
    setups: list[dict[str, Any]] = []
    monkeypatch.setattr(
        "agents.session.app.configure_observability", lambda **kwargs: setups.append(kwargs)
    )
    exports: list[tuple[int, str | None]] = []
    monkeypatch.setattr(
        "agents.session.app.export_through_host",
        lambda connection_string: exports.append((len(setups), connection_string or None)),
    )
    monkeypatch.delenv("APPLICATIONINSIGHTS_CONNECTION_STRING", raising=False)
    monkeypatch.setenv(AUTH_MODE_VARIABLE, "key")
    connection = "InstrumentationKey=placeholder;IngestionEndpoint=https://ingest.example.test/"

    hosted_agent(azure_pipeline, Foundry(), Gateway(), observability=True)
    assert os.environ[AUTH_MODE_VARIABLE] == "key"

    hosted_agent(
        azure_pipeline,
        Foundry(),
        Gateway(),
        observability=True,
        telemetry_connection_string=connection,
    )
    assert os.environ[AUTH_MODE_VARIABLE] == "Entra"
    assert [setup["connection_string"] or None for setup in setups] == [None, connection]
    assert [setup["enable_sensitive_data"] for setup in setups] == [False, False]
    assert exports == [(1, None), (2, connection)]


def test_req_034_a_start_for_an_escalated_incident_is_ignored_without_a_model_call(
    azure_pipeline: AzurePipeline,
) -> None:
    """REQ-034, BR4.4, RD-2: a repeated start is answered ``ignored``, with its reason.

    Once the first session has escalated the incident, the same start again is
    ignored before any model call, and the response says why. The starter's
    adapter reads it as ignored, which the starter counts as done.
    """
    foundry, gateway = Foundry([TOOL_USE]), Gateway([(200, "tools-call-listed.json")])
    app = hosted_agent(azure_pipeline, foundry, gateway)
    request = open_incident(azure_pipeline)
    post(app, start_body(request), azure_pipeline)

    status, document, final, _ = post(app, start_body(request), azure_pipeline)

    assert status == 200
    assert document["metadata"] == {
        "sre_session_start": "ignored",
        "sre_session_start_reason": "incident_terminal",
    }
    assert output_text(final) == "start ignored: incident_terminal"
    assert len(foundry.requests) == 1
    start = SessionStartRequest.model_validate(request)
    assert answered(document).start_session(start, "s") == StartAnswer(
        "ignored", "incident_terminal"
    )


def test_req_140_a_start_the_store_cannot_record_fails_and_stays_with_the_queue(
    azure_pipeline: AzurePipeline, telemetry: Any
) -> None:
    """REQ-140, REQ-034, BR4.5: when the incident store is down, the response fails.

    The handler fails before ``response.created``: the host answers ``failed``,
    nothing is read, and the failure is logged with the store's error class.
    The starter's adapter raises ``response_failed``, so the queue keeps the
    start and retries it.
    """
    foundry, gateway = Foundry([TOOL_USE]), Gateway()
    app = hosted_agent(azure_pipeline, foundry, gateway)
    request = open_incident(azure_pipeline)
    azure_pipeline.container.failures.append(
        CosmosHttpResponseError(status_code=503, message="unavailable")
    )

    status, document, _, _ = post(app, start_body(request), azure_pipeline)

    assert (status, document["status"]) == (200, "failed")
    assert foundry.requests == []
    (incident,) = azure_pipeline.incidents()
    assert incident.status is IncidentStatus.OPEN
    (line,) = [entry for entry in telemetry.logs() if entry.get("outcome") == "not_recorded"]
    assert line["error_class"] == "Cosmos503"
    with pytest.raises(SessionRuntimeError, match="response_failed"):
        answered(document).start_session(SessionStartRequest.model_validate(request), "s")


def test_req_034_starter_adapter_calls_the_responses_endpoint_and_sorts_its_refusals(
    azure_pipeline: AzurePipeline,
) -> None:
    """REQ-034, REQ-102.1, RD-3, BR4.5: the starter's one call, and every refusal by its code.

    The call goes to the hosted agent's Responses endpoint, signed with the
    starter identity's token for Foundry, carrying the request, the incident's
    session and background mode. A missing setting, a missing token, an HTTP
    refusal, a slow answer and an answer without a decision are each refused
    with a short code; with neither setting, the starter is not connected.
    """
    request = SessionStartRequest.model_validate(open_incident(azure_pipeline))
    session_id = runtime_session_id(request.incident_id)
    sent: list[httpx.Request] = []

    def accepting(call: httpx.Request) -> httpx.Response:
        sent.append(call)
        return httpx.Response(
            200, json={"status": "in_progress", "metadata": {"sre_session_start": "accepted"}}
        )

    credential = FakeCredential()
    runtime = HostedAgentRuntime.from_environ(
        {"HOSTED_AGENT_PROJECT_ENDPOINT": f"{PROJECT}/", "HOSTED_AGENT_NAME": "sre-skeleton"},
        credential,
        transport=httpx.MockTransport(accepting),
    )

    assert runtime.start_session(request, session_id) == StartAnswer("accepted")
    (call,) = sent
    assert str(call.url) == f"{RESPONSES_URL}?api-version=v1"
    assert call.headers["authorization"] == "Bearer synthetic-token-1"
    assert credential.scopes == [AGENT_SCOPE]
    assert json.loads(call.content) == {
        "input": request.model_dump_json(),
        "background": True,
        "agent_session_id": session_id,
    }

    def refused(runtime: HostedAgentRuntime) -> str:
        with pytest.raises(SessionRuntimeError) as raised:
            runtime.start_session(request, session_id)
        return raised.value.error_class

    def slow(_: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("no answer")

    def failing_token() -> str:
        raise RuntimeError("no identity")

    assert refused(HostedAgentRuntime(None, None)) == NOT_CONNECTED
    assert refused(HostedAgentRuntime(RESPONSES_URL, failing_token)) == "no_token:RuntimeError"
    assert refused(answered({"error": {"code": "not_found"}}, status=404)) == "http_404"
    assert refused(answered({"status": "in_progress", "metadata": {}})) == "invalid_answer"
    assert refused(answered({"status": "cancelled"})) == "response_cancelled"
    assert (
        refused(HostedAgentRuntime(RESPONSES_URL, lambda: "t", transport=httpx.MockTransport(slow)))
        == "timeout"
    )
    with pytest.raises(SettingsError, match="HOSTED_AGENT_NAME"):
        HostedAgentRuntime.from_environ({"HOSTED_AGENT_PROJECT_ENDPOINT": PROJECT}, credential)
    with pytest.raises(SettingsError, match="https"):
        HostedAgentRuntime("http://agent.example.test/responses", lambda: "t")
