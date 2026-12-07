"""The Azure clients the pipeline's function apps create, with the limits of RD-3.

- Ledger calls (Cosmos DB): 2 s, and no connection retry in the SDK, since the
  ledger makes its own three attempts around each whole write (contract C3,
  BR6.1). The SDK's separate retry on throttling (HTTP 429) cannot be switched
  off, so it is set to its minimum: one retry, waiting at most 1 s.
- Queue sends (Service Bus): 2 s per try, with 2 retries.
- Secret reads (Key Vault): 2 s, with 2 retries.

Every client signs in with the function app's user-assigned managed identity,
named by ``AZURE_CLIENT_ID``; there is no key, connection string or secret in
any setting (SD-1). Each function app's ``function_app.py`` builds its clients
once per instance, at the first invocation.

The two adapters implement the ports of :mod:`agents.ports` and turn every SDK
error into the port's error, carrying only a class name.
"""

from __future__ import annotations

import threading
from collections.abc import Mapping
from typing import TYPE_CHECKING, Final, cast

from azure.core.exceptions import AzureError
from azure.cosmos import CosmosClient
from azure.identity import ManagedIdentityCredential
from azure.keyvault.secrets import SecretClient
from azure.servicebus import ServiceBusClient, ServiceBusMessage

from agents.contracts.settings import require_setting
from agents.ledger.cosmos import CosmosContainer, CosmosLedgerStore
from agents.ports import QueueSendError, SecretReadError

if TYPE_CHECKING:
    from azure.core.credentials import TokenCredential
    from azure.servicebus import ServiceBusSender

CALL_TIMEOUT_SECONDS: Final = 2
RETRIES: Final = 2
QUEUE_SEND_TIMEOUT_SECONDS: Final = float(CALL_TIMEOUT_SECONDS * (1 + RETRIES))
"""Service Bus takes one limit for a send with all its retries: 3 tries of 2 s."""

DEFAULT_DATABASE: Final = "sre"
DEFAULT_CONTAINER: Final = "incidents"
DEFAULT_SESSION_START_QUEUE: Final = "session-starts"
JSON_CONTENT: Final = "application/json"


def managed_identity(environ: Mapping[str, str]) -> TokenCredential:
    """The function app's user-assigned identity, named by ``AZURE_CLIENT_ID``."""
    return ManagedIdentityCredential(client_id=require_setting(environ, "AZURE_CLIENT_ID"))


def ledger_store(environ: Mapping[str, str], credential: TokenCredential) -> CosmosLedgerStore:
    """The incident store: ``COSMOS_ENDPOINT``, and optionally ``COSMOS_DATABASE``
    and ``COSMOS_CONTAINER`` (``sre`` and ``incidents``)."""
    client = CosmosClient(
        require_setting(environ, "COSMOS_ENDPOINT"),
        credential,
        connection_timeout=CALL_TIMEOUT_SECONDS,
        read_timeout=CALL_TIMEOUT_SECONDS,
        retry_total=0,
        retry_throttle_total=1,
        retry_throttle_backoff_max=1,
    )
    database = environ.get("COSMOS_DATABASE", "").strip() or DEFAULT_DATABASE
    container = environ.get("COSMOS_CONTAINER", "").strip() or DEFAULT_CONTAINER
    proxy = client.get_database_client(database).get_container_client(container)
    return CosmosLedgerStore(cast("CosmosContainer", proxy))


def service_bus(environ: Mapping[str, str], credential: TokenCredential) -> ServiceBusClient:
    """The namespace named by ``SERVICE_BUS_NAMESPACE``, its fully qualified host name."""
    return ServiceBusClient(
        require_setting(environ, "SERVICE_BUS_NAMESPACE"), credential, retry_total=RETRIES
    )


class ServiceBusQueueSender:
    """QueueSender on one Service Bus queue. One send at a time: a sender is not thread-safe."""

    def __init__(self, sender: ServiceBusSender) -> None:
        self._sender = sender
        self._lock = threading.Lock()

    def send(self, body: str) -> None:
        message = ServiceBusMessage(body, content_type=JSON_CONTENT)
        try:
            with self._lock:
                self._sender.send_messages(message, timeout=QUEUE_SEND_TIMEOUT_SECONDS)
        except (AzureError, ValueError) as error:
            raise QueueSendError(type(error).__name__) from error


def queue_sender(client: ServiceBusClient, queue: str) -> ServiceBusQueueSender:
    return ServiceBusQueueSender(client.get_queue_sender(queue))


class KeyVaultSecretReader:
    """SecretReader on one key vault: the secret's current version, read at each call."""

    def __init__(self, client: SecretClient) -> None:
        self._client = client

    def read(self, name: str) -> str:
        try:
            value = self._client.get_secret(name).value
        except AzureError as error:
            raise SecretReadError(type(error).__name__) from error
        if not value:
            raise SecretReadError("EmptySecret")
        return value


def secret_reader(environ: Mapping[str, str], credential: TokenCredential) -> KeyVaultSecretReader:
    """The key vault named by ``KEY_VAULT_URL``."""
    client = SecretClient(
        require_setting(environ, "KEY_VAULT_URL"),
        credential,
        retry_total=RETRIES,
        connection_timeout=CALL_TIMEOUT_SECONDS,
        read_timeout=CALL_TIMEOUT_SECONDS,
    )
    return KeyVaultSecretReader(client)
