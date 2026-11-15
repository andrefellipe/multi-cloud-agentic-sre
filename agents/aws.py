"""Timeouts and retries of the AWS clients the pipeline creates (RD-3, PD-5).

- Ledger calls (DynamoDB): 2 s, and no retry in the SDK, since the ledger makes
  its own three attempts around each whole write (contract C3, BR6.1).
- Queue sends (SQS): 2 s, with 2 retries.
- Secret, parameter and metric reads, and metric writes: 2 s, with 2 retries.
- Runtime starts (AgentCore Runtime, from the session starter): 20 s, and no retry
  in the SDK: the session-start queue retries a refused start (SC-3, BR4.5).
- Model calls (Bedrock, from the session): 20 s, and no retry in the SDK; the
  session's 3-step cap bounds them (BR5.3, PD-5).

Each limit is botocore's ``total_max_attempts``, which counts the first try.
botocore's ``max_attempts`` counts retries only: ``max_attempts: 1`` would mean
two attempts in all.
"""

from __future__ import annotations

from typing import Final

from botocore.config import Config

QUEUE_SEND_ATTEMPTS: Final = 3

LEDGER_CLIENT_CONFIG: Final = Config(
    connect_timeout=2, read_timeout=2, retries={"total_max_attempts": 1, "mode": "standard"}
)
QUEUE_CLIENT_CONFIG: Final = Config(
    connect_timeout=2,
    read_timeout=2,
    retries={"total_max_attempts": QUEUE_SEND_ATTEMPTS, "mode": "standard"},
)
READ_CLIENT_CONFIG: Final = Config(
    connect_timeout=2, read_timeout=2, retries={"total_max_attempts": 3, "mode": "standard"}
)
RUNTIME_START_CLIENT_CONFIG: Final = Config(
    connect_timeout=2, read_timeout=20, retries={"total_max_attempts": 1, "mode": "standard"}
)
MODEL_CLIENT_CONFIG: Final = Config(
    connect_timeout=5, read_timeout=20, retries={"total_max_attempts": 1, "mode": "standard"}
)
