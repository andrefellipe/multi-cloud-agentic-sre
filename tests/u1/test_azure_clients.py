"""The Azure clients' limits and adapters, and each app's wiring (RD-3, SD-1; plan Step 27).

No client here reaches Azure: the Cosmos DB client, which reads the account when
it is created, is replaced by a recorder, and the other SDK clients connect only
at their first call, which no test makes.
"""

from types import SimpleNamespace
from typing import Any, ClassVar

import pytest
from azure.core.exceptions import ServiceRequestError
from azure.servicebus.exceptions import ServiceBusError

from agents import azure as clients
from agents.contracts.settings import SettingsError
from agents.functions.intake import function_app as intake_app
from agents.functions.notifier import function_app as notifier_app
from agents.functions.pipeline import function_app as pipeline_app
from agents.functions.starter import function_app as starter_app
from agents.intake.consumer import IntakeConsumer
from agents.intake.webhook import AlertWebhook
from agents.ledger.cosmos import CosmosLedgerStore
from agents.notifier.notifier import Notifier
from agents.ports import QueueSendError, SecretReadError
from agents.starter.starter import SessionStarter
from agents.sweep.sweep import RecoverySweep
from tests.u1.fakes import tokens

ENVIRON = {
    "AZURE_CLIENT_ID": "44444444-4444-4444-4444-444444444444",
    "COSMOS_ENDPOINT": "https://cosmos-example.documents.invalid:443/",
    "SERVICE_BUS_NAMESPACE": "sbns-example.servicebus.invalid",
    "KEY_VAULT_URL": "https://kv-example.vault.invalid",
    "ENTRA_TENANT_ID": tokens.TENANT_ID,
    "WEBHOOK_AUDIENCE": tokens.AUDIENCE,
    "ALERT_RULE_ID_PREFIXES": tokens.RULE_PREFIX,
    "DEAD_LETTER_ALERT_RULE": "Dead letters waiting",
    "ALERTS_QUEUE": "alerts",
    "SESSION_STARTS_QUEUE": "session-starts",
}


class RecordingCosmosClient:
    """Stands in for ``CosmosClient``: records how it was created and what was asked of it."""

    created: ClassVar[list["RecordingCosmosClient"]] = []

    def __init__(self, url: str, credential: Any, **options: Any) -> None:
        self.url, self.credential, self.options = url, credential, options
        self.asked: list[str] = []
        RecordingCosmosClient.created.append(self)

    def get_database_client(self, database: str) -> "RecordingCosmosClient":
        self.asked.append(database)
        return self

    def get_container_client(self, container: str) -> "RecordingCosmosClient":
        self.asked.append(container)
        return self


@pytest.fixture
def cosmos(monkeypatch: pytest.MonkeyPatch) -> list[RecordingCosmosClient]:
    monkeypatch.setattr(RecordingCosmosClient, "created", [])
    monkeypatch.setattr(clients, "CosmosClient", RecordingCosmosClient)
    return RecordingCosmosClient.created


def test_req_120_ledger_client_has_the_two_second_limit_and_no_retry_of_its_own(
    cosmos: list[RecordingCosmosClient],
) -> None:
    """REQ-120.3, RD-3: a ledger call is limited to 2 s and the SDK does not retry it (C3).

    The ledger makes its own three attempts. The client signs in with the app's
    managed identity, never with a key (SD-1), and opens the container the
    settings name, ``sre`` and ``incidents`` by default.
    """
    credential = clients.managed_identity(ENVIRON)

    store = clients.ledger_store(ENVIRON, credential)
    clients.ledger_store(
        {**ENVIRON, "COSMOS_DATABASE": "other", "COSMOS_CONTAINER": "c2"}, credential
    )

    default, named = cosmos
    assert isinstance(store, CosmosLedgerStore)
    assert default.url == ENVIRON["COSMOS_ENDPOINT"]
    assert default.credential is credential
    assert default.options == {
        "connection_timeout": 2,
        "read_timeout": 2,
        "retry_total": 0,
        "retry_throttle_total": 1,
        "retry_throttle_backoff_max": 1,
    }
    assert (default.asked, named.asked) == (["sre", "incidents"], ["other", "c2"])
    for name, build in (
        ("AZURE_CLIENT_ID", lambda environ: clients.managed_identity(environ)),
        ("COSMOS_ENDPOINT", lambda environ: clients.ledger_store(environ, credential)),
        ("SERVICE_BUS_NAMESPACE", lambda environ: clients.service_bus(environ, credential)),
        ("KEY_VAULT_URL", lambda environ: clients.secret_reader(environ, credential)),
    ):
        with pytest.raises(SettingsError, match=name):
            build({key: value for key, value in ENVIRON.items() if key != name})


def test_req_140_queue_and_vault_adapters_report_failures_by_class_only() -> None:
    """REQ-140.1, REQ-103.2: an SDK error becomes the port's error, carrying a class name (OD-2).

    A send is one JSON message with one overall time limit. A secret that is
    empty counts as unreadable. No message body or secret value is in the error.
    """
    sent: list[tuple[Any, float]] = []
    failures: list[Exception] = [ServiceBusError("broker said: body was {...}"), ValueError("big")]

    class Sender:
        def send_messages(self, message: Any, *, timeout: float) -> None:
            if failures:
                raise failures.pop(0)
            sent.append((message, timeout))

    sender = clients.ServiceBusQueueSender(Sender())  # type: ignore[arg-type]
    errors = []
    for _ in range(2):
        with pytest.raises(QueueSendError) as refusal:
            sender.send('{"secret": "body"}')
        errors.append(refusal.value)
    sender.send('{"kept": true}')

    assert [(error.error_class, str(error)) for error in errors] == [
        ("ServiceBusError", "ServiceBusError"),
        ("ValueError", "ValueError"),
    ]
    ((message, timeout),) = sent
    assert (str(message), message.content_type, timeout) == (
        '{"kept": true}',
        "application/json",
        6.0,
    )

    values: list[Any] = [ServiceRequestError("no route to the vault"), "", None, "the-value"]

    class Vault:
        def get_secret(self, name: str) -> Any:
            value = values.pop(0)
            if isinstance(value, Exception):
                raise value
            return SimpleNamespace(name=name, value=value)

    reader = clients.KeyVaultSecretReader(Vault())  # type: ignore[arg-type]
    classes = []
    for _ in range(3):
        with pytest.raises(SecretReadError) as unread:
            reader.read("slack-webhook-url")
        classes.append(str(unread.value))

    assert classes == ["ServiceRequestError", "EmptySecret", "EmptySecret"]
    assert reader.read("slack-webhook-url") == "the-value"


def test_req_030_each_app_builds_its_component_from_its_settings(
    monkeypatch: pytest.MonkeyPatch, cosmos: list[RecordingCosmosClient]
) -> None:
    """REQ-030, REQ-034, REQ-140.2: every app wires its component from app settings alone (SD-1).

    With the documented settings present, each app builds without a key, a
    connection string or a call to Azure; the optional queue names fall back to
    ``alerts`` and ``session-starts``.
    """
    for name, value in ENVIRON.items():
        monkeypatch.setenv(name, value)
    monkeypatch.delenv("SESSION_STARTS_QUEUE")

    webhook = intake_app.build_webhook()
    pipeline = pipeline_app.build_pipeline()
    starter = starter_app.build_starter()
    endpoint = notifier_app.build_endpoint()

    assert isinstance(webhook, AlertWebhook)
    assert isinstance(pipeline.consumer, IntakeConsumer)
    assert isinstance(pipeline.sweep, RecoverySweep)
    assert pipeline.alerts_queue == "alerts"
    assert isinstance(starter, SessionStarter)
    assert isinstance(endpoint.notifier, Notifier)
    assert len(cosmos) == 2, "the pipeline and the starter each open the incident store"
    assert intake_app.webhook.get() is intake_app.webhook.get(), "built once per instance"
    monkeypatch.setenv("ALERTS_MAX_DELIVERY_COUNT", "many")
    with pytest.raises(SettingsError, match="ALERTS_MAX_DELIVERY_COUNT"):
        pipeline_app.build_pipeline()
    monkeypatch.setattr(intake_app, "webhook", intake_app.Lazy(intake_app.build_webhook, "webhook"))
