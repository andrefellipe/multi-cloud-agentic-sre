"""The agent runtime's application (LC6, PD-2): AgentCore Runtime sends each session start here.

:func:`build_session` wires the session from the runtime's environment
(:mod:`agents.session.settings`):

- the ledger, on the incident table, the only code that writes it (ADR-002);
- the investigator, with the Bedrock model named in configuration (BR5.9), each
  call limited to 20 seconds with no retry of its own (PD-5), and the Gateway
  client, signed with the runtime's own role (SD-3);
- the lab cluster's Rancher ID, read from its SSM parameter at each session, since
  each lab rebuild registers the cluster again under a new ID;
- the metrics, written with PutMetricData (:mod:`agents.session.metrics`).

The app answers ``/invocations`` with :meth:`SkeletonSession.accept`, and runs the
read in a thread. While a read runs, ``/ping`` answers HealthyBusy, which keeps
AgentCore from stopping the session until its end write is done (PD-2).
"""

from __future__ import annotations

import functools
import os
import threading
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any, Final

import boto3
from bedrock_agentcore.runtime import BedrockAgentCoreApp, RequestContext
from botocore.exceptions import BotoCoreError, ClientError
from strands.models import BedrockModel, Model

from agents.aws import LEDGER_CLIENT_CONFIG, MODEL_CLIENT_CONFIG, READ_CLIENT_CONFIG
from agents.investigator.gateway import GatewayClient, SigV4Auth, session_credentials
from agents.investigator.k8s_read import K8sRead
from agents.investigator.skeleton import SkeletonInvestigator
from agents.ledger.dynamodb import DynamoLedgerStore
from agents.ledger.ledger import IncidentLedger
from agents.session.metrics import CloudWatchMetrics
from agents.session.session import Background, SkeletonSession
from agents.session.settings import CLUSTER_ID_UNSET, SessionSettings
from agents.telemetry import Telemetry

if TYPE_CHECKING:
    from mypy_boto3_ssm.client import SSMClient

MAX_TOKENS: Final = 512
"""The skeleton's model only picks one tool call; a short answer is all it needs."""

PORT: Final = 8080

app = BedrockAgentCoreApp()


class ClusterIdUnavailableError(RuntimeError):
    """The lab cluster's Rancher ID is not in its SSM parameter yet."""


def read_cluster_id(ssm: SSMClient, parameter: str) -> str:
    """The lab cluster's Rancher ID, which configure_rancher.py writes on each rebuild."""
    try:
        value = ssm.get_parameter(Name=parameter)["Parameter"].get("Value", "").strip()
    except (ClientError, BotoCoreError) as error:
        raise ClusterIdUnavailableError(f"{parameter} could not be read") from error
    if not value or value == CLUSTER_ID_UNSET:
        raise ClusterIdUnavailableError(f"{parameter} holds no cluster ID yet")
    return value


def skeleton_model(settings: SessionSettings, aws: boto3.Session) -> BedrockModel:
    """BR5.9, PD-5: the model named in configuration, each call limited to 20 seconds."""
    return BedrockModel(
        boto_session=aws,
        boto_client_config=MODEL_CLIENT_CONFIG,
        model_id=settings.model_id,
        max_tokens=MAX_TOKENS,
        temperature=0.0,
    )


def build_session(
    environ: Mapping[str, str],
    *,
    background: Background,
    session: boto3.Session | None = None,
) -> SkeletonSession:
    """Wire the skeleton session from the runtime's environment."""
    settings = SessionSettings.from_environ(environ)
    aws = session or boto3.Session(region_name=settings.region)
    cloudwatch = aws.client("cloudwatch", config=READ_CLIENT_CONFIG)
    ssm = aws.client("ssm", config=READ_CLIENT_CONFIG)
    ledger = IncidentLedger(
        DynamoLedgerStore(
            aws.client("dynamodb", config=LEDGER_CLIENT_CONFIG), settings.incident_table_name
        ),
        settings.skeleton,
        metrics=CloudWatchMetrics(cloudwatch, "ledger"),
    )
    gateway = GatewayClient(
        settings.gateway_url, SigV4Auth(session_credentials(aws), settings.region)
    )

    def model() -> Model:
        return skeleton_model(settings, aws)

    def read() -> K8sRead:
        return K8sRead(
            caller=gateway,
            gateway_tool=settings.gateway_tool,
            cluster_id=read_cluster_id(ssm, settings.cluster_id_parameter),
            namespace=settings.skeleton.demo_namespace,
        )

    investigator = SkeletonInvestigator(
        model=model, read=read, step_cap=settings.skeleton.skeleton_step_cap
    )
    return SkeletonSession(
        ledger,
        investigator,
        metrics=CloudWatchMetrics(cloudwatch, "session"),
        background=background,
        telemetry=Telemetry("session"),
    )


def in_background(work: Callable[[], None]) -> None:
    """Run the read in a thread; the app answers HealthyBusy until it ends (PD-2)."""
    task_id = app.add_async_task("skeleton-read")

    def run() -> None:
        try:
            work()
        finally:
            app.complete_async_task(task_id)

    threading.Thread(target=run, name="skeleton-read").start()


@functools.cache
def _session() -> SkeletonSession:
    return build_session(os.environ, background=in_background)


def invoke(payload: dict[str, Any], context: RequestContext) -> dict[str, str]:
    """``/invocations``: one session start from the session starter (C4)."""
    return _session().accept(payload, context.session_id)


app.entrypoint(invoke)


def serve() -> None:
    """Serve the app on the port AgentCore Runtime calls."""
    # AgentCore Runtime reaches the agent through the microVM's network interface,
    # not its loopback, so the server listens on every interface.
    app.run(port=PORT, host="0.0.0.0")  # noqa: S104
