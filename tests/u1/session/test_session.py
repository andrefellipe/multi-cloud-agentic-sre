"""Tests of the skeleton session (plan Step 35): agents/session/ and agents/investigator/.

Each test opens an incident as the intake does, hands its SessionStartRequest to
the session, and checks the incident the session leaves behind. The model is the
ScriptedModel and the Gateway the StubGateway (conftest.py): no Bedrock call and
no Gateway call is made.
"""

import json
from collections.abc import Callable
from typing import Any

import pytest

from agents.contracts.incident import (
    DenyReason,
    EscalationReason,
    IncidentStatus,
    ReadErrorKind,
    SessionEndReason,
    ToolDecision,
)
from agents.contracts.session import runtime_session_id
from agents.investigator.gateway import GatewayError, ToolReply
from agents.investigator.skeleton import SYSTEM_PROMPT, instruction
from tests.u1.session.scripted import CLUSTER_ID, GATEWAY_TOOL, NAMESPACE, call_k8s_read, say

POD_NAMES = ("checkout-6c86c56bd4-z2bvb", "flagd-6c9f848b4f-dh7vc", "payment-58dfcfcd67-gd9cq")


def start(under: Any, incident: Any) -> dict[str, str]:
    """Hand the incident's SessionStartRequest to the session, as the runtime does."""
    payload = json.loads(incident.request.model_dump_json())
    return under.session.accept(payload, runtime_session_id(incident.incident_id))


def test_req_050_read_ok_escalates_with_the_pods_the_tool_listed(
    pipeline: Any,
    open_incident: Callable[..., Any],
    make_session: Callable[..., Any],
    pod_listing: ToolReply,
    fake_clock: Any,
) -> None:
    """REQ-034, REQ-050, REQ-121.1, REQ-132.1, REQ-120.6: one read, then the end write (S1).

    The session records its start on the incident, makes one k8s_read through the
    Gateway for the pods of otel-demo in the lab cluster, stops once the read
    succeeds, and escalates the incident with skeleton_read_done, the ReadCheck,
    the session summary, its tokens and steps, and the service's marker released.
    """
    incident = open_incident()
    under = make_session([call_k8s_read()], [pod_listing])

    answer = start(under, incident)

    assert answer == {
        "status": "accepted",
        "incident_id": incident.incident_id,
        "session_id": runtime_session_id(incident.incident_id),
    }
    assert under.gateway.calls == [
        (GATEWAY_TOOL, {"cluster": CLUSTER_ID, "namespace": NAMESPACE, "kind": "Pod", "limit": 100})
    ]
    stored = pipeline.incident(incident.incident_id)
    assert stored.status is IncidentStatus.ESCALATED
    assert stored.escalation_reason is EscalationReason.SKELETON_READ_DONE
    assert stored.timestamps.session_started == fake_clock.now()
    assert stored.timestamps.escalated == fake_clock.now()
    check = stored.read_check
    assert check is not None
    assert (check.succeeded, check.item_count, check.item_names) == (True, 3, POD_NAMES)
    assert (check.tool, check.namespace, check.resource) == ("k8s_read", NAMESPACE, "pods")
    assert stored.last_session is not None
    assert stored.last_session.ended_reason is SessionEndReason.READ_OK
    assert stored.last_session.session_id == runtime_session_id(incident.incident_id)
    (call,) = stored.last_session.tool_calls
    assert (call.tool, call.decision, call.deny_reason) == ("k8s_read", ToolDecision.ALLOWED, None)
    assert (stored.steps_used, stored.tokens_used) == (1, 120)
    assert len(under.model.requests) == 1
    assert pipeline.open_markers() == {}
    assert under.metrics.counts == {
        ("SessionsStarted", None): 1,
        ("SessionsEnded", "read_ok"): 1,
    }
    assert under.metrics.durations == {"AlertToSessionSeconds": [25.0]}


def test_req_050_failed_read_is_retried_twice_then_escalated_read_failed(
    pipeline: Any,
    open_incident: Callable[..., Any],
    make_session: Callable[..., Any],
) -> None:
    """REQ-050, BR5.5, BR5.6: an unreachable read is tried 3 times; a refusal only once (S10).

    When the Gateway cannot reach the server, k8s_read tries again twice, with a
    short pause, then the model gives up and the incident is escalated read_failed
    with the kind of error. When Rancher refuses the read, nothing is retried, and
    the ReadCheck says denied.
    """
    unreachable = open_incident("payment")
    refused = open_incident("checkout", fingerprint="b1c2d3e4f5a60718")
    down = GatewayError(ReadErrorKind.UNREACHABLE, "JSON-RPC -32603")
    first = make_session([call_k8s_read(), say("I could not list the pods.")], [down] * 3)
    forbidden = ToolReply(
        is_error=True,
        text='pods is forbidden: User "u-abcde" cannot list resource "pods" in the namespace',
    )
    second = make_session([call_k8s_read(), say("Listing pods is not allowed.")], [forbidden])

    start(first, unreachable)
    start(second, refused)

    for under, incident, kind, calls in (
        (first, unreachable, ReadErrorKind.UNREACHABLE, 3),
        (second, refused, ReadErrorKind.DENIED, 1),
    ):
        stored = pipeline.incident(incident.incident_id)
        assert stored.status is IncidentStatus.ESCALATED
        assert stored.escalation_reason is EscalationReason.READ_FAILED
        assert stored.read_check is not None
        assert (stored.read_check.succeeded, stored.read_check.error_kind) == (False, kind)
        assert stored.read_check.item_count is None
        assert len(under.gateway.calls) == calls
        assert stored.steps_used == 2
    assert first.pauses == [1.0, 2.0]
    assert second.pauses == []


def test_model_that_makes_no_call_is_escalated_model_made_no_call(
    pipeline: Any, open_incident: Callable[..., Any], make_session: Callable[..., Any]
) -> None:
    """BR5.4, S11: a model that answers without calling k8s_read ends the session.

    The incident is escalated model_made_no_call, with no ReadCheck and no tool
    call, and the Gateway is never called.
    """
    incident = open_incident()
    under = make_session([say("The namespace probably has a few pods.")])

    start(under, incident)

    stored = pipeline.incident(incident.incident_id)
    assert stored.escalation_reason is EscalationReason.MODEL_MADE_NO_CALL
    assert stored.read_check is None
    assert stored.last_session is not None
    assert stored.last_session.tool_calls == ()
    assert under.gateway.calls == []
    assert stored.steps_used == 1
    assert under.metrics.counts[("SessionsEnded", "model_made_no_call")] == 1


def test_req_120_step_cap_stops_the_session_after_three_model_calls(
    pipeline: Any, open_incident: Callable[..., Any], make_session: Callable[..., Any]
) -> None:
    """REQ-120.4, BR5.3: at most 3 model steps; the fourth call is never made.

    The model asks for k8s_read again and again, and every read times out. After
    three model calls the session stops, escalated step_cap_reached, with each
    read tried three times (BR5.5) and the last error kept.
    """
    timed_out = GatewayError(ReadErrorKind.TIMEOUT, "no answer within the time limit")
    incident = open_incident()
    under = make_session([call_k8s_read()] * 5, [timed_out] * 9)

    start(under, incident)

    stored = pipeline.incident(incident.incident_id)
    assert stored.escalation_reason is EscalationReason.STEP_CAP_REACHED
    assert stored.steps_used == 3
    assert len(under.model.requests) == 3
    assert len(under.gateway.calls) == 9
    assert stored.last_session is not None
    assert len(stored.last_session.tool_calls) == 3
    assert stored.read_check is not None
    assert stored.read_check.error_kind is ReadErrorKind.TIMEOUT


def test_session_error_still_escalates_the_incident(
    pipeline: Any,
    open_incident: Callable[..., Any],
    make_session: Callable[..., Any],
    telemetry: Any,
) -> None:
    """W3 step 7: anything unexpected ends the session session_error, and escalates.

    A model call that fails, as every Bedrock call from the lab account does
    today, and a cluster ID that is not configured yet, both end the session with
    session_error. The incident is escalated, never left investigating, and the
    log names the error class.
    """
    failing_model = open_incident("payment")
    no_cluster = open_incident("checkout", fingerprint="b1c2d3e4f5a60718")
    model_down = make_session([RuntimeError("model access is blocked for this account")])

    def missing_cluster_id() -> Any:
        raise LookupError("the cluster ID parameter holds no ID yet")

    unconfigured = make_session([call_k8s_read()], read=missing_cluster_id)

    start(model_down, failing_model)
    start(unconfigured, no_cluster)

    for incident in (failing_model, no_cluster):
        stored = pipeline.incident(incident.incident_id)
        assert stored.status is IncidentStatus.ESCALATED
        assert stored.escalation_reason is EscalationReason.SESSION_ERROR
    assert unconfigured.model.requests == []
    errors = {
        line["error_class"]
        for line in telemetry.logs()
        if line.get("component") == "session" and "error_class" in line
    }
    assert errors >= {"RuntimeError", "LookupError"}


def test_req_034_duplicate_start_is_ignored_while_the_first_session_runs(
    pipeline: Any,
    open_incident: Callable[..., Any],
    make_session: Callable[..., Any],
    pod_listing: ToolReply,
) -> None:
    """REQ-034, BR4.4, RD-2: one session per incident, however many starts arrive.

    A second start while the first session runs is answered ignored, and makes no
    second read. After the first session's end write, a further start for the now
    escalated incident is ignored too.
    """
    incident = open_incident()
    under = make_session([call_k8s_read()], [pod_listing], defer=True)

    assert start(under, incident)["status"] == "accepted"
    assert start(under, incident) == {"status": "ignored", "reason": "session_already_started"}
    under.deferred.run_all()
    assert start(under, incident) == {"status": "ignored", "reason": "incident_terminal"}

    assert len(under.model.requests) == 1
    assert len(under.gateway.calls) == 1
    assert under.metrics.counts[("SessionsStarted", None)] == 1
    assert pipeline.incident(incident.incident_id).status is IncidentStatus.ESCALATED


def test_req_054_instruction_holds_no_incident_text_and_one_read_only_tool(
    open_incident: Callable[..., Any], make_session: Callable[..., Any], pod_listing: ToolReply
) -> None:
    """REQ-054.1, BR5.2, REQ-111.1, BR5.1: the model gets a fixed instruction and one tool.

    Nothing from the incident reaches the model: not its ID, service, alert name,
    severity or fingerprint. Its one tool is k8s_read, whose only argument can only
    be the demo namespace.
    """
    incident = open_incident(
        "payment", alertname="PaymentErrorRatioHigh", fingerprint="f00dfacecafebeef"
    )
    under = make_session([call_k8s_read()], [pod_listing])

    start(under, incident)

    (request,) = under.model.requests
    assert request["system_prompt"] == SYSTEM_PROMPT
    assert request["messages"][0]["content"] == [{"text": instruction(NAMESPACE)}]
    sent = under.model.text_sent()
    for incident_text in (
        incident.incident_id,
        "payment",
        "PaymentErrorRatioHigh",
        "critical",
        "f00dfacecafebeef",
    ):
        assert incident_text not in sent
    (tool,) = request["tool_specs"]
    assert tool["name"] == "k8s_read"
    assert tool["inputSchema"]["json"]["properties"]["namespace"]["enum"] == [NAMESPACE]
    assert tool["inputSchema"]["json"]["additionalProperties"] is False


def test_req_050_evidence_comes_from_the_tool_not_from_the_model(
    pipeline: Any,
    open_incident: Callable[..., Any],
    make_session: Callable[..., Any],
    pod_listing: ToolReply,
) -> None:
    """REQ-050, BR5.6, REQ-054.1: the ReadCheck is the tool's response, whatever the model says.

    The model claims 42 pods with made-up names; the ReadCheck holds the three pods
    the tool returned. The model is told only how many pods were listed, never
    their names, and asking for another namespace is refused without a read.
    """
    incident = open_incident()
    claim = "There are 42 pods, invented-pod-1 to invented-pod-42."
    under = make_session(
        [call_k8s_read("kube-system", text=claim), call_k8s_read(text=claim)], [pod_listing]
    )

    start(under, incident)

    stored = pipeline.incident(incident.incident_id)
    assert stored.read_check is not None
    assert (stored.read_check.item_count, stored.read_check.item_names) == (3, POD_NAMES)
    assert "invented-pod" not in stored.model_dump_json()
    assert stored.last_session is not None
    refused, allowed = stored.last_session.tool_calls
    assert (refused.decision, refused.deny_reason) == (ToolDecision.DENIED, DenyReason.POLICY)
    assert allowed.decision is ToolDecision.ALLOWED
    assert len(under.gateway.calls) == 1
    second_request = json.dumps(under.model.requests[1]["messages"])
    assert "lists the pods of one namespace only" in second_request
    assert not any(name in second_request for name in POD_NAMES)


def test_req_104_model_and_tool_calls_are_traced_with_the_incident_id(
    open_incident: Callable[..., Any],
    make_session: Callable[..., Any],
    pod_listing: ToolReply,
    spans: Any,
) -> None:
    """REQ-104.1, BR5.10, OD-1: every model call and tool call carries the incident ID.

    The session's own span, the agent's spans, the model call and the k8s_read
    call each carry incident_id and the session's ID.
    """
    incident = open_incident()
    under = make_session([call_k8s_read()], [pod_listing])

    start(under, incident)

    finished = spans.get_finished_spans()
    session_id = runtime_session_id(incident.incident_id)
    tool_spans = [span for span in finished if "k8s_read" in span.name]
    model_spans = [span for span in finished if span.name.startswith("chat")]
    (root,) = [span for span in finished if span.name == "skeleton_session"]
    assert tool_spans
    assert model_spans
    for span in [root, *tool_spans, *model_spans]:
        assert span.attributes is not None
        assert span.attributes.get("incident_id") == incident.incident_id
        assert span.attributes.get("session.id") == session_id
    assert {span.context.trace_id for span in [*tool_spans, *model_spans]} == {
        root.context.trace_id
    }


@pytest.mark.parametrize("payload", [{"incident_id": "x"}, "not a start"])
def test_req_034_a_request_that_is_not_a_start_is_ignored(
    payload: object, make_session: Callable[..., Any]
) -> None:
    """REQ-034: the runtime answers ignored to anything that is not a session start (C4)."""
    under = make_session([])

    assert under.session.accept(payload, None) == {"status": "ignored", "reason": "invalid_request"}
    assert under.model.requests == []
