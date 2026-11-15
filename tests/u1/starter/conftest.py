"""Fixtures for the session starter's tests (plan Step 33).

The incident table and the queues are moto (tests/u1/conftest.py). The agent
runtime is ``FakeRuntime``: it records each start and answers as AgentCore's
``InvokeAgentRuntime`` does, with the session's JSON in a streaming body, or
refuses as AgentCore does, with a ClientError. Every value here is synthetic.
"""

import io
import json
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import pytest
from botocore.exceptions import ClientError

from agents.ledger.ledger import IncidentLedger
from agents.starter.starter import SessionStarter, StarterSettings
from agents.telemetry import Telemetry

RUNTIME_ARN = "arn:aws:bedrock-agentcore:us-east-1:123456789012:runtime/sre_lab_session-AbCdEf1234"
QUEUE_ARN = "arn:aws:sqs:us-east-1:123456789012:sre-lab-session-starts"

JSON = dict[str, Any]


@dataclass
class FakeRuntime:
    """AgentCore Runtime's data plane, for ``invoke_agent_runtime`` only.

    ``refuse_with`` makes every start fail with that error code; ``answer`` is the
    JSON the session returns when it takes the call.
    """

    answer: JSON = field(default_factory=lambda: {"status": "accepted"})
    refuse_with: str | None = None
    starts: list[JSON] = field(default_factory=list)

    def invoke_agent_runtime(self, **arguments: Any) -> JSON:
        self.starts.append(arguments)
        if self.refuse_with is not None:
            raise ClientError(
                {"Error": {"Code": self.refuse_with, "Message": "refused by the test"}},
                "InvokeAgentRuntime",
            )
        body = io.BytesIO(json.dumps(self.answer).encode("utf-8"))
        return {"response": body, "statusCode": 200, "contentType": "application/json"}

    def payloads(self) -> list[JSON]:
        return [json.loads(start["payload"]) for start in self.starts]


def queue_event(pipeline: Any, queue_url: str | None = None) -> JSON:
    """Receive the queue's messages and wrap them as the event source mapping does.

    The messages stay hidden for 30 seconds, as the session-start queue's
    visibility timeout keeps them while the function runs.
    """
    answer = pipeline.sqs.receive_message(
        QueueUrl=queue_url or pipeline.session_start_queue_url,
        MaxNumberOfMessages=10,
        VisibilityTimeout=30,
        MessageSystemAttributeNames=["ApproximateReceiveCount"],
    )
    records = []
    for message in answer.get("Messages", []):
        records.append(
            {
                "messageId": message["MessageId"],
                "receiptHandle": message["ReceiptHandle"],
                "body": message["Body"],
                "attributes": message.get("Attributes", {}),
                "messageAttributes": {},
                "eventSource": "aws:sqs",
                "eventSourceARN": QUEUE_ARN,
                "awsRegion": "us-east-1",
            }
        )
    return {"Records": records}


@dataclass
class StarterUnderTest:
    starter: SessionStarter
    runtime: FakeRuntime
    ledger: IncidentLedger


@pytest.fixture
def make_starter(pipeline: Any, fake_clock: Any) -> Callable[..., StarterUnderTest]:
    """Build the starter on the moto table, with a fake runtime."""

    def make(runtime: FakeRuntime | None = None) -> StarterUnderTest:
        settings = StarterSettings(
            incident_table_name=pipeline.table_name, agent_runtime_arn=RUNTIME_ARN
        )
        ledger = IncidentLedger(
            pipeline.dynamodb, pipeline.table_name, clock=fake_clock.now, sleep=lambda _: None
        )
        runtime = runtime or FakeRuntime()
        starter = SessionStarter(settings, ledger, runtime, telemetry=Telemetry("starter"))
        return StarterUnderTest(starter, runtime, ledger)

    return make


@pytest.fixture
def receive(pipeline: Any) -> Callable[..., JSON]:
    """Receive a queue's messages as one event of the event source mapping."""

    def receive_event(queue_url: str | None = None) -> JSON:
        return queue_event(pipeline, queue_url)

    return receive_event


@pytest.fixture
def refusing_runtime() -> Callable[[str], FakeRuntime]:
    """A runtime that refuses every start with the given error code."""
    return lambda code: FakeRuntime(refuse_with=code)


@pytest.fixture
def runtime_arn() -> str:
    return RUNTIME_ARN


@pytest.fixture
def enqueue(pipeline: Any) -> Callable[..., None]:
    """Put a session start on a queue as the intake does: its C4 JSON as the body."""

    def put(request: Any, queue_url: str | None = None) -> None:
        pipeline.sqs.send_message(
            QueueUrl=queue_url or pipeline.session_start_queue_url,
            MessageBody=request.model_dump_json(),
        )

    return put
