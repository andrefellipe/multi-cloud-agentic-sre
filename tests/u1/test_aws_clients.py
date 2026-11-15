"""The AWS clients' timeouts and attempts, as botocore applies them (RD-3, PD-5)."""

import boto3
import pytest

from agents import aws


@pytest.mark.parametrize(
    ("config", "service", "read_timeout", "attempts"),
    [
        (aws.LEDGER_CLIENT_CONFIG, "dynamodb", 2, 1),
        (aws.QUEUE_CLIENT_CONFIG, "sqs", 2, 3),
        (aws.READ_CLIENT_CONFIG, "secretsmanager", 2, 3),
        (aws.RUNTIME_START_CLIENT_CONFIG, "bedrock-agentcore", 20, 1),
        (aws.MODEL_CLIENT_CONFIG, "bedrock-runtime", 20, 1),
    ],
)
def test_req_120_clients_try_as_often_as_rd_3_says(
    aws: None, config: object, service: str, read_timeout: int, attempts: int
) -> None:
    """REQ-120.3, REQ-120.4, RD-3: each call's time limit, and its attempts, first try included.

    The ledger makes its own three attempts (C3) and the queue retries a refused
    runtime start (SC-3), so neither SDK client retries; a model call is never
    retried either, since the step cap bounds the calls (PD-5).
    """
    client = boto3.Session(region_name="us-east-1").client(service, config=config)

    applied = client.meta.config
    assert applied.read_timeout == read_timeout
    assert applied.retries == {"mode": "standard", "total_max_attempts": attempts}
