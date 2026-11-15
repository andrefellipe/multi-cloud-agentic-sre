"""Tests of the agent runtime's wiring (plan Step 35): settings, model, metrics, entry point.

AWS is moto. No model is called: the tests read the configuration the session
would call the model with.
"""

import threading
from collections.abc import Callable
from typing import Any

import boto3
import pytest
from bedrock_agentcore.runtime import RequestContext
from botocore.exceptions import ClientError

from agents.contracts.settings import SettingsError
from agents.session import app as runtime_app
from agents.session.metrics import CloudWatchMetrics
from agents.session.session import SkeletonSession
from agents.session.settings import CLUSTER_ID_UNSET, SessionSettings
from agents.telemetry import Telemetry

MODEL_ID = "us.anthropic.claude-haiku-4-5-20251001-v1:0"
CLUSTER_PARAMETER = "/sre-lab/rancher-cluster-id"


def environment(table_name: str, **changes: str) -> dict[str, str]:
    environ = {
        "INCIDENT_TABLE_NAME": table_name,
        "GATEWAY_URL": "https://sre-lab-tools-abc123.gateway.bedrock-agentcore.us-east-1.amazonaws.com/mcp",
        "GATEWAY_TOOL_NAME": "k8s-read___listKubernetesResources",
        "RANCHER_CLUSTER_ID_PARAMETER": CLUSTER_PARAMETER,
        "SKELETON_MODEL_ID": MODEL_ID,
        "AWS_REGION": "us-east-1",
    }
    environ.update(changes)
    return {name: value for name, value in environ.items() if value}


def test_req_106_the_model_is_named_in_configuration_with_a_20_second_limit(
    pipeline: Any,
) -> None:
    """REQ-106, BR5.9, PD-5: the model ID comes from the environment, never from code.

    Switching SKELETON_MODEL_ID switches the model; without it the runtime does not
    start, and the error names the variable. Each model call is limited to 20
    seconds and retried by nobody: the step cap bounds the calls.
    """
    aws = boto3.Session(region_name="us-east-1")
    settings = SessionSettings.from_environ(environment(pipeline.table_name))
    other = SessionSettings.from_environ(
        environment(pipeline.table_name, SKELETON_MODEL_ID="us.example.other-small-model-v1:0")
    )

    model = runtime_app.skeleton_model(settings, aws)
    switched = runtime_app.skeleton_model(other, aws)

    assert model.get_config()["model_id"] == MODEL_ID
    assert switched.get_config()["model_id"] == "us.example.other-small-model-v1:0"
    client_config = model.client.meta.config
    assert (client_config.read_timeout, client_config.retries["total_max_attempts"]) == (20, 1)
    with pytest.raises(SettingsError, match="SKELETON_MODEL_ID"):
        SessionSettings.from_environ(environment(pipeline.table_name, SKELETON_MODEL_ID=""))
    with pytest.raises(SettingsError, match="GATEWAY_URL must be an https URL"):
        SessionSettings.from_environ(
            environment(pipeline.table_name, GATEWAY_URL="http://gateway.test/mcp")
        )
    with pytest.raises(SettingsError, match="AWS_REGION"):
        SessionSettings.from_environ(environment(pipeline.table_name, AWS_REGION=""))
    assert (
        SessionSettings.from_environ(
            environment(pipeline.table_name, AWS_REGION="", AWS_DEFAULT_REGION="us-east-1")
        ).region
        == "us-east-1"
    )


def test_req_050_the_cluster_id_comes_from_its_parameter_and_must_be_set(
    pipeline: Any,
) -> None:
    """REQ-050: the read targets the lab cluster by the Rancher ID configure_rancher.py wrote.

    Until the script has run, the parameter holds "unset", and no read is made.
    """
    ssm = boto3.client("ssm", region_name="us-east-1")

    with pytest.raises(runtime_app.ClusterIdUnavailableError, match="could not be read"):
        runtime_app.read_cluster_id(ssm, CLUSTER_PARAMETER)
    ssm.put_parameter(Name=CLUSTER_PARAMETER, Value=CLUSTER_ID_UNSET, Type="String")
    with pytest.raises(runtime_app.ClusterIdUnavailableError, match="holds no cluster ID yet"):
        runtime_app.read_cluster_id(ssm, CLUSTER_PARAMETER)
    ssm.put_parameter(Name=CLUSTER_PARAMETER, Value="c-m-4x7kq", Type="String", Overwrite=True)
    assert runtime_app.read_cluster_id(ssm, CLUSTER_PARAMETER) == "c-m-4x7kq"


def test_req_034_runtime_entry_point_wires_and_runs_the_session_in_the_background(
    pipeline: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """REQ-034, PD-2: /invocations answers from the session; the read runs in a thread.

    While the read runs, the app counts an active task, so /ping answers
    HealthyBusy and AgentCore keeps the session; once it ends, the task is done.
    """
    built = runtime_app.build_session(
        environment(pipeline.table_name),
        background=lambda work: None,
        session=boto3.Session(region_name="us-east-1"),
    )
    assert isinstance(built, SkeletonSession)

    seen: list[tuple[object, str | None]] = []

    class Answering:
        def accept(self, payload: object, runtime_session: str | None) -> dict[str, str]:
            seen.append((payload, runtime_session))
            return {"status": "ignored", "reason": "incident_not_found"}

    monkeypatch.setattr(runtime_app, "_session", lambda: Answering())
    context = RequestContext(session_id="sre-lab-incident-01JABCDEFGHJKMNPQRSTVWXYZ0")

    assert runtime_app.invoke({"incident_id": "x"}, context)["status"] == "ignored"
    assert seen == [({"incident_id": "x"}, "sre-lab-incident-01JABCDEFGHJKMNPQRSTVWXYZ0")]

    release = threading.Event()
    finished = threading.Event()

    def work() -> None:
        release.wait(5)
        finished.set()

    runtime_app.in_background(work)
    assert runtime_app.app.get_current_ping_status().value == "HealthyBusy"
    release.set()
    assert finished.wait(5)
    for _ in range(50):
        if runtime_app.app.get_async_task_info()["active_count"] == 0:
            break
        threading.Event().wait(0.05)
    assert runtime_app.app.get_current_ping_status().value == "Healthy"


def test_req_140_runtime_metrics_are_written_to_cloudwatch_and_never_fail_a_session(
    aws: None, telemetry: Any
) -> None:
    """REQ-140.4, OD-3: the runtime writes SessionsStarted, SessionsEnded and the latency.

    They land in the pipeline's namespace with the component dimension, and the
    reason where OD-3 lists one. A metric CloudWatch refuses is logged, not raised.
    """
    cloudwatch = boto3.client("cloudwatch", region_name="us-east-1")
    metrics = CloudWatchMetrics(cloudwatch, "session")

    metrics.count("SessionsStarted")
    metrics.count("SessionsEnded", reason="read_ok")
    metrics.seconds("AlertToSessionSeconds", 47.5)

    listed = cloudwatch.list_metrics(Namespace="SreLab/Skeleton")["Metrics"]
    found = {
        (metric["MetricName"], tuple(sorted((d["Name"], d["Value"]) for d in metric["Dimensions"])))
        for metric in listed
    }
    assert found == {
        ("SessionsStarted", (("component", "session"),)),
        ("SessionsEnded", (("component", "session"), ("reason", "read_ok"))),
        ("AlertToSessionSeconds", (("component", "session"),)),
    }

    class Refusing:
        def put_metric_data(self, **_: Any) -> None:
            raise ClientError({"Error": {"Code": "AccessDenied", "Message": "no"}}, "Put")

    refusing: Callable[..., Any] = CloudWatchMetrics
    refusing(Refusing(), "session", telemetry=Telemetry("session")).count("SessionsStarted")
    (line,) = [log for log in telemetry.logs() if log.get("message") == "metric not written"]
    assert (line["error_class"], line["outcome"]) == ("AccessDenied", "dropped")
