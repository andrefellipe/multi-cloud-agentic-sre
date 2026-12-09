"""The notifier function app: the notifier (LC9), ``POST /api/notify``.

The operations action group (LC10) calls it as a secure webhook, and the same
gate as the intake's checks the call, with the notifier's own app registration
(SD-2). The function is anonymous to the Functions host: there is no function
key (SD-1).

An admitted call is always answered 200, whether the notice was sent, failed or
was not one this notifier sends: the notifier makes its own three posts (BR6.5),
and an error answer would make the action group repeat them.

App settings: ``AZURE_CLIENT_ID``, ``KEY_VAULT_URL``, ``ENTRA_TENANT_ID``,
``WEBHOOK_AUDIENCE``, ``ALERT_RULE_ID_PREFIXES``, ``DEAD_LETTER_ALERT_RULE``;
optional ``SLACK_WEBHOOK_SECRET_NAME``, ``DEAD_LETTER_QUEUE_LABELS``,
``WEBHOOK_REQUIRED_ROLE`` and the ``SRE_*`` settings.
"""

from __future__ import annotations

import os
from dataclasses import dataclass

import azure.functions as func
import httpx

from agents import azure
from agents.functions.runtime import Lazy, answer, flushed, start_telemetry, unavailable
from agents.notifier.notifier import Notifier, NotifierSettings
from agents.secure_webhook import EntraSigningKeys, GateSettings, SecureWebhookGate
from agents.telemetry import Telemetry

SLACK_TIMEOUT_SECONDS = 5

app = func.FunctionApp(http_auth_level=func.AuthLevel.ANONYMOUS)
start_telemetry()


@dataclass(frozen=True)
class NotifierEndpoint:
    gate: SecureWebhookGate
    notifier: Notifier


def build_endpoint() -> NotifierEndpoint:
    environ = os.environ
    gate_settings = GateSettings.from_environ(environ)
    settings = NotifierSettings.from_environ(environ)
    telemetry = Telemetry("notifier")
    secrets = azure.secret_reader(environ, azure.managed_identity(environ))
    return NotifierEndpoint(
        SecureWebhookGate(
            gate_settings, EntraSigningKeys(gate_settings.keys_url), telemetry=telemetry
        ),
        Notifier(
            settings,
            secrets=secrets,
            http=httpx.Client(timeout=SLACK_TIMEOUT_SECONDS),
            telemetry=telemetry,
        ),
    )


endpoint = Lazy(build_endpoint, "notifier")


@app.route(route="notify", methods=["POST"])
def notify(req: func.HttpRequest) -> func.HttpResponse:
    with flushed():
        try:
            built = endpoint.get()
        except Exception:  # logged by Lazy; the action group retries on 503
            return unavailable()
        body = req.get_body()
        verdict = built.gate.admit(req.headers.get("Authorization"), body)
        if verdict.refusal is not None:
            return answer(verdict.status_code, verdict.refusal.value)
        return answer(200, built.notifier.handle(body))
