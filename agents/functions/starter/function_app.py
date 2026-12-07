"""The starter function app: the session starter (LC5).

``start_session``: one message of the Service Bus queue named by
``SESSION_STARTS_QUEUE``. Returning completes the message; an exception abandons
it. The host makes an abandoned message available again at once, so the starter
itself waits before it raises (BR4.5): the function's time limit covers one
start (20 s) and that wait (30 s), and the host renews the message's lock
meanwhile.

App settings: ``AZURE_CLIENT_ID``, ``COSMOS_ENDPOINT``, ``SESSION_STARTS_QUEUE``,
the trigger's ``ServiceBusConnection__*`` settings; optional ``COSMOS_DATABASE``,
``COSMOS_CONTAINER``, ``SESSION_START_RETRY_DELAY_SECONDS`` and the ``SRE_*``
settings.
"""

from __future__ import annotations

import os

import azure.functions as func

from agents import azure
from agents.functions.runtime import SERVICE_BUS_CONNECTION, Lazy
from agents.ledger.ledger import IncidentLedger
from agents.starter.hosted_agent import HostedAgentRuntime
from agents.starter.starter import SessionStarter, StarterSettings

app = func.FunctionApp()


def build_starter() -> SessionStarter:
    environ = os.environ
    settings = StarterSettings.from_environ(environ)
    store = azure.ledger_store(environ, azure.managed_identity(environ))
    return SessionStarter(settings, IncidentLedger(store, settings.skeleton), HostedAgentRuntime())


starter = Lazy(build_starter, "starter")


@app.service_bus_queue_trigger(
    arg_name="message", connection=SERVICE_BUS_CONNECTION, queue_name="%SESSION_STARTS_QUEUE%"
)
def start_session(message: func.ServiceBusMessage) -> None:
    starter.get().handle(message.get_body(), delivery_count=message.delivery_count or 1)
