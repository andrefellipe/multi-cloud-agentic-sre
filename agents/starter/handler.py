"""Lambda entry point of the session starter (LC5): ``agents.starter.handler.handler``.

The starter, its ledger and their AWS clients are built once per execution
environment, at the first invocation, and reused by the next ones (PD-3). A
setting missing from the environment fails the invocation with an error naming
it: the queue then retries the batch, and redrives it to the dead-letter queue
after its third receive, so no start is lost (BR4.5).

Environment: ``INCIDENT_TABLE_NAME``, ``AGENT_RUNTIME_ARN``, and optionally the
``SRE_*`` settings of :class:`agents.contracts.settings.SkeletonSettings`.
"""

from __future__ import annotations

import functools
import os
from collections.abc import Mapping
from typing import Any

import boto3

from agents.aws import LEDGER_CLIENT_CONFIG, RUNTIME_START_CLIENT_CONFIG
from agents.ledger.ledger import IncidentLedger
from agents.starter.starter import SessionStarter, StarterSettings
from agents.telemetry import Telemetry


def build_starter(
    environ: Mapping[str, str], session: boto3.Session | None = None
) -> SessionStarter:
    """Wire the starter to the incident table and the agent runtime, with RD-3's timeouts."""
    settings = StarterSettings.from_environ(environ)
    session = session or boto3.Session()
    ledger = IncidentLedger(
        session.client("dynamodb", config=LEDGER_CLIENT_CONFIG),
        settings.incident_table_name,
        settings.skeleton,
        metrics=Telemetry("ledger"),
    )
    runtime = session.client("bedrock-agentcore", config=RUNTIME_START_CLIENT_CONFIG)
    return SessionStarter(settings, ledger, runtime, telemetry=Telemetry("starter"))


@functools.cache
def _starter() -> SessionStarter:
    return build_starter(os.environ)


def handler(event: dict[str, Any], context: object) -> dict[str, list[dict[str, str]]]:
    """Start the sessions of one batch from the session-start queue (W2)."""
    return _starter().handle(event)
