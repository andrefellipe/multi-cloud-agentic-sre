"""The intake function app: the alert webhook (LC2a), ``POST /api/alerts``.

The function is anonymous to the Functions host on purpose: there is no function
key (SD-1). The caller is authenticated by the Entra token the webhook checks
(SD-2).

App settings: ``AZURE_CLIENT_ID``, ``SERVICE_BUS_NAMESPACE``, ``ENTRA_TENANT_ID``,
``WEBHOOK_AUDIENCE``, ``ALERT_RULE_ID_PREFIXES``; optional ``ALERTS_QUEUE``
(``alerts``) and ``WEBHOOK_REQUIRED_ROLE``.
"""

from __future__ import annotations

import os

import azure.functions as func

from agents import azure
from agents.functions.runtime import Lazy, answer, flushed, start_telemetry, unavailable
from agents.intake.consumer import DEFAULT_LAB_TOPIC
from agents.intake.webhook import AlertWebhook
from agents.secure_webhook import EntraSigningKeys, GateSettings, SecureWebhookGate
from agents.telemetry import Telemetry

app = func.FunctionApp(http_auth_level=func.AuthLevel.ANONYMOUS)
start_telemetry()


def build_webhook() -> AlertWebhook:
    environ = os.environ
    settings = GateSettings.from_environ(environ)
    client = azure.service_bus(environ, azure.managed_identity(environ))
    queue = environ.get("ALERTS_QUEUE", "").strip() or DEFAULT_LAB_TOPIC
    telemetry = Telemetry("webhook")
    gate = SecureWebhookGate(settings, EntraSigningKeys(settings.keys_url), telemetry=telemetry)
    return AlertWebhook(gate, azure.queue_sender(client, queue), telemetry=telemetry)


webhook = Lazy(build_webhook, "webhook")


@app.route(route="alerts", methods=["POST"])
def alerts(req: func.HttpRequest) -> func.HttpResponse:
    with flushed():
        try:
            component = webhook.get()
        except Exception:  # logged by Lazy; the action group retries on 503
            return unavailable()
        result = component.handle(req.headers.get("Authorization"), req.get_body())
        return answer(result.status_code, result.outcome)
