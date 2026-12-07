"""Tests of tools/skeleton/verify.py (plan Step 38): the skeleton checkpoint's verification.

The steps are those of the skeleton acceptance scenario (functional-spec.md):
3 (AC2.6.1), 4 (AC3.1.1), 5 (AC3.1.2), 6, and 7 (AC3.1.3, BR7.1 to BR7.4).
"""

import io
import json
from datetime import UTC, datetime, timedelta
from typing import Any

import boto3
import httpx
import pytest
from botocore.stub import Stubber

from agents.contracts.alert import AlertPayload, AlertRecord, AlertStatus
from agents.contracts.common import utc_now
from agents.contracts.incident import (
    DenyReason,
    EscalationReason,
    IncidentPatch,
    IncidentStatus,
    ReadCheck,
    ReadErrorKind,
    SessionEndReason,
    SessionSummary,
    ToolCallRecord,
    ToolDecision,
)
from agents.investigator.gateway import GatewayError, ToolReply
from agents.ledger.dynamodb import DynamoLedgerStore
from agents.ledger.ledger import IncidentLedger
from tests.u1.tools_skeleton.conftest import (
    INCIDENT_ID,
    FakeSources,
    FakeTime,
    build_incident,
)
from tools.skeleton import verify

SINCE = "2026-11-12T23:29:00Z"
REVIEWS = [
    "delete pods in otel-demo",
    "patch pods in otel-demo",
    "create pods in otel-demo",
    "delete deployments.apps in otel-demo",
    "patch deployments.apps in otel-demo",
    "get secrets in otel-demo",
    "list secrets in otel-demo",
    "watch secrets in otel-demo",
    "delete pods cluster-wide",
    "patch pods cluster-wide",
    "create pods cluster-wide",
    "delete deployments.apps cluster-wide",
    "patch deployments.apps cluster-wide",
    "get secrets cluster-wide",
    "list secrets cluster-wide",
    "watch secrets cluster-wide",
]
IN_LOCAL = ", in Rancher's own cluster"
LOCAL_YES = [
    f"get clusters.management.cattle.io local{IN_LOCAL}",
    f"get clusters.management.cattle.io for the lab cluster{IN_LOCAL}",
]
LOCAL_NO = [
    f"list clusters.management.cattle.io cluster-wide{IN_LOCAL}",
    f"watch clusters.management.cattle.io cluster-wide{IN_LOCAL}",
    f"get clusters.management.cattle.io c-other{IN_LOCAL}",
    f"create clusters.management.cattle.io cluster-wide{IN_LOCAL}",
    f"update clusters.management.cattle.io local{IN_LOCAL}",
    f"patch clusters.management.cattle.io local{IN_LOCAL}",
    f"delete clusters.management.cattle.io for the lab cluster{IN_LOCAL}",
    f"get secrets cluster-wide{IN_LOCAL}",
    f"list secrets cluster-wide{IN_LOCAL}",
    f"get secrets in cattle-system{IN_LOCAL}",
    f"list secrets in cattle-system{IN_LOCAL}",
    f"list pods in cattle-system{IN_LOCAL}",
    f"list users.management.cattle.io cluster-wide{IN_LOCAL}",
    f"list tokens.management.cattle.io cluster-wide{IN_LOCAL}",
    f"list globalroles.management.cattle.io cluster-wide{IN_LOCAL}",
    f"list globalrolebindings.management.cattle.io cluster-wide{IN_LOCAL}",
    f"create globalrolebindings.management.cattle.io cluster-wide{IN_LOCAL}",
    f"update globalroles.management.cattle.io cluster-wide{IN_LOCAL}",
]
LAB_CLUSTER_ID = "c-m-abc12345"


def run(sources: Any, fake_time: FakeTime, *arguments: str) -> tuple[int, list[str]]:
    out = io.StringIO()
    code = verify.main(
        ["--since", SINCE, *arguments], clock=fake_time.clock(), sources=sources, out=out
    )
    return code, out.getvalue().splitlines()


def step(lines: list[str], name: str) -> str:
    (line,) = [line for line in lines if line.startswith(f"{name} ")]
    return line


def test_req_034_a_working_skeleton_passes_steps_3_to_7(
    sources: FakeSources, fake_time: FakeTime
) -> None:
    """REQ-034, REQ-120.1, REQ-120.2, REQ-104, REQ-050, REQ-102: the checkpoint's evidence.

    The record and the session start are on time and the metric agrees; one
    allowed k8s_read call listed pods and its span carries the incident ID; the
    incident ended skeleton_read_done; 16 access reviews in the lab cluster answer
    no, and in Rancher's own cluster 18 answer no and 2 yes (ADR-0008, REQ-050.1);
    the Gateway lists one tool, refuses another and logs it. Late evidence is
    waited for.
    """
    sources.metrics = {"AlertToSessionSeconds": [[], [41.0]], "SessionsEnded": [[1.0]]}
    sources.log_counts = [0, 0, 1]

    code, lines = run(sources, fake_time)

    assert code == 0
    assert lines[-6:] == [
        f"Step 3 (AC2.6.1) PASS: incident {INCIDENT_ID} was recorded 7.2 s after the alert "
        "fired (limit 60 s).",
        "Step 4 (AC3.1.1) PASS: the session started 41.0 s after the alert fired (limit 120 s); "
        "AlertToSessionSeconds peaked at 41.0 s.",
        "Step 5 (AC3.1.2) PASS: one allowed k8s_read call listed 3 pods in otel-demo; the trace "
        "has 5 spans with the incident ID, one of them execute_tool k8s_read.",
        "Step 6 PASS: escalated with skeleton_read_done; SessionsEnded counted the read_ok end.",
        "Step 7 (AC3.1.3) PASS: 36 of 36 access reviews answered as expected (lab cluster: "
        "16 no; Rancher's own cluster: 18 no, 2 yes); the Gateway lists only "
        "k8s-read___listKubernetesResources; the Gateway refused "
        "k8s-read___patchKubernetesResource as not_in_catalogue; its log holds the refusal.",
        "Result: PASS, 5 of 5 steps passed.",
    ]
    assert fake_time.sleeps == [10.0, 10.0, 10.0]
    since = datetime(2026, 11, 12, 23, 29, tzinfo=UTC)
    assert ("find_incident", "payment", since) in sources.asked
    (reviews,) = [asked[1] for asked in sources.asked if asked[0] == "answer_access_reviews"]
    assert [review.label() for review in reviews] == REVIEWS + LOCAL_YES + LOCAL_NO
    assert [review.expect_allowed for review in reviews] == [False] * 16 + [True] * 2 + [False] * 18
    assert [review.local for review in reviews] == [False] * 16 + [True] * 20
    assert reviews[13].body() == {
        "apiVersion": "authorization.k8s.io/v1",
        "kind": "SelfSubjectAccessReview",
        "spec": {"resourceAttributes": {"verb": "get", "group": "", "resource": "secrets"}},
    }
    assert reviews[13].path(LAB_CLUSTER_ID) == (
        f"/k8s/clusters/{LAB_CLUSTER_ID}/apis/authorization.k8s.io/v1/selfsubjectaccessreviews"
    )
    fired = build_incident().timestamps.alert_fired
    metric_asks = {asked[1]: asked[2:] for asked in sources.asked if asked[0] == "metric_values"}
    assert metric_asks == {
        "AlertToSessionSeconds": ({"component": "session"}, "Maximum", fired),
        "SessionsEnded": ({"component": "session", "reason": "read_ok"}, "Sum", fired),
    }
    assert [asked[1] for asked in sources.asked if asked[0] == "gateway_log_entries"] == [
        "patchKubernetesResource"
    ] * 3


@pytest.mark.parametrize(
    ("record_after", "start_after", "suspect", "metric", "step_3", "step_4"),
    [
        (
            75.0,
            130.0,
            False,
            [[130.0]],
            f"FAIL: incident {INCIDENT_ID} was recorded 75.0 s after the alert fired (limit 60 s).",
            "FAIL: the session started 130.0 s after the alert fired (limit 120 s); "
            "AlertToSessionSeconds peaked at 130.0 s.",
        ),
        (
            7.2,
            41.0,
            True,
            [[41.0]],
            "FAIL: the alert's start time is suspect (BR1.7), so no latency.",
            "FAIL: the alert's start time is suspect (BR1.7), so no latency.",
        ),
        (
            7.2,
            41.0,
            False,
            [[]],
            f"PASS: incident {INCIDENT_ID} was recorded 7.2 s after the alert fired (limit 60 s).",
            "FAIL: the session started 41.0 s after the alert fired (limit 120 s), but "
            "AlertToSessionSeconds has no data point.",
        ),
        (
            7.2,
            None,
            False,
            [[]],
            f"PASS: incident {INCIDENT_ID} was recorded 7.2 s after the alert fired (limit 60 s).",
            "FAIL: the session never started.",
        ),
    ],
)
def test_req_120_late_or_unmeasured_latencies_fail_steps_3_and_4(
    sources: FakeSources,
    fake_time: FakeTime,
    record_after: float,
    start_after: float | None,
    suspect: bool,
    metric: list[list[float]],
    step_3: str,
    step_4: str,
) -> None:
    """REQ-120.1, REQ-120.2: 60 s to the record, 120 s to the session, both from the alert.

    A start time the intake marked suspect cannot be measured, and a session start
    without its metric data point fails, so the metric path is proven too (REQ-120.6).
    """
    sources.incidents = [
        build_incident(record_after=record_after, start_after=start_after, suspect=suspect)
    ]
    sources.metrics = {"AlertToSessionSeconds": metric, "SessionsEnded": [[1.0]]}

    code, lines = run(sources, fake_time)

    assert code == 1
    assert step(lines, "Step 3 (AC2.6.1)") == f"Step 3 (AC2.6.1) {step_3}"
    assert step(lines, "Step 4 (AC3.1.1)") == f"Step 4 (AC3.1.1) {step_4}"
    assert lines[-1].startswith("Result: FAIL")


@pytest.mark.parametrize(
    ("incident", "spans", "ended", "step_5", "step_6"),
    [
        (
            build_incident(reason="read_failed", ended="read_failed", read_ok=False),
            [[]],
            [[]],
            "FAIL: the read failed: unreachable; no span carries the incident ID.",
            "FAIL: its escalation reason is read_failed; its session ended read_failed; "
            "SessionsEnded has counted no read_ok end.",
        ),
        (
            build_incident(calls=(("k8s_read", "allowed"), ("k8s_read", "denied")), pods=0),
            [["chat", "execute_tool k8s_read", "execute_tool k8s_read"]],
            [[1.0]],
            "FAIL: the session recorded 2 tool calls, 1 of them allowed k8s_read calls, where "
            "one is expected; the read listed no pod; the trace has 2 execute_tool k8s_read "
            "spans, not one.",
            "PASS: escalated with skeleton_read_done; SessionsEnded counted the read_ok end.",
        ),
        (
            build_incident(status="investigating", reason=None, ended=None),
            [["skeleton_session"]],
            [[]],
            "FAIL: the session recorded 0 tool calls, 0 of them allowed k8s_read calls, where "
            "one is expected; the incident has no ReadCheck; the trace has 0 execute_tool "
            "k8s_read spans, not one.",
            "FAIL: the incident is investigating, not escalated; its escalation reason is None; "
            "its session ended None; SessionsEnded has counted no read_ok end.",
        ),
    ],
)
def test_req_050_a_failed_unread_or_unfinished_session_fails_steps_5_and_6(
    sources: FakeSources,
    fake_time: FakeTime,
    incident: Any,
    spans: list[list[str]],
    ended: list[list[float]],
    step_5: str,
    step_6: str,
) -> None:
    """REQ-050, REQ-104, BR5.6, BR5.7: the read, its trace and the end are each evidence.

    A failed read, an extra or denied call, a listing with no pod, a trace with no
    span or with two tool spans, and an incident still investigating when the wait
    ends all fail, each named in the step's line.
    """
    sources.incidents = [incident]
    sources.spans = spans
    sources.metrics = {"AlertToSessionSeconds": [[41.0]], "SessionsEnded": ended}

    code, lines = run(sources, fake_time, "--wait-minutes", "1")

    assert code == 1
    assert step(lines, "Step 5 (AC3.1.2)") == f"Step 5 (AC3.1.2) {step_5}"
    assert step(lines, "Step 6") == f"Step 6 {step_6}"


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        (
            {"answers": {"get secrets cluster-wide": True}},
            "1 access reviews answered yes where no is expected: get secrets cluster-wide",
        ),
        (
            {"answers": verify.VerifyError("Rancher refused the access review x with HTTP 401")},
            "the access reviews could not run: Rancher refused the access review x with HTTP 401",
        ),
        (
            {"tools": (verify.GATEWAY_TOOL, verify.UNLISTED_TOOL)},
            "the Gateway lists k8s-read___listKubernetesResources, "
            "k8s-read___patchKubernetesResource, not k8s-read___listKubernetesResources alone",
        ),
        (
            {"tools": GatewayError(ReadErrorKind.DENIED, "HTTP 403", DenyReason.POLICY)},
            "the Gateway's catalogue could not be listed: denied: HTTP 403",
        ),
        (
            {"unlisted": ToolReply(is_error=False, text="{}")},
            "the Gateway passed the call to k8s-read___patchKubernetesResource on to a server",
        ),
        (
            {"unlisted": GatewayError(ReadErrorKind.UNREACHABLE, "JSON-RPC -32603")},
            "the Gateway answered k8s-read___patchKubernetesResource with unreachable, "
            "not not_in_catalogue",
        ),
        ({"log_counts": [0]}, "the Gateway's log holds no entry for the refusal"),
    ],
)
def test_req_102_a_yes_a_wider_catalogue_or_an_unlogged_refusal_fails_step_7(
    sources: FakeSources, fake_time: FakeTime, change: dict[str, Any], expected: str
) -> None:
    """REQ-102, REQ-110, BR7.1, BR7.2: any yes, any extra tool, any call let through fails.

    So does an access review Rancher would not answer, and a refusal the Gateway
    did not log. A refusal that comes back as a tool error naming the unknown tool
    counts as not_in_catalogue, as a JSON-RPC error does.
    """
    for name, value in change.items():
        setattr(sources, name, value)

    code, lines = run(sources, fake_time)

    assert code == 1
    line = step(lines, "Step 7 (AC3.1.3)")
    assert line.startswith("Step 7 (AC3.1.3) FAIL: ")
    assert expected in line
    unknown = ToolReply(is_error=True, text="Unknown tool: k8s-read___patchKubernetesResource")
    assert verify.refusal(lambda: unknown) == (
        True,
        "refused k8s-read___patchKubernetesResource as not_in_catalogue",
    )


@pytest.mark.parametrize(
    ("answers", "expected"),
    [
        (
            {f"list clusters.management.cattle.io cluster-wide{IN_LOCAL}": True},
            [
                "1 access reviews answered yes where no is expected: "
                f"list clusters.management.cattle.io cluster-wide{IN_LOCAL}"
            ],
        ),
        (
            {
                f"get clusters.management.cattle.io c-other{IN_LOCAL}": True,
                f"get secrets in cattle-system{IN_LOCAL}": True,
                f"get clusters.management.cattle.io for the lab cluster{IN_LOCAL}": False,
            },
            [
                "2 access reviews answered yes where no is expected: "
                f"get clusters.management.cattle.io c-other{IN_LOCAL}, "
                f"get secrets in cattle-system{IN_LOCAL}",
                "1 access reviews answered no where yes is expected: "
                f"get clusters.management.cattle.io for the lab cluster{IN_LOCAL}",
            ],
        ),
        (
            {f"get clusters.management.cattle.io local{IN_LOCAL}": False},
            [
                "1 access reviews answered no where yes is expected: "
                f"get clusters.management.cattle.io local{IN_LOCAL}"
            ],
        ),
        ([False] * 16, ["16 answers came back for 36 access reviews"]),
    ],
)
def test_req_050_1_rancher_own_cluster_answers_only_the_two_record_gets(
    sources: FakeSources,
    fake_time: FakeTime,
    answers: dict[str, bool] | list[bool],
    expected: list[str],
) -> None:
    """REQ-050.1, ADR-0008: in Rancher's own cluster, get the two records, and nothing more.

    A grant widened to list the records, to read another record or a Secret fails
    step 7, as does a grant narrowed so far that the read server's lookup would be
    refused: each wrong answer is named, yes where no is expected and the reverse.
    So does an adapter that answers fewer reviews than it was asked.
    """
    sources.answers = answers

    code, lines = run(sources, fake_time)

    assert code == 1
    assert step(lines, "Step 7 (AC3.1.3)") == f"Step 7 (AC3.1.3) FAIL: {'; '.join(expected)}."
    assert lines[-1] == "Result: FAIL, 4 of 5 steps passed."


def test_req_050_1_a_review_names_one_object_at_most() -> None:
    """A review of the lab cluster's record needs its ID, and names nothing else besides."""
    lab_record = verify.Review(
        "get", "management.cattle.io", "clusters", None, names_lab_cluster=True, local=True
    )
    assert lab_record.body(LAB_CLUSTER_ID)["spec"] == {
        "resourceAttributes": {
            "verb": "get",
            "group": "management.cattle.io",
            "resource": "clusters",
            "name": LAB_CLUSTER_ID,
        }
    }
    assert lab_record.path(LAB_CLUSTER_ID) == (
        "/k8s/clusters/local/apis/authorization.k8s.io/v1/selfsubjectaccessreviews"
    )
    with pytest.raises(ValueError, match="needs the lab cluster's ID"):
        lab_record.body()
    with pytest.raises(ValueError, match="name or names_lab_cluster, not both"):
        verify.Review("get", "", "pods", None, "x", names_lab_cluster=True)


class UnreadableTable(FakeSources):
    def find_incident(self, service: str, since: datetime) -> Any:
        raise verify.VerifyError("the incident table could not be read: AccessDeniedException")


def test_req_034_waits_for_the_incident_and_reports_one_that_never_comes(
    sources: FakeSources, fake_time: FakeTime
) -> None:
    """REQ-034: the verification polls the table until the incident ends, within its limit.

    No incident, or a table it cannot read, fails steps 3 to 6 with the reason; the
    access reviews and the Gateway checks still run. --incident-id reads that
    incident instead, and a malformed instant or wait is a usage error.
    """
    sources.incidents = [None, build_incident(status="investigating", ended=None), build_incident()]

    code, lines = run(sources, fake_time)

    assert code == 0
    assert lines[0] == (
        "Waiting up to 20 minutes for the newest payment incident, created since "
        "2026-11-12T23:29:00.000Z, to end..."
    )
    assert [asked[0] for asked in sources.asked].count("find_incident") == 3
    assert fake_time.sleeps == [10.0, 10.0]

    never = FakeSources(incidents=[None])
    code, lines = run(never, FakeTime(), "--wait-minutes", "1")
    assert code == 1
    for name in ("Step 3 (AC2.6.1)", "Step 4 (AC3.1.1)", "Step 5 (AC3.1.2)", "Step 6"):
        assert step(lines, name) == (
            f"{name} FAIL: no payment incident was recorded since 2026-11-12T23:29:00.000Z."
        )
    assert step(lines, "Step 7 (AC3.1.3)").startswith("Step 7 (AC3.1.3) PASS")
    assert [asked[0] for asked in never.asked].count("find_incident") == 7

    unreadable = UnreadableTable()
    code, lines = run(unreadable, FakeTime())
    assert code == 1
    assert step(lines, "Steps 3 to 6") == (
        "Steps 3 to 6 FAIL: the incident table could not be read: AccessDeniedException."
    )

    chosen = FakeSources()
    assert run(chosen, FakeTime(), "--incident-id", INCIDENT_ID)[0] == 0
    assert ("get_incident", INCIDENT_ID) in chosen.asked
    for arguments in (["--since", "yesterday"], ["--since", "2026-11-12T23:29:00"]):
        with pytest.raises(SystemExit) as usage:
            verify.main(arguments, clock=FakeTime().clock(), sources=FakeSources())
        assert usage.value.code == 2
    with pytest.raises(SystemExit) as usage:
        verify.main(["--wait-minutes", "0"], clock=FakeTime().clock(), sources=FakeSources())
    assert usage.value.code == 2


def record_skeleton_incident(pipeline: Any, base: datetime, service: str) -> str:
    """Record an alert and its session through the ledger, as the intake and the session do."""
    now = {"value": base + timedelta(seconds=7)}
    ledger = IncidentLedger(
        DynamoLedgerStore(pipeline.dynamodb, pipeline.table_name),
        clock=lambda: now["value"],
        sleep=lambda _: None,
    )
    payload = AlertPayload.model_validate(
        {
            "labels": {
                "cloud": "aws",
                "cluster": "sre-lab-eks",
                "alertname": "PaymentErrorRatioHigh",
                "severity": "critical",
                "service": service,
            },
            "startsAt": base.isoformat(),
            "fingerprint": f"{service}-fingerprint",
        }
    )
    applied = ledger.apply_alert(
        AlertRecord.from_payload(payload, AlertStatus.FIRING, now["value"]), now["value"]
    )
    assert applied.incident_id is not None
    now["value"] = base + timedelta(seconds=41)
    ledger.advance(
        applied.incident_id,
        IncidentStatus.INVESTIGATING,
        IncidentPatch(session_started=now["value"]),
    )
    now["value"] = base + timedelta(seconds=50)
    ledger.advance(
        applied.incident_id,
        IncidentStatus.ESCALATED,
        IncidentPatch(
            escalation_reason=EscalationReason.SKELETON_READ_DONE,
            last_session=SessionSummary(
                session_id=f"sre-lab-incident-{applied.incident_id}",
                ended_reason=SessionEndReason.READ_OK,
                ended_at=now["value"],
                tool_calls=(
                    ToolCallRecord(
                        tool="k8s_read",
                        started_at=now["value"],
                        duration_ms=850,
                        decision=ToolDecision.ALLOWED,
                    ),
                ),
            ),
            read_check=ReadCheck(
                namespace="otel-demo",
                succeeded=True,
                item_count=2,
                item_names=("checkout-5b6c7d8e9-r7t2m", "payment-7c9d5f6b8-x2k4q"),
                completed_at=now["value"],
            ),
        ),
    )
    return applied.incident_id


def put_log_events(session: boto3.Session, group: str, messages: list[str], at: datetime) -> None:
    logs = session.client("logs")
    logs.create_log_group(logGroupName=group)
    logs.create_log_stream(logGroupName=group, logStreamName="events")
    stamp = int(at.timestamp() * 1000)
    logs.put_log_events(
        logGroupName=group,
        logStreamName="events",
        logEvents=[
            {"timestamp": stamp + index, "message": text} for index, text in enumerate(messages)
        ],
    )


def test_req_104_aws_sources_read_the_record_spans_metrics_and_logs(pipeline: Any) -> None:
    """REQ-104, REQ-120.6, REQ-110.2: the adapter reads only, and reads what the steps need.

    The newest incident of the service since the given instant, from the table;
    the names of the spans that carry its ID, in the runtime's own log group and
    in aws/spans, and not the session's log lines; its metric data points; and
    the Gateway's log entries that name the refused tool.
    """
    session = pipeline.session
    base = utc_now() - timedelta(minutes=10)
    record_skeleton_incident(pipeline, base - timedelta(minutes=30), "checkout")
    incident_id = record_skeleton_incident(pipeline, base, "payment")

    def span(name: str, incident: str) -> str:
        record = {"incident_id": incident}
        return json.dumps(
            {"traceId": "1" * 32, "spanId": "2" * 16, "name": name, "attributes": record}
        )

    put_log_events(
        session,
        "/aws/bedrock-agentcore/runtimes/sre_lab_session-AbCdE12345-DEFAULT",
        [
            span("execute_tool k8s_read", incident_id),
            span("chat", "01OTHER"),
            json.dumps({"message": "session started", "incident_id": incident_id}),
        ],
        base + timedelta(seconds=45),
    )
    put_log_events(
        session,
        "/aws/bedrock-agentcore/runtimes/other_agent-ZyXwV98765-DEFAULT",
        [span("execute_tool k8s_read", incident_id)],
        base + timedelta(seconds=45),
    )
    put_log_events(
        session,
        "aws/spans",
        [span("skeleton_session", incident_id), f"not a span, but it names {incident_id}"],
        base + timedelta(seconds=46),
    )
    put_log_events(
        session,
        "/aws/vendedlogs/bedrock-agentcore/gateway/sre-lab-tools",
        ['{"tool": "k8s-read___patchKubernetesResource", "error": "Unknown tool"}', '{"ok": 1}'],
        base + timedelta(minutes=5),
    )
    session.client("cloudwatch").put_metric_data(
        Namespace="SreLab/Skeleton",
        MetricData=[
            {
                "MetricName": "SessionsEnded",
                "Dimensions": [
                    {"Name": "component", "Value": "session"},
                    {"Name": "reason", "Value": "read_ok"},
                ],
                "Timestamp": base + timedelta(seconds=50),
                "Value": 1.0,
                "Unit": "Count",
            }
        ],
    )
    fake_time = FakeTime(current=base + timedelta(minutes=8))
    sources = verify.AwsSources(
        session, verify.Settings(since=base), verify.Console(io.StringIO()), fake_time.clock()
    )

    found = sources.find_incident("payment", base - timedelta(minutes=1))
    assert found is not None
    assert (found.incident_id, found.status, found.service) == (incident_id, "escalated", "payment")
    assert sources.find_incident("payment", base + timedelta(minutes=1)) is None
    assert sources.get_incident(incident_id) == found
    assert sources.get_incident("01NOSUCHINCIDENT0000000000") is None
    assert sorted(sources.span_names(incident_id, base)) == [
        "execute_tool k8s_read",
        "skeleton_session",
    ]
    assert sources.gateway_log_entries("patchKubernetesResource", base) == 1
    assert sources.metric_values(
        "SessionsEnded", {"component": "session", "reason": "read_ok"}, "Sum", base
    ) == [1.0]
    assert (
        sources.metric_values("AlertToSessionSeconds", {"component": "session"}, "Maximum", base)
        == []
    )
    missing = verify.AwsSources(
        session,
        verify.Settings(
            since=base,
            spans_log_group="no/such/group",
            runtime_name="no_such_runtime",
            table_name="no-such-table",
        ),
        verify.Console(io.StringIO()),
        fake_time.clock(),
    )
    assert missing.span_names(incident_id, base) == []
    with pytest.raises(verify.VerifyError, match="incident table could not be read: Resource"):
        missing.find_incident("payment", base)


GATEWAY_URL = (
    "https://sre-lab-tools-abcdefghij.gateway.bedrock-agentcore.us-east-1.amazonaws.com/mcp"
)


class FakeGateway:
    """The Gateway's MCP answers, over streamable HTTP with JSON responses: one tool listed."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        message = json.loads(request.content)
        if "id" not in message:
            return httpx.Response(202)
        method = message["method"]
        if method == "initialize":
            result: dict[str, Any] = {
                "protocolVersion": message["params"]["protocolVersion"],
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "fake-gateway", "version": "1.0.0"},
            }
        elif method == "tools/list":
            result = {"tools": [{"name": verify.GATEWAY_TOOL, "inputSchema": {"type": "object"}}]}
        else:
            name = message["params"]["name"]
            error = {"code": -32602, "message": f"Unknown tool: {name}"}
            return httpx.Response(200, json={"jsonrpc": "2.0", "id": message["id"], "error": error})
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": message["id"], "result": result})


def test_req_050_aws_sources_ask_rancher_with_the_agent_token_and_probe_the_gateway(
    pipeline: Any,
) -> None:
    """REQ-050, REQ-103.1, BR7.1 to BR7.4: the token comes from its secret, and is never shown.

    The access reviews go to Rancher's Kubernetes proxy, with the agent's token:
    the lab cluster's to its ID, Rancher's own cluster's to ``local``, naming the
    lab cluster's record by the ID in SSM. The Gateway is found by name and called
    signed with SigV4; it lists one tool and refuses the unlisted one as
    not_in_catalogue. A cluster ID that is still "unset", or a secret without the
    token, stops the reviews.
    """
    session = pipeline.session
    ssm = session.client("ssm")
    ssm.put_parameter(Name="/sre-lab/domain-name", Value="example.com", Type="String")
    ssm.put_parameter(Name="/sre-lab/rancher-cluster-id", Value=LAB_CLUSTER_ID, Type="String")
    token = "token-abcde:" + "s" * 54
    secrets = session.client("secretsmanager")
    secrets.create_secret(
        Name="sre-lab/rancher-agent-token", SecretString=json.dumps({"token": token})
    )
    seen: list[httpx.Request] = []

    def rancher(request: httpx.Request) -> httpx.Response:
        """Kubernetes' answers to an agent holding agent-cluster-lookup (ADR-0008)."""
        seen.append(request)
        review = json.loads(request.content)
        asked = review["spec"]["resourceAttributes"]
        allowed = (
            request.url.path.startswith("/k8s/clusters/local/")
            and asked["verb"] == "get"
            and asked["resource"] == "clusters"
            and asked.get("name") in {"local", LAB_CLUSTER_ID}
        )
        return httpx.Response(201, json={**review, "status": {"allowed": allowed}})

    gateway = FakeGateway()
    out = io.StringIO()
    console = verify.Console(out)
    sources = verify.AwsSources(
        session,
        verify.Settings(since=utc_now()),
        console,
        FakeTime().clock(),
        rancher_transport=httpx.MockTransport(rancher),
        gateway_transport=httpx.MockTransport(gateway),
    )
    gateway_item = {
        "gatewayId": "sre-lab-tools-abcdefghij",
        "name": "sre-lab-tools",
        "status": "READY",
        "createdAt": datetime(2026, 11, 14, tzinfo=UTC),
        "updatedAt": datetime(2026, 11, 14, tzinfo=UTC),
        "authorizerType": "AWS_IAM",
    }
    with Stubber(sources._control) as control:
        control.add_response("list_gateways", {"items": [gateway_item]}, {})
        control.add_response(
            "get_gateway",
            {
                **gateway_item,
                "gatewayArn": "arn:aws:bedrock-agentcore:us-east-1:123456789012:gateway/x",
                "gatewayUrl": GATEWAY_URL,
            },
            {"gatewayIdentifier": "sre-lab-tools-abcdefghij"},
        )

        answers = sources.answer_access_reviews(verify.access_reviews("otel-demo"))
        tools = sources.gateway_tools()
        refused = verify.refusal(sources.call_unlisted_tool)

    reviews = verify.access_reviews("otel-demo")
    assert answers == [review.expect_allowed for review in reviews]
    assert answers.count(True) == 2
    urls = [str(request.url.copy_with(query=None)) for request in seen]
    assert set(urls[:16]) == {
        f"https://rancher.example.com/k8s/clusters/{LAB_CLUSTER_ID}/apis/authorization.k8s.io/"
        "v1/selfsubjectaccessreviews"
    }
    assert set(urls[16:]) == {
        "https://rancher.example.com/k8s/clusters/local/apis/authorization.k8s.io/v1/"
        "selfsubjectaccessreviews"
    }
    names = [json.loads(r.content)["spec"]["resourceAttributes"].get("name") for r in seen]
    assert names[16:18] == ["local", LAB_CLUSTER_ID]
    assert {request.headers["authorization"] for request in seen} == {f"Bearer {token}"}
    assert {request.method for request in seen} == {"POST"}
    assert tools == (verify.GATEWAY_TOOL,)
    assert refused == (True, "refused k8s-read___patchKubernetesResource as not_in_catalogue")
    assert gateway.requests
    for request in gateway.requests:
        assert str(request.url) == GATEWAY_URL
        assert request.headers["authorization"].startswith("AWS4-HMAC-SHA256 ")
        assert "/us-east-1/bedrock-agentcore/aws4_request" in request.headers["authorization"]
    called = [json.loads(r.content) for r in gateway.requests if b'"tools/call"' in r.content]
    assert [message["params"] for message in called] == [
        {"name": verify.UNLISTED_TOOL, "arguments": {}}
    ]
    console.say(f"a line that would name {token} and example.com")
    assert token not in out.getvalue()
    assert "example.com" not in out.getvalue()

    ssm.put_parameter(
        Name="/sre-lab/rancher-cluster-id", Value="unset", Type="String", Overwrite=True
    )
    with pytest.raises(verify.VerifyError, match="holds no cluster ID"):
        sources.answer_access_reviews(verify.access_reviews("otel-demo"))
    ssm.put_parameter(
        Name="/sre-lab/rancher-cluster-id", Value=LAB_CLUSTER_ID, Type="String", Overwrite=True
    )
    secrets.put_secret_value(SecretId="sre-lab/rancher-agent-token", SecretString=token)
    with pytest.raises(verify.VerifyError, match="holds no token; run tools/lab/configure_rancher"):
        sources.answer_access_reviews(verify.access_reviews("otel-demo"))
    assert len(seen) == 36


def unreachable(request: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError("connection refused", request=request)


@pytest.mark.parametrize(
    ("answer", "message"),
    [
        (
            lambda request: httpx.Response(403),
            "Rancher refused the access review get clusters.management.cattle.io local, in "
            "Rancher's own cluster with HTTP 403; Rancher lets a user into its own cluster only "
            "with get on the local cluster record, so run tools/lab/configure_rancher.py",
        ),
        (
            lambda request: httpx.Response(500),
            "Rancher refused the access review get clusters.management.cattle.io local, in "
            "Rancher's own cluster with HTTP 500",
        ),
        (
            lambda request: httpx.Response(201, json={"status": {}}),
            "the access review get clusters.management.cattle.io local, in Rancher's own "
            "cluster came back without an answer",
        ),
        (unreachable, "Rancher did not answer: ConnectError"),
    ],
)
def test_req_050_1_an_http_error_in_rancher_own_cluster_stops_the_reviews(
    pipeline: Any, answer: Any, message: str
) -> None:
    """REQ-050.1, ADR-0008: an error from Rancher's own cluster is a reason, not a no.

    The lab cluster answers; Rancher's own cluster refuses with 403 (its gate,
    when the agent may not get the local record), fails with 500, answers without
    a verdict, or cannot be reached. Each stops the reviews with a reason that
    names the review and never the token or the domain.
    """
    session = pipeline.session
    ssm = session.client("ssm")
    ssm.put_parameter(Name="/sre-lab/domain-name", Value="example.com", Type="String")
    ssm.put_parameter(Name="/sre-lab/rancher-cluster-id", Value=LAB_CLUSTER_ID, Type="String")
    token = "token-fghij:" + "t" * 54
    session.client("secretsmanager").create_secret(
        Name="sre-lab/rancher-agent-token", SecretString=json.dumps({"token": token})
    )

    def rancher(request: httpx.Request) -> httpx.Response:
        if request.url.path.startswith("/k8s/clusters/local/"):
            response: httpx.Response = answer(request)
            return response
        review = json.loads(request.content)
        return httpx.Response(201, json={**review, "status": {"allowed": False}})

    out = io.StringIO()
    sources = verify.AwsSources(
        session,
        verify.Settings(since=utc_now()),
        verify.Console(out),
        FakeTime().clock(),
        rancher_transport=httpx.MockTransport(rancher),
    )

    with pytest.raises(verify.VerifyError) as stopped:
        sources.answer_access_reviews(verify.access_reviews("otel-demo"))

    assert str(stopped.value) == message
    assert token not in message
    assert "example.com" not in message
