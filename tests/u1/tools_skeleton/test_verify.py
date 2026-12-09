"""Tests of tools/skeleton/verify.py (plan Step 34): the skeleton checkpoint's check on Azure.

The steps are those of the skeleton acceptance scenario (functional-spec.md):
3 (AC2.6.1), 4 (AC3.1.1), 5 (AC3.1.2), 6, 7 (AC3.1.3, BR7.1 to BR7.4, BR9.3),
and the direct-call check of S16 (BR9.2).
"""

import io
import json
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs

import httpx
import pytest

from tests.u1.tools_skeleton.conftest import (
    AGENT_OID,
    BASE,
    GATEWAY_OID,
    INCIDENT_ID,
    LAB_OUTPUT,
    OTHER_OID,
    PERMANENT_OUTPUT,
    PRIVATE_VALUES,
    WORKSPACE,
    FakeSources,
    FakeTime,
    azure_settings,
    build_incident,
    incident_document,
    write_outputs,
)
from tools.skeleton import verify

SINCE = "2026-12-09T10:29:00Z"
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
LOCAL_GETS = [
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
AGENT_TOKEN = "token-abcde:0123456789abcdefghijklmnopqrstuvwxyz0123456789abcdefghij"  # noqa: S105
GOOD_LINES = [
    f"Step 3 (AC2.6.1) PASS: incident {INCIDENT_ID} was recorded 7.2 s after the alert "
    "fired (limit 60 s).",
    "Step 4 (AC3.1.1) PASS: the session started 41.0 s after the alert fired (limit 120 s).",
    "Step 5 (AC3.1.2) PASS: one allowed k8s_read call listed 3 pods in otel-demo; the trace "
    "has 5 spans with the incident ID: one tool_call k8s_read, 2 model calls and the session.",
    "Step 6 PASS: escalated with skeleton_read_done after a read_ok session.",
    "Step 7 (AC3.1.3) PASS: 36 of 36 access reviews answered as expected (lab cluster: "
    "16 no; Rancher's own cluster: 19 no, 1 yes); the gateway's catalogue holds k8s_read "
    "alone; the gateway refused k8s_patch as not_in_catalogue; its decision record holds the "
    "refusal.",
    "Step 7 (S16, BR9.2) PASS: the read server refused a call without a token with HTTP 401; "
    "its authentication admits the gateway's identity alone; the agent's identity holds no "
    "role on the Key Vault or its secrets.",
    "Result: PASS, 6 of 6 steps passed.",
]


def run(sources: Any, fake_time: FakeTime, folder: Path, *arguments: str) -> tuple[int, list[str]]:
    permanent, lab = write_outputs(folder)
    out = io.StringIO()
    code = verify.main(
        ["--settings", str(permanent), "--settings", str(lab), "--since", SINCE, *arguments],
        clock=fake_time.clock(),
        sources=sources,
        out=out,
    )
    return code, out.getvalue().splitlines()


def step(lines: list[str], name: str) -> str:
    (line,) = [line for line in lines if line.startswith(f"{name} ")]
    return line


def test_req_034_a_working_skeleton_passes_every_step(
    sources: FakeSources, fake_time: FakeTime, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """REQ-034, REQ-120.1, REQ-120.2, REQ-104, REQ-050, REQ-102, REQ-110: the checkpoint's evidence.

    The record and the session start are on time; one allowed k8s_read call
    listed pods, and the incident's trace has that call, the model calls and
    the session; the incident ended skeleton_read_done; 16 access reviews in the
    lab cluster answer no, and in Rancher's own cluster 19 answer no and 1 yes,
    the lab cluster's record and not ``local`` (ADR-0008, REQ-050.1); the
    catalogue holds k8s_read alone, the gateway refuses another tool and
    records it under the probe's ID; nothing goes
    around the gateway (S16). Late evidence is waited for, and the settings
    must come from both layers.
    """
    investigating = build_incident(status="investigating", reason=None, ended=None)
    sources.incidents = [investigating, build_incident()]
    sources.spans = [[], [verify.SESSION_SPAN], list(sources.spans[0])]
    sources.denials = [0, 1]

    code, lines = run(sources, fake_time, tmp_path)

    assert code == 0
    assert lines[-7:] == GOOD_LINES
    assert lines[0] == (
        "Waiting up to 20 minutes for the newest payment incident, created since "
        "2026-12-09T10:29:00.000Z, to end..."
    )
    assert fake_time.sleeps == [10.0] * 4
    since = datetime(2026, 12, 9, 10, 29, tzinfo=UTC)
    assert ("find_incident", "payment", since) in sources.asked
    (reviews,) = [asked[1] for asked in sources.asked if asked[0] == "answer_access_reviews"]
    assert [review.label() for review in reviews] == REVIEWS + LOCAL_GETS + LOCAL_NO
    expected = [False] * 16 + [False, True] + [False] * 18
    assert [review.expect_allowed for review in reviews] == expected
    assert [review.local for review in reviews] == [False] * 16 + [True] * 20
    assert reviews[13].body() == {
        "apiVersion": "authorization.k8s.io/v1",
        "kind": "SelfSubjectAccessReview",
        "spec": {"resourceAttributes": {"verb": "get", "group": "", "resource": "secrets"}},
    }
    assert reviews[16].body(LAB_CLUSTER_ID)["spec"] == {
        "resourceAttributes": {
            "verb": "get",
            "group": "management.cattle.io",
            "resource": "clusters",
            "name": "local",
        }
    }
    with pytest.raises(ValueError, match="needs the lab cluster's ID"):
        reviews[17].body()
    with pytest.raises(ValueError, match="name or names_lab_cluster, not both"):
        verify.Review("get", "", "pods", None, "x", names_lab_cluster=True)
    (probe,) = [asked[1] for asked in sources.asked if asked[0] == "call_unlisted_tool"]
    assert probe.startswith("verify-")
    assert len(probe) == len("verify-") + 32
    denials = [asked[1:] for asked in sources.asked if asked[0] == "gateway_denials"]
    assert denials == [(probe, BASE + timedelta(minutes=2, seconds=30))] * 2

    by_id = FakeSources()
    code, lines = run(by_id, FakeTime(), tmp_path, "--incident-id", INCIDENT_ID)
    assert code == 0
    assert ("get_incident", INCIDENT_ID) in by_id.asked

    def usage_error(*arguments: str, stdin: str = "") -> str:
        capsys.readouterr()
        with pytest.raises(SystemExit) as exit_info:
            verify.main(list(arguments), stdin=io.StringIO(stdin), sources=FakeSources())
        assert exit_info.value.code == 2
        return capsys.readouterr().err

    permanent, lab = write_outputs(tmp_path)
    assert "the settings lack rancher_cluster_name" in usage_error("--settings", str(permanent))
    assert "only one --settings can be read from stdin" in usage_error(
        "--settings", "-", "--settings", "-"
    )
    assert "could not be read as JSON" in usage_error("--settings", "-", stdin="not json")
    assert "are not a JSON object" in usage_error("--settings", "-", stdin="[]")
    for change, message in (
        ({"gateway_url": "http://x"}, "gateway_url is not an https URL"),
        ({"agent_principal_id": 7}, "agent_principal_id are not text"),
    ):
        changed, _ = write_outputs(tmp_path, **change)
        assert message in usage_error("--settings", str(changed), "--settings", str(lab))
    permanent, lab = write_outputs(tmp_path)
    both = ("--settings", str(permanent), "--settings", str(lab))
    assert "must be more than 0" in usage_error(*both, "--wait-minutes", "0")
    assert "give the instant in UTC" in usage_error(*both, "--since", "2026-12-09T10:00:00")
    assert "not an ISO 8601 instant" in usage_error(*both, "--since", "yesterday")
    stdin_code = verify.main(
        ["--settings", "-", "--settings", str(lab), "--since", SINCE],
        clock=FakeTime().clock(),
        sources=FakeSources(),
        out=io.StringIO(),
        stdin=io.StringIO(json.dumps(PERMANENT_OUTPUT)),
    )
    assert stdin_code == 0


class UnreadableContainer(FakeSources):
    def find_incident(self, service: str, since: datetime) -> Any:
        raise verify.VerifyError("the incident container could not be read: HTTP 403")


class UnreadableTraces(FakeSources):
    def span_names(self, incident_id: str, since: datetime) -> list[str]:
        raise verify.VerifyError("Log Analytics refused the query with HTTP 403")


@pytest.mark.parametrize(
    ("incidents", "step_3", "step_4"),
    [
        (
            [build_incident(record_after=75.0, start_after=130.0)],
            f"FAIL: incident {INCIDENT_ID} was recorded 75.0 s after the alert fired (limit 60 s).",
            "FAIL: the session started 130.0 s after the alert fired (limit 120 s).",
        ),
        (
            [build_incident(suspect=True)],
            "FAIL: the alert's start time is suspect (BR1.7), so no latency.",
            "FAIL: the alert's start time is suspect (BR1.7), so no latency.",
        ),
        (
            [build_incident(start_after=None, status="escalated")],
            f"PASS: incident {INCIDENT_ID} was recorded 7.2 s after the alert fired (limit 60 s).",
            "FAIL: the session never started.",
        ),
        (
            [None],
            "FAIL: no payment incident was recorded since 2026-12-09T10:29:00.000Z.",
            "FAIL: no payment incident was recorded since 2026-12-09T10:29:00.000Z.",
        ),
        (
            "unreadable",
            None,
            None,
        ),
    ],
)
def test_req_120_a_late_unmeasurable_or_missing_incident_fails_steps_3_and_4(
    fake_time: FakeTime,
    tmp_path: Path,
    incidents: Any,
    step_3: str | None,
    step_4: str | None,
) -> None:
    """REQ-120.1, REQ-120.2, REQ-034: 60 s to the record, 120 s to the session, from the alert.

    A start time the intake marked suspect cannot be measured; a session that never
    started fails step 4. With no incident at all, or a container it cannot read,
    steps 3 to 6 fail with the reason, after waiting the whole limit, and step 7
    still runs.
    """
    sources: FakeSources = (
        UnreadableContainer() if incidents == "unreadable" else FakeSources(incidents=incidents)
    )

    code, lines = run(sources, fake_time, tmp_path, "--wait-minutes", "1")

    assert code == 1
    if step_3 is None:
        assert step(lines, "Steps 3 to 6") == (
            "Steps 3 to 6 FAIL: the incident container could not be read: HTTP 403."
        )
        assert lines[-1] == "Result: FAIL, 2 of 3 steps passed."
        return
    assert step(lines, "Step 3 (AC2.6.1)") == f"Step 3 (AC2.6.1) {step_3}"
    assert step(lines, "Step 4 (AC3.1.1)") == f"Step 4 (AC3.1.1) {step_4}"
    assert step(lines, "Step 7 (AC3.1.3)").startswith("Step 7 (AC3.1.3) PASS")
    if incidents == [None]:
        assert sum(fake_time.sleeps) >= 60.0


@pytest.mark.parametrize(
    ("incident", "spans", "step_5", "step_6"),
    [
        (
            build_incident(reason="read_failed", ended="read_failed", read_ok=False),
            [],
            "FAIL: the read failed: unreachable; no span carries the incident ID.",
            "FAIL: its escalation reason is read_failed; its session ended read_failed.",
        ),
        (
            build_incident(calls=(("k8s_read", "allowed"), ("k8s_read", "denied")), pods=0),
            [verify.TOOL_SPAN, verify.TOOL_SPAN, verify.SESSION_SPAN, verify.SESSION_SPAN],
            "FAIL: the session recorded 2 tool calls, 1 of them allowed k8s_read calls, where "
            "one is expected; the read listed no pod; the trace has 2 tool_call k8s_read "
            "spans, not one; the trace has 2 skeleton_session spans, not one; the trace has "
            "no model call.",
            "PASS: escalated with skeleton_read_done after a read_ok session.",
        ),
        (
            build_incident(status="investigating", reason=None, ended=None),
            [verify.SESSION_SPAN, "chat claude-haiku-5-5"],
            "FAIL: the session recorded 0 tool calls, 0 of them allowed k8s_read calls, where "
            "one is expected; the incident has no ReadCheck; the trace has 0 tool_call "
            "k8s_read spans, not one.",
            "FAIL: the incident is investigating, not escalated; its escalation reason is None; "
            "its session ended None.",
        ),
        (
            "unreadable",
            [],
            "FAIL: Log Analytics refused the query with HTTP 403.",
            "PASS: escalated with skeleton_read_done after a read_ok session.",
        ),
    ],
)
def test_req_104_a_failed_read_or_an_incomplete_trace_fails_steps_5_and_6(
    fake_time: FakeTime,
    tmp_path: Path,
    incident: Any,
    spans: list[str],
    step_5: str,
    step_6: str,
) -> None:
    """REQ-104, REQ-050, BR5.6, BR5.7: the read, its trace and the end are each evidence.

    A failed read, an extra or denied call, a listing with no pod, a trace with no
    span, with two tool or session spans or with no model call, and an incident
    still investigating when the wait ends all fail, each named in the step's
    line. Traces that cannot be read fail step 5 alone.
    """
    sources = (
        UnreadableTraces()
        if incident == "unreadable"
        else FakeSources(incidents=[incident], spans=[spans])
    )

    code, lines = run(sources, fake_time, tmp_path, "--wait-minutes", "1")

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
            {
                "answers": {
                    f"get clusters.management.cattle.io c-other{IN_LOCAL}": True,
                    f"get clusters.management.cattle.io for the lab cluster{IN_LOCAL}": False,
                }
            },
            "1 access reviews answered yes where no is expected: "
            f"get clusters.management.cattle.io c-other{IN_LOCAL}; "
            "1 access reviews answered no where yes is expected: "
            f"get clusters.management.cattle.io for the lab cluster{IN_LOCAL}",
        ),
        ({"answers": [False] * 16}, "16 answers came back for 36 access reviews"),
        (
            {"answers": verify.VerifyError("Rancher refused the access review x with HTTP 401")},
            "the access reviews could not run: Rancher refused the access review x with HTTP 401",
        ),
        (
            {"tools": ("k8s_read", "k8s_patch")},
            "the gateway's catalogue holds k8s_read, k8s_patch, not k8s_read alone",
        ),
        ({"tools": ()}, "the gateway's catalogue holds no tool, not k8s_read alone"),
        (
            {"tools": verify.VerifyError("Azure Resource Manager refused it with HTTP 403")},
            "the gateway's catalogue could not be read: Azure Resource Manager refused it",
        ),
        (
            {"unlisted": verify.GatewayAnswer(401)},
            "the gateway answered k8s_patch with HTTP 401, not not_in_catalogue",
        ),
        (
            {"unlisted": verify.GatewayAnswer(403, "kill_switch")},
            "the gateway answered k8s_patch with HTTP 403 (kill_switch), not not_in_catalogue",
        ),
        (
            {"unlisted": verify.GatewayAnswer(200)},
            "the gateway answered k8s_patch with HTTP 200, not not_in_catalogue",
        ),
        ({"denials": [0]}, "the gateway's decision records hold no entry for the refusal"),
    ],
)
def test_req_102_a_yes_a_wider_catalogue_or_an_unrecorded_refusal_fails_step_7(
    sources: FakeSources, fake_time: FakeTime, tmp_path: Path, change: dict[str, Any], expected: str
) -> None:
    """REQ-102, REQ-110, REQ-050.1, BR7.1, BR7.2, BR9.3: a yes, a wider catalogue, a call let in.

    So does a grant in Rancher's own cluster widened to another record or narrowed
    below the read server's lookup (ADR-0008), an access review Rancher would not
    answer, a refusal for any reason but the catalogue (the kill switch, or the
    token check placed first), and a refusal with no decision record.
    """
    for name, value in change.items():
        setattr(sources, name, value)

    code, lines = run(sources, fake_time, tmp_path)

    assert code == 1
    line = step(lines, "Step 7 (AC3.1.3)")
    assert line.startswith("Step 7 (AC3.1.3) FAIL: ")
    assert expected in line
    assert lines[-1] == "Result: FAIL, 5 of 6 steps passed."


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        ({"direct_status": 200}, "the read server answered a call without a token with HTTP 200"),
        ({"direct_status": 403}, "the read server answered a call without a token with HTTP 403"),
        (
            {"admission": verify.Admission(False, "Return401", (GATEWAY_OID,))},
            "the read server's authentication is off or lets anonymous calls through",
        ),
        (
            {"admission": verify.Admission(True, "AllowAnonymous", (GATEWAY_OID,))},
            "the read server's authentication is off or lets anonymous calls through",
        ),
        (
            {"admission": verify.Admission(True, "Return401", (GATEWAY_OID, AGENT_OID))},
            "the read server's authentication admits the agent's identity",
        ),
        (
            {"admission": verify.Admission(True, "Return401", (GATEWAY_OID, OTHER_OID))},
            "the read server's authentication admits 2 identities, not the gateway's alone",
        ),
        (
            {"admission": verify.Admission(True, "Return401", ())},
            "the read server's authentication admits 0 identities, not the gateway's alone",
        ),
        (
            {"vault_roles": 1},
            "the agent's identity holds 1 role assignments at, above or below the Key Vault",
        ),
        (
            {"vault_roles": verify.VerifyError("the agent's identity is not known yet")},
            "the agent's identity is not known yet",
        ),
    ],
)
def test_req_109_a_way_around_the_gateway_fails_the_direct_call_check(
    sources: FakeSources, fake_time: FakeTime, tmp_path: Path, change: dict[str, Any], expected: str
) -> None:
    """REQ-109, REQ-103, REQ-102, BR9.2, S16: the agent reaches a tool only through the gateway.

    The read server must answer 401 to a call without a token, admit the gateway's
    identity alone (never the agent's, never anyone else's), and the agent must
    hold no role on the Key Vault that keeps the Rancher token. Each way around
    fails the check with what was found, and the other steps still pass.
    """
    for name, value in change.items():
        setattr(sources, name, value)

    code, lines = run(sources, fake_time, tmp_path)

    assert code == 1
    line = step(lines, "Step 7 (S16, BR9.2)")
    assert line.startswith("Step 7 (S16, BR9.2) FAIL: ")
    assert expected in line
    assert step(lines, "Step 7 (AC3.1.3)").startswith("Step 7 (AC3.1.3) PASS")
    for value in PRIVATE_VALUES:
        assert value not in "\n".join(lines)


# --- The Azure adapter ---------------------------------------------------------------


class FakeContainer:
    """An in-memory incident container that answers the verification's two queries."""

    def __init__(self, documents: list[dict[str, Any]], *, fail: bool = False) -> None:
        self.documents = documents
        self.fail = fail
        self.queries: list[tuple[str, dict[str, object], dict[str, Any]]] = []

    def read_item(self, item: str, partition_key: str) -> Mapping[str, Any]:
        raise AssertionError("the verification queries; it never reads by key")

    def query_items(
        self, query: str, *, parameters: list[dict[str, object]], **options: Any
    ) -> Any:
        values = {str(parameter["name"]): parameter["value"] for parameter in parameters}
        self.queries.append((query, values, options))
        if self.fail:
            raise ConnectionError("no route")
        found = [
            document
            for document in self.documents
            if document["item_type"] == values["@item_type"]
            and (
                document["id"] == values["@id"]
                if "@id" in values
                else document["service"] == values["@service"]
                and document["created_at"] >= values["@since"]
            )
        ]
        return iter(found)


class FakeSecret:
    def __init__(self, value: str | None) -> None:
        self.value = value


class FakeVault:
    def __init__(self, value: str | None = AGENT_TOKEN, *, fail: bool = False) -> None:
        self.value = value
        self.fail = fail
        self.read: list[str] = []

    def get_secret(self, name: str) -> FakeSecret:
        self.read.append(name)
        if self.fail:
            raise PermissionError("Forbidden")
        return FakeSecret(self.value)


def stored(**changes: Any) -> dict[str, Any]:
    """An incident as the container holds it: the ledger's and Cosmos DB's own fields added."""
    document = json.loads(json.dumps(incident_document(**changes), default=_instant))
    document.update(
        {"id": document["incident_id"], "item_type": "incident", "_etag": '"0"', "_ts": 1}
    )
    return document


def _instant(value: datetime) -> str:
    return value.isoformat(timespec="milliseconds").replace("+00:00", "Z")


Route = Callable[[httpx.Request], httpx.Response]
OLDER = "01KA0000000000000000000001"
YESTERDAY = BASE - timedelta(days=1)


class Azure:
    """One mock transport for Log Analytics, Resource Manager, Rancher, the gateway and LC19."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.denials = [0, 1]
        self.overrides: dict[str, Route] = {}

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        host = request.url.host
        path = request.url.path
        for key, route in self.overrides.items():
            if key in f"{host}{path}":
                return route(request)
        if host == "api.loganalytics.io":
            return self._log_analytics(request)
        if host == "management.azure.com":
            return self._arm(request)
        if host == "rancher.lab.example.test":
            return self._rancher(request)
        if host == "apim-sre-lab-test.azure-api.net":
            return httpx.Response(403, json={"decision": "denied", "reason": "not_in_catalogue"})
        if host == "ca-read-server.test.eastus2.azurecontainerapps.io":
            return httpx.Response(401)
        raise AssertionError(f"unexpected request to {host}")

    def _log_analytics(self, request: httpx.Request) -> httpx.Response:
        assert request.url.path == f"/v1/workspaces/{WORKSPACE}/query"
        query = json.loads(request.content)["query"]
        if query.startswith("AppTraces"):
            count = self.denials.pop(0) if len(self.denials) > 1 else self.denials[0]
            return httpx.Response(200, json={"tables": [{"rows": [[count]]}]})
        names = ["POST /responses", verify.SESSION_SPAN, "chat claude-haiku-5-5", verify.TOOL_SPAN]
        return httpx.Response(200, json={"tables": [{"rows": [[name] for name in names]}]})

    def _arm(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/namedValues/tool-catalogue"):
            return httpx.Response(200, json={"properties": {"value": "k8s_read"}})
        if path.endswith("/authConfigs/current"):
            return httpx.Response(
                200,
                json={
                    "properties": {
                        "platform": {"enabled": True},
                        "globalValidation": {"unauthenticatedClientAction": "Return401"},
                        "identityProviders": {
                            "azureActiveDirectory": {
                                "enabled": True,
                                "validation": {
                                    "defaultAuthorizationPolicy": {
                                        "allowedPrincipals": {"identities": [GATEWAY_OID]}
                                    }
                                },
                            }
                        },
                    }
                },
            )
        if path.endswith("/roleAssignments"):
            return httpx.Response(200, json={"value": []})
        return httpx.Response(404)

    def _rancher(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v3/clusters":
            return httpx.Response(
                200,
                json={"data": [{"id": LAB_CLUSTER_ID, "name": "aks-sre-lab"}, {"id": "x"}]},
            )
        body = json.loads(request.content)
        attributes = body["spec"]["resourceAttributes"]
        allowed = (
            request.url.path.startswith("/k8s/clusters/local/")
            and attributes["verb"] == "get"
            and attributes["resource"] == "clusters"
            and attributes.get("name") == LAB_CLUSTER_ID
        )
        return httpx.Response(201, json={"status": {"allowed": allowed}})


def answer(response: httpx.Response | int) -> Route:
    """A route that always gives this answer."""

    def route(_request: httpx.Request) -> httpx.Response:
        return response if isinstance(response, httpx.Response) else httpx.Response(response)

    return route


def fail_with(error: Exception) -> Route:
    """A route whose request never gets an answer."""

    def route(_request: httpx.Request) -> httpx.Response:
        raise error

    return route


def reviews(sources: verify.AzureSources) -> object:
    return sources.answer_access_reviews(verify.access_reviews("otel-demo"))


def find(sources: verify.AzureSources) -> object:
    return sources.find_incident("payment", BASE)


def spans(sources: verify.AzureSources) -> object:
    return sources.span_names(INCIDENT_ID, BASE)


BROKEN = FakeContainer([], fail=True)
FAILED_READS: list[tuple[Callable[[verify.AzureSources], object], str, dict[str, Any]]] = [
    (find, "container could not be read: ConnectionError", {"container": BROKEN}),
    (lambda s: s.get_incident(INCIDENT_ID), "container could not be read", {"container": BROKEN}),
    (find, "does not match contract C3", {"container": FakeContainer([stored(status="lost")])}),
    (spans, "refused the query with HTTP 403", {"routes": {"api.loganalytics.io": answer(403)}}),
    (
        spans,
        "answered something unreadable",
        {"routes": {"api.loganalytics.io": answer(httpx.Response(200, json={"tables": "x"}))}},
    ),
    (
        spans,
        "answered something unreadable",
        {
            "routes": {
                "api.loganalytics.io": answer(httpx.Response(200, json={"tables": [{"rows": "x"}]}))
            }
        },
    ),
    (
        spans,
        "Log Analytics did not answer",
        {"routes": {"api.loganalytics.io": fail_with(httpx.ConnectError("x"))}},
    ),
    (
        lambda s: s.span_names('x" or true', BASE),
        "characters an incident ID never has",
        {},
    ),
    (
        lambda s: s.catalogue(),
        "refused a read of the named value with HTTP 404",
        {"routes": {"tool-catalogue": answer(404)}},
    ),
    (
        lambda s: s.catalogue(),
        "holds no value",
        {"routes": {"tool-catalogue": answer(httpx.Response(200, json={"properties": {}}))}},
    ),
    (
        lambda s: s.catalogue(),
        "answered the named value unreadably",
        {"routes": {"tool-catalogue": answer(httpx.Response(200, text="<"))}},
    ),
    (
        lambda s: s.catalogue(),
        "Resource Manager did not answer: ConnectError",
        {"routes": {"management.azure.com": fail_with(httpx.ConnectError("x"))}},
    ),
    (
        lambda s: s.read_server_admission(),
        "authentication settings are unreadable",
        {"routes": {"authConfigs": answer(httpx.Response(200, json={"name": "current"}))}},
    ),
    (
        lambda s: s.agent_vault_roles(),
        "role assignments are unreadable",
        {"routes": {"roleAssignments": answer(httpx.Response(200, json={"value": None}))}},
    ),
    (lambda s: s.agent_vault_roles(), "not known yet", {"outputs": {"agent_principal_id": ""}}),
    (
        lambda s: s.direct_call_status(),
        "read server did not answer: ReadTimeout",
        {"routes": {"ca-read-server": fail_with(httpx.ReadTimeout("x"))}},
    ),
    (
        lambda s: s.call_unlisted_tool("verify-x"),
        "gateway did not answer: ConnectError",
        {"routes": {"azure-api.net": fail_with(httpx.ConnectError("x"))}},
    ),
    (reviews, "could not be read: PermissionError", {"vault": FakeVault(fail=True)}),
    (reviews, "holds no token", {"vault": FakeVault("")}),
    (
        reviews,
        "shows the agent 0 clusters named aks-sre-lab",
        {"routes": {"/v3/clusters": answer(httpx.Response(200, json={"data": []}))}},
    ),
    (
        reviews,
        "cluster list came back unreadable",
        {"routes": {"/v3/clusters": answer(httpx.Response(200, text="<"))}},
    ),
    (
        reviews,
        "lookup of the cluster aks-sre-lab with HTTP 401",
        {"routes": {"/v3/clusters": answer(401)}},
    ),
    (
        reviews,
        "Rancher did not answer: ConnectError",
        {"routes": {"/v3/clusters": fail_with(httpx.ConnectError("x"))}},
    ),
    (
        reviews,
        "access review delete pods in otel-demo with HTTP 401$",
        {"routes": {"selfsubjectaccessreviews": answer(401)}},
    ),
    (
        reviews,
        "access review get clusters.management.cattle.io local, in Rancher's own cluster "
        "with HTTP 403$",
        {"routes": {"/k8s/clusters/local/": answer(403)}},
    ),
    (
        reviews,
        "came back unreadable",
        {"routes": {"selfsubjectaccessreviews": answer(httpx.Response(201, text="<"))}},
    ),
    (
        reviews,
        "came back without an answer",
        {"routes": {"selfsubjectaccessreviews": answer(httpx.Response(201, json={"status": {}}))}},
    ),
    (
        reviews,
        "Rancher did not answer: ReadTimeout",
        {"routes": {"selfsubjectaccessreviews": fail_with(httpx.ReadTimeout("x"))}},
    ),
]
"""Each read that can fail, how it is made to fail, and what the VerifyError says."""


def adapter(
    azure: Azure,
    *,
    container: FakeContainer | None = None,
    vault: FakeVault | None = None,
    console: verify.Console | None = None,
    **settings: Any,
) -> verify.AzureSources:
    scopes: list[str] = []

    def token_for(scope: str) -> str:
        scopes.append(scope)
        return f"token-for-{scope}"

    return verify.AzureSources(
        verify.Settings(
            since=BASE - timedelta(minutes=1),
            azure=azure_settings(**settings.pop("outputs", {})),
            **settings,
        ),
        console or verify.Console(io.StringIO()),
        container=container or FakeContainer([stored(), stored(incident_id=OLDER, base=YESTERDAY)]),
        secrets=vault or FakeVault(),
        token_for=token_for,
        transport=httpx.MockTransport(azure.handle),
    )


def test_req_104_azure_sources_read_the_evidence_and_never_print_a_secret(
    fake_time: FakeTime, tmp_path: Path
) -> None:
    """REQ-104, REQ-110, REQ-103, REQ-050, BR7.3, BR7.4: the Azure adapter, and what it reveals.

    It reads the incident from Cosmos DB, the spans and the gateway's decision
    records from Log Analytics by ID, the catalogue, the read server's
    authentication and the agent's roles from Resource Manager, each with your
    token for that service. It asks Rancher with the agent's token from Key
    Vault, finds the lab cluster by name, sends the gateway probe without a
    token and the read server call without one. The verification passes on it,
    and no line holds the token, the domain, a subscription or an object ID.
    Each read that fails becomes a VerifyError that says which, with nothing
    private in it.
    """
    azure = Azure()
    out = io.StringIO()
    console = verify.Console(out)
    sources = adapter(azure, console=console)
    permanent, lab = write_outputs(tmp_path)

    code = verify.main(
        ["--settings", str(permanent), "--settings", str(lab), "--since", SINCE],
        clock=fake_time.clock(),
        sources=sources,
        out=out,
    )

    printed = out.getvalue()
    assert code == 0, printed
    assert printed.splitlines()[-7:] == [
        *GOOD_LINES[:2],
        "Step 5 (AC3.1.2) PASS: one allowed k8s_read call listed 3 pods in otel-demo; the trace "
        "has 4 spans with the incident ID: one tool_call k8s_read, 1 model calls and the session.",
        *GOOD_LINES[3:],
    ]
    for value in (*PRIVATE_VALUES, AGENT_TOKEN):
        assert value not in printed
    console.say(f"{AGENT_TOKEN} at {LAB_OUTPUT['read_server_resource_id']}")
    assert out.getvalue().splitlines()[-1] == "[redacted] at [redacted]"

    queries = [
        json.loads(r.content)["query"] for r in azure.requests if r.url.host.startswith("api.")
    ]
    assert queries[0] == (
        "union AppDependencies, AppRequests | where TimeGenerated >= "
        'datetime(2026-12-09T10:29:00.000Z) | where tostring(Properties["incident_id"]) == '
        f'"{INCIDENT_ID}" | project Name'
    )
    probe_query = queries[-1]
    assert probe_query.startswith("AppTraces | where TimeGenerated >= datetime(")
    assert '"denied"' in probe_query
    assert '"not_in_catalogue"' in probe_query
    (probe,) = [r for r in azure.requests if r.url.host == "apim-sre-lab-test.azure-api.net"]
    assert "authorization" not in probe.headers
    assert probe.headers["x-sre-incident-id"].startswith("verify-")
    assert probe.headers["x-sre-incident-id"] in probe_query
    assert json.loads(probe.content)["params"] == {"name": "k8s_patch", "arguments": {}}
    (direct,) = [r for r in azure.requests if r.url.host.startswith("ca-read-server")]
    assert "authorization" not in direct.headers
    assert json.loads(direct.content)["method"] == "tools/list"
    rancher = [r for r in azure.requests if r.url.host == "rancher.lab.example.test"]
    assert len(rancher) == 37
    assert {r.headers["authorization"] for r in rancher} == {f"Bearer {AGENT_TOKEN}"}
    assert parse_qs(rancher[0].url.query.decode()) == {"name": ["aks-sre-lab"]}
    assert rancher[1].url.path.startswith(f"/k8s/clusters/{LAB_CLUSTER_ID}/")
    arm = {
        r.url.path.rsplit("/", 1)[-1]: r
        for r in azure.requests
        if r.url.host == "management.azure.com"
    }
    assert arm["roleAssignments"].url.params["$filter"] == f"principalId eq '{AGENT_OID}'"
    assert arm["roleAssignments"].url.params["api-version"] == "2022-04-01"
    assert arm["current"].url.params["api-version"] == "2024-03-01"
    assert arm["tool-catalogue"].url.params["api-version"] == "2024-05-01"
    assert {r.headers["authorization"] for r in arm.values()} == {
        "Bearer token-for-https://management.azure.com/.default"
    }

    container = FakeContainer([stored()])
    by_id = adapter(Azure(), container=container)
    assert by_id.get_incident(INCIDENT_ID) is not None
    assert by_id.get_incident("01KA0000000000000000000009") is None
    assert container.queries[0][2] == {"enable_cross_partition_query": True}
    pinned = adapter(Azure(), rancher_cluster_id="c-m-pinned")
    pinned.answer_access_reviews(verify.access_reviews("otel-demo")[:1])

    for call, message, case in FAILED_READS:
        options = dict(case)
        azure = Azure()
        azure.overrides.update(options.pop("routes", {}))
        with pytest.raises(verify.VerifyError, match=message) as error:
            call(adapter(azure, **options))
        for value in (*PRIVATE_VALUES, AGENT_TOKEN):
            assert value not in str(error.value)

    odd = Azure()
    odd.overrides["azure-api.net"] = answer(httpx.Response(502, text="Bad Gateway"))
    sources = adapter(odd)
    assert sources.call_unlisted_tool("verify-x") == verify.GatewayAnswer(502, None)
    odd.overrides["api.loganalytics.io"] = answer(
        httpx.Response(200, json={"tables": [{"rows": [["many"]]}]})
    )
    assert sources.gateway_denials("verify-x", BASE) == 0
    odd.overrides["api.loganalytics.io"] = answer(httpx.Response(200, json={"tables": []}))
    assert sources.span_names(INCIDENT_ID, BASE) == []
    odd.overrides["authConfigs"] = answer(
        httpx.Response(
            200,
            json={
                "properties": {
                    "platform": {"enabled": True},
                    "globalValidation": {"unauthenticatedClientAction": "Return401"},
                    "identityProviders": {"azureActiveDirectory": {"enabled": False}},
                }
            },
        )
    )
    assert sources.read_server_admission() == verify.Admission(False, "Return401", ())
