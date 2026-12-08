"""Tests of the skeleton session on Agent Framework (plan Step 31).

They cover agents/session/ and agents/investigator/. The model is Claude on
Foundry, scripted with the synthetic recordings in
``tests/u1/fixtures/azure/foundry/`` under the real ``AsyncAnthropicFoundry``
client and Agent Framework; the gateway is scripted with
``tests/u1/fixtures/azure/gateway/`` under the real gateway client; the incident
store is the in-memory Cosmos DB container, opened through the real consumer
(``tests/u1/session/conftest.py``). Each test names the requirements it verifies.
"""

import asyncio
import json
from collections.abc import Mapping
from typing import Any

import httpx
import pytest
from azure.cosmos.exceptions import CosmosHttpResponseError

from agents.contracts.incident import (
    DenyReason,
    EscalationReason,
    Incident,
    IncidentStatus,
    ReadErrorKind,
    SessionEndReason,
    ToolDecision,
)
from agents.contracts.session import StartStatus, runtime_session_id
from agents.contracts.settings import SettingsError
from agents.investigator.k8s_read import K8sRead
from agents.investigator.skeleton import SYSTEM_PROMPT, instruction
from agents.investigator.tool_gateway import ToolReply
from agents.ledger.errors import StoreUnavailable
from agents.session.session import AcceptedStart
from agents.session.settings import SessionSettings
from tests.u1.session.conftest import (
    ENVIRON,
    GATEWAY_AUDIENCE,
    FakeCredential,
    SessionUnderTest,
    fixture,
)

LISTED = ("checkout-7d9f8b6c5d-x2kqp", "flagd-5b8c7d9e6f-m4ntv", "payment-6f7a8b9c0d-q7rws")
TOOL_USE = (200, "tool-use-k8s-read.json")
NO_CALL = (200, "end-turn-no-call.json")
UNAVAILABLE = CosmosHttpResponseError(status_code=503, message="unavailable")


def start_and_run(
    under: SessionUnderTest, request: dict[str, Any]
) -> tuple[AcceptedStart, SessionEndReason | None]:
    """Hand the incident's SessionStartRequest to the session, as the entry point does."""
    start = under.session.accept(json.dumps(request), runtime_session_id(request["incident_id"]))
    return start, asyncio.run(under.session.run(start))


def incident_of(under: SessionUnderTest, request: dict[str, Any]) -> Incident:
    found = under.pipeline.ledger.get_incident(request["incident_id"], request["service"])
    assert found is not None
    return found


def test_req_034_read_ok_escalates_with_the_pods_the_tool_listed(
    make_session: Any, telemetry: Any
) -> None:
    """REQ-034, REQ-050, REQ-121.1, REQ-132.1, REQ-120.6: one read, then the end write (S1).

    The model calls k8s_read once; the gateway answers three pods. The session
    stops without a second model call, and one write records the ReadCheck from
    the tool's answer, the tokens Foundry reported, one step, and the escalation.
    No pod name is logged.
    """
    under = make_session([TOOL_USE], [(200, "tools-call-listed.json")])
    request = under.open_incident()

    start, ending = start_and_run(under, request)

    assert start.answer.status is StartStatus.ACCEPTED
    assert ending is SessionEndReason.READ_OK
    incident = incident_of(under, request)
    assert incident.status is IncidentStatus.ESCALATED
    assert incident.escalation_reason is EscalationReason.SKELETON_READ_DONE
    check = incident.read_check
    assert check is not None
    assert (check.succeeded, check.item_count, check.item_names) == (True, 3, LISTED)
    assert (incident.tokens_used, incident.steps_used) == (412 + 38, 1)
    assert incident.timestamps.session_started is not None
    assert incident.timestamps.escalated is not None
    assert len(under.foundry.requests) == 1
    session = incident.last_session
    assert session is not None
    assert session.session_id == runtime_session_id(request["incident_id"])
    assert [call.decision for call in session.tool_calls] == [ToolDecision.ALLOWED]
    assert under.metrics.counts == {
        ("SessionsStarted", None): 1,
        ("SessionsEnded", "read_ok"): 1,
    }
    assert under.metrics.durations["AlertToSessionSeconds"] == [25.0]
    logged = json.dumps(telemetry.logs()) + telemetry.raw
    assert "session ended; the incident is escalated" in logged
    assert not [name for name in LISTED if name in logged]


def test_req_107_claude_is_called_with_the_agent_identitys_token_and_never_a_key(
    make_session: Any,
) -> None:
    """REQ-107, REQ-108, REQ-106, REQ-102: keyless calls to Claude and to the gateway.

    BR10.1: the model call carries a bearer token of the agent's identity for
    https://ai.azure.com/.default, at the Foundry resource's Anthropic endpoint,
    and no key header. BR10.2, BR5.9: the deployment is named in configuration
    and must be a declared one; a key in the environment stops start-up. SD-4:
    the gateway call carries the identity's token for the gateway's audience,
    the incident ID for its logs, and no Rancher credential.
    """
    under = make_session([TOOL_USE])
    request = under.open_incident()

    start_and_run(under, request)

    (call,) = under.foundry.requests
    assert str(call.url) == (
        "https://fdy-sre-lab-synthetic.services.ai.azure.com/anthropic/v1/messages"
    )
    assert call.headers["authorization"].startswith("Bearer synthetic-token-")
    assert "x-api-key" not in call.headers
    assert "api-key" not in call.headers
    assert under.foundry.bodies()[0]["model"] == "claude-haiku-5-5"
    assert "https://ai.azure.com/.default" in under.credential.scopes
    assert f"{GATEWAY_AUDIENCE}/.default" in under.credential.scopes
    (sent,) = under.gateway.requests
    assert sent.headers["authorization"].startswith("Bearer synthetic-token-")
    assert sent.headers["x-sre-incident-id"] == request["incident_id"]
    assert sent.headers["mcp-protocol-version"] == "2025-06-18"
    assert "x-rancher-token" not in sent.headers
    (body,) = under.gateway.bodies()
    assert (body["method"], body["params"]) == (
        "tools/call",
        {"name": "k8s_read", "arguments": {"namespace": "otel-demo"}},
    )

    with pytest.raises(SettingsError, match="ANTHROPIC_FOUNDRY_API_KEY"):
        SessionSettings.from_environ({**ENVIRON, "ANTHROPIC_FOUNDRY_API_KEY": "placeholder"})
    with pytest.raises(SettingsError, match="SKELETON_MODEL_ID"):
        SessionSettings.from_environ({**ENVIRON, "SKELETON_MODEL_ID": "claude-haiku-4"})
    with pytest.raises(SettingsError, match="SKELETON_MODEL_ID"):
        SessionSettings.from_environ({k: v for k, v in ENVIRON.items() if k != "SKELETON_MODEL_ID"})
    switched = SessionSettings.from_environ({**ENVIRON, "SKELETON_MODEL_ID": "claude-sonnet-5-5"})
    assert switched.model_id == "claude-sonnet-5-5"


def test_req_054_instruction_holds_no_incident_text_and_one_read_only_tool(
    make_session: Any,
) -> None:
    """REQ-054.1, REQ-111.1, BR5.1, BR5.2, BR5.6: what the model is given, and given back.

    The model gets the fixed system prompt, one instruction naming the demo
    namespace, and exactly one tool, whose only argument can only be that
    namespace. No incident ID, service or alert name reaches it, and after a
    read it gets back only how the read went, never text from the cluster.
    """
    under = make_session([TOOL_USE, NO_CALL], [(403, "denied-kill-switch.json")])
    request = under.open_incident()

    start_and_run(under, request)

    first, second = under.foundry.bodies()
    assert SYSTEM_PROMPT in json.dumps(first["system"])
    (message,) = first["messages"]
    assert json.dumps(message["content"]).count(instruction("otel-demo")) == 1
    (tool,) = first["tools"]
    assert tool["name"] == "k8s_read"
    assert tool["input_schema"]["properties"] == {
        "namespace": {
            "type": "string",
            "enum": ["otel-demo"],
            "description": "The namespace whose pods to list.",
        }
    }
    sent = json.dumps(under.foundry.bodies())
    for incident_text in (request["incident_id"], "payment", "PaymentErrorRatioHigh"):
        assert incident_text not in sent
    results = [
        block
        for block in second["messages"][-1]["content"]
        if isinstance(block, dict) and block.get("type") == "tool_result"
    ]
    assert json.dumps(results).count("k8s_read failed: denied.") == 1


def test_req_050_failed_read_is_retried_twice_then_escalated_read_failed(
    make_session: Any,
) -> None:
    """REQ-050, REQ-120.4, BR5.5, C9, S10: a read that cannot reach its target is tried 3 times.

    The gateway answers 503, then times out, then 504: each is retried, with
    pauses of 1 and 2 seconds, and the third failure is kept as the evidence.
    The model then ends without another call, and the incident is escalated
    ``read_failed`` with the error kind and one tool call on its record.
    """
    under = make_session(
        [TOOL_USE, NO_CALL],
        [(503, "unauthorized.json"), httpx.ConnectTimeout("slow"), (504, "unauthorized.json")],
    )
    request = under.open_incident()

    _, ending = start_and_run(under, request)

    assert ending is SessionEndReason.READ_FAILED
    assert len(under.gateway.requests) == 3
    assert under.pauses == [1.0, 2.0]
    incident = incident_of(under, request)
    assert incident.escalation_reason is EscalationReason.READ_FAILED
    check = incident.read_check
    assert check is not None
    assert (check.succeeded, check.error_kind, check.item_count) == (
        False,
        ReadErrorKind.TIMEOUT,
        None,
    )
    assert incident.last_session is not None
    assert len(incident.last_session.tool_calls) == 1
    assert incident.steps_used == 2


@pytest.mark.parametrize(
    ("answer", "kind", "decision", "deny_reason"),
    [
        ((401, "unauthorized.json"), ReadErrorKind.DENIED, ToolDecision.DENIED, DenyReason.POLICY),
        (
            (403, "denied-kill-switch.json"),
            ReadErrorKind.DENIED,
            ToolDecision.DENIED,
            DenyReason.KILL_SWITCH,
        ),
        (
            (403, "denied-not-in-catalogue.json"),
            ReadErrorKind.DENIED,
            ToolDecision.DENIED,
            DenyReason.NOT_IN_CATALOGUE,
        ),
        ((200, "tools-call-rancher-denied.json"), ReadErrorKind.DENIED, ToolDecision.ALLOWED, None),
        ((400, "unauthorized.json"), ReadErrorKind.INVALID_RESPONSE, ToolDecision.ALLOWED, None),
        (
            (200, "denied-kill-switch.json"),
            ReadErrorKind.INVALID_RESPONSE,
            ToolDecision.ALLOWED,
            None,
        ),
    ],
)
def test_req_102_refusals_are_recorded_with_their_reason_and_not_retried(
    make_session: Any,
    answer: tuple[int, str],
    kind: ReadErrorKind,
    decision: ToolDecision,
    deny_reason: DenyReason | None,
) -> None:
    """REQ-102, REQ-110.1, C9, BR9.3: the gateway's refusals, kept as C9 states them.

    A refused token (401) is a policy denial; a 403 carries C9's reason
    (``kill_switch``, ``not_in_catalogue``). Rancher refusing the token reaches
    the session as the read server's listing, ``denied``, allowed by the gateway.
    An answer that is not a tool result is ``invalid_response``. None is retried.
    """
    under = make_session([TOOL_USE, NO_CALL], [answer])
    request = under.open_incident()

    _, ending = start_and_run(under, request)

    assert ending is SessionEndReason.READ_FAILED
    assert len(under.gateway.requests) == 1
    assert under.pauses == []
    incident = incident_of(under, request)
    assert incident.read_check is not None
    assert incident.read_check.error_kind is kind
    assert incident.last_session is not None
    (call,) = incident.last_session.tool_calls
    assert (call.decision, call.deny_reason) == (decision, deny_reason)


def test_req_034_model_that_makes_no_call_is_escalated_model_made_no_call(
    make_session: Any,
) -> None:
    """REQ-034, REQ-132.1, BR5.4, S11: a model that answers without calling k8s_read.

    Nothing reaches the gateway, and the incident is escalated with no ReadCheck.
    """
    under = make_session([NO_CALL])
    request = under.open_incident()

    _, ending = start_and_run(under, request)

    assert ending is SessionEndReason.MODEL_MADE_NO_CALL
    assert under.gateway.requests == []
    incident = incident_of(under, request)
    assert incident.escalation_reason is EscalationReason.MODEL_MADE_NO_CALL
    assert incident.read_check is None
    assert (incident.steps_used, incident.tokens_used) == (1, 405 + 12)


def test_req_120_step_cap_stops_the_session_after_three_model_calls(make_session: Any) -> None:
    """REQ-120.4, REQ-110.1, BR5.3: at most 3 model steps; the fourth call is never made.

    The model asks three times for a namespace it may not read. Each call is
    refused without reaching the gateway and recorded as a policy denial; the
    fourth model call is refused before it is sent.
    """
    other = (200, "tool-use-other-namespace.json")
    under = make_session([other, other, other, other])
    request = under.open_incident()

    _, ending = start_and_run(under, request)

    assert ending is SessionEndReason.STEP_CAP_REACHED
    assert len(under.foundry.requests) == 3
    assert under.foundry.answers == [other]
    assert under.gateway.requests == []
    incident = incident_of(under, request)
    assert incident.escalation_reason is EscalationReason.STEP_CAP_REACHED
    assert incident.steps_used == 3
    assert incident.last_session is not None
    assert [(c.decision, c.deny_reason) for c in incident.last_session.tool_calls] == [
        (ToolDecision.DENIED, DenyReason.POLICY)
    ] * 3


@pytest.mark.parametrize(
    ("answers", "requests", "error_class"),
    [
        ([(429, "rate-limited.json")] * 3, 3, "RateLimitError"),
        ([(503, "rate-limited.json")] * 3, 3, "ServiceUnavailableError"),
        ([(401, "unauthorized.json")], 1, "AuthenticationError"),
    ],
)
def test_req_107_model_that_cannot_be_called_ends_model_unavailable(
    make_session: Any, telemetry: Any, answers: list[Any], requests: int, error_class: str
) -> None:
    """REQ-107, BR10.1, S17: a throttled, unavailable or refused model call ends the session.

    A throttled (429) or unavailable (503) call is retried at most twice, by the
    Foundry client, inside one step; a refused one (401) is not retried. Then the
    session ends ``model_unavailable``, logged with the error's class, and the
    incident is escalated with that reason. No key is ever tried.
    """
    under = make_session(list(answers))
    request = under.open_incident()

    _, ending = start_and_run(under, request)

    assert ending is SessionEndReason.MODEL_UNAVAILABLE
    assert len(under.foundry.requests) == requests
    assert all("x-api-key" not in call.headers for call in under.foundry.requests)
    assert under.gateway.requests == []
    incident = incident_of(under, request)
    assert incident.escalation_reason is EscalationReason.MODEL_UNAVAILABLE
    assert incident.steps_used == 1
    (line,) = [entry for entry in telemetry.logs() if entry.get("outcome") == "model_unavailable"]
    assert line["error_class"] == error_class


def test_req_107_missing_token_ends_model_unavailable_without_a_call(
    make_session: Any, telemetry: Any
) -> None:
    """REQ-107, BR10.1: when the identity gives no token, no model call is sent at all.

    The session ends ``model_unavailable``, logged with the error's class.
    """
    under = make_session([TOOL_USE], credential=FakeCredential(fail=True))
    request = under.open_incident()

    _, ending = start_and_run(under, request)

    assert ending is SessionEndReason.MODEL_UNAVAILABLE
    assert under.foundry.requests == []
    assert incident_of(under, request).escalation_reason is EscalationReason.MODEL_UNAVAILABLE
    (line,) = [entry for entry in telemetry.logs() if entry.get("outcome") == "model_unavailable"]
    assert line["error_class"] == "ClientAuthenticationError"


class _Listed:
    """A gateway that answers every call with the recorded listing of three pods."""

    async def call_tool(
        self, name: str, arguments: Mapping[str, object], *, incident_id: str | None = None
    ) -> ToolReply:
        document = json.loads(fixture("gateway", "tools-call-listed.json"))
        return ToolReply(False, document["result"]["content"][0]["text"])


def test_req_050_evidence_comes_from_the_tool_not_from_the_model(
    make_session: Any, fake_clock: Any
) -> None:
    """REQ-050, REQ-054.1, BR5.6: the ReadCheck is the tool's answer, whatever the model says.

    The gateway answers a listing of another namespace, which the session does
    not take as evidence (``invalid_response``); the model then claims 99 pods,
    and nothing of that reaches the incident. A good listing gives the model
    only the count, never the names.
    """
    under = make_session(
        [TOOL_USE, (200, "end-turn-claims-pods.json")],
        [(200, "tools-call-other-namespace.json")],
    )
    request = under.open_incident()

    _, ending = start_and_run(under, request)

    assert ending is SessionEndReason.READ_FAILED
    check = incident_of(under, request).read_check
    assert check is not None
    assert (check.succeeded, check.error_kind) == (False, ReadErrorKind.INVALID_RESPONSE)
    assert (check.item_count, check.item_names) == (None, ())
    assert "injected-pod-0" not in incident_of(under, request).model_dump_json()

    read = K8sRead(_Listed(), "otel-demo", request["incident_id"], "s-1", clock=fake_clock.now)
    told = asyncio.run(read.read("otel-demo"))
    assert told == "k8s_read listed 3 pods in namespace otel-demo."
    assert read.evidence is not None
    assert read.evidence.item_names == LISTED
    assert asyncio.run(read.read("kube-system")) == "k8s_read lists the pods of one namespace only."
    assert [(c.decision, c.deny_reason) for c in read.calls] == [
        (ToolDecision.ALLOWED, None),
        (ToolDecision.DENIED, DenyReason.POLICY),
    ]


def test_req_104_model_and_tool_calls_are_traced_with_the_incident_id(
    make_session: Any, spans: Any
) -> None:
    """REQ-104, REQ-104.1, BR5.10, OD-1: the session, each model call and each tool call."""
    under = make_session([TOOL_USE])
    request = under.open_incident()

    start_and_run(under, request)

    finished = {span.name: span for span in spans.get_finished_spans()}
    session_id = runtime_session_id(request["incident_id"])
    for name in ("skeleton_session", "chat claude-haiku-5-5", "tool_call k8s_read"):
        attributes = finished[name].attributes
        assert attributes is not None
        assert attributes["incident_id"] == request["incident_id"]
        assert attributes["session.id"] == session_id
    session_span = finished["skeleton_session"].attributes
    model_span = finished["chat claude-haiku-5-5"].attributes
    assert session_span is not None
    assert model_span is not None
    assert session_span["session.ended_reason"] == "read_ok"
    assert model_span["gen_ai.usage.total_tokens"] == 450


def test_req_034_duplicate_start_is_ignored_while_the_first_session_runs(
    make_session: Any,
) -> None:
    """REQ-034, BR4.4, RD-2: one session per incident, however many starts arrive.

    The second start finds the incident investigating and is answered ignored,
    with its reason, before any model call.
    """
    under = make_session([TOOL_USE])
    request = under.open_incident()
    text = json.dumps(request)

    first = under.session.accept(text, None)
    second = under.session.accept(text, None)

    assert first.answer.status is StartStatus.ACCEPTED
    assert (second.answer.status, second.answer.reason) == (
        StartStatus.IGNORED,
        "session_already_started",
    )
    assert asyncio.run(under.session.run(second)) is None
    assert under.foundry.requests == []
    assert asyncio.run(under.session.run(first)) is SessionEndReason.READ_OK
    assert under.metrics.counts[("SessionsStarted", None)] == 1


def test_req_034_a_request_that_is_not_a_start_is_ignored_and_a_store_outage_raises(
    make_session: Any,
) -> None:
    """REQ-034, REQ-140, BR4.5: what the hosted agent does with a start it cannot take.

    Anything that is not a session start (C4), or a verifier start, which u1
    does not run, is answered ignored. When the incident store cannot be read,
    accept raises, so the starter's queue retries the start.
    """
    under = make_session()
    request = under.open_incident()

    not_a_start = under.session.accept('{"hello": "world"}', None)
    verifier = under.session.accept(
        json.dumps({**request, "kind": "verifier", "merge_commit_sha": "0" * 40}), None
    )
    under.pipeline.container.failures.append(UNAVAILABLE)
    with pytest.raises(StoreUnavailable):
        under.session.accept(json.dumps(request), None)

    assert (not_a_start.answer.status, not_a_start.answer.reason) == (
        StartStatus.IGNORED,
        "invalid_request",
    )
    assert verifier.answer.reason == "kind_not_in_u1"
    assert incident_of(under, request).status is IncidentStatus.OPEN


def test_req_120_session_that_runs_out_of_time_still_escalates(
    make_session: Any, telemetry: Any
) -> None:
    """REQ-120.4, REQ-034, W3 steps 7 and 10: the clock ends a session; the end write still runs.

    A gateway that stalls past the session's time limit ends the session
    ``session_error``, and the incident is escalated. When the end write itself
    fails after the ledger's attempts, the incident stays investigating and the
    failure is logged.
    """
    under = make_session([TOOL_USE], [5.0], time_limit_seconds=0.2)
    request = under.open_incident()

    _, ending = start_and_run(under, request)

    assert ending is SessionEndReason.SESSION_ERROR
    assert incident_of(under, request).escalation_reason is EscalationReason.SESSION_ERROR

    stuck = make_session([NO_CALL])
    other = stuck.open_incident(service="checkout")
    start = stuck.session.accept(json.dumps(other), None)
    stuck.pipeline.container.failures.extend([UNAVAILABLE] * 3)
    assert asyncio.run(stuck.session.run(start)) is SessionEndReason.MODEL_MADE_NO_CALL
    assert incident_of(stuck, other).status is IncidentStatus.INVESTIGATING
    assert [line for line in telemetry.logs() if line.get("outcome") == "not_recorded"]
