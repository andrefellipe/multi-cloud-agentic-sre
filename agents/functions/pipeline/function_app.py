"""The pipeline function app: the intake consumer (LC2b) and the recovery sweep (LC20).

- ``consume_alert``: one message of the Service Bus queue named by ``ALERTS_QUEUE``.
  Returning completes the message; an exception abandons it, and Service Bus
  dead-letters it at the queue's maximum delivery count (REQ-140.1).
- ``recovery_sweep``: every 5 minutes. The host starts the next run only after
  the previous one ended, and the app has one instance, so it never overlaps
  itself (SC-1).

App settings: ``AZURE_CLIENT_ID``, ``COSMOS_ENDPOINT``, ``SERVICE_BUS_NAMESPACE``,
``ALERTS_QUEUE``, the trigger's ``ServiceBusConnection__*`` settings; optional
``COSMOS_DATABASE``, ``COSMOS_CONTAINER``, ``SESSION_STARTS_QUEUE``,
``ALERTS_MAX_DELIVERY_COUNT`` and the ``SRE_*`` settings.
"""

from __future__ import annotations

import os
from dataclasses import dataclass

import azure.functions as func

from agents import azure
from agents.functions.runtime import SERVICE_BUS_CONNECTION, Lazy, flushed, start_telemetry
from agents.intake.consumer import ConsumerSettings, IntakeConsumer
from agents.ledger.ledger import IncidentLedger
from agents.sweep.sweep import RecoverySweep
from agents.telemetry import Telemetry

SWEEP_SCHEDULE = "0 */5 * * * *"

app = func.FunctionApp()
start_telemetry()


@dataclass(frozen=True)
class Pipeline:
    consumer: IntakeConsumer
    sweep: RecoverySweep
    alerts_queue: str


def build_pipeline() -> Pipeline:
    environ = os.environ
    settings = ConsumerSettings.from_environ(environ)
    credential = azure.managed_identity(environ)
    ledger = IncidentLedger(
        azure.ledger_store(environ, credential), settings.skeleton, metrics=Telemetry("ledger")
    )
    queue = environ.get("SESSION_STARTS_QUEUE", "").strip() or azure.DEFAULT_SESSION_START_QUEUE
    session_starts = azure.queue_sender(azure.service_bus(environ, credential), queue)
    return Pipeline(
        IntakeConsumer(settings, ledger, session_starts),
        RecoverySweep(ledger, session_starts),
        settings.lab_topic,
    )


pipeline = Lazy(build_pipeline, "intake")


@app.service_bus_queue_trigger(
    arg_name="message", connection=SERVICE_BUS_CONNECTION, queue_name="%ALERTS_QUEUE%"
)
def consume_alert(message: func.ServiceBusMessage) -> None:
    with flushed():
        built = pipeline.get()
        built.consumer.handle(
            message.get_body(), queue=built.alerts_queue, delivery_count=message.delivery_count or 1
        )


@app.timer_trigger(arg_name="timer", schedule=SWEEP_SCHEDULE, run_on_startup=False)
def recovery_sweep(timer: func.TimerRequest) -> None:
    with flushed():
        pipeline.get().sweep.run()
