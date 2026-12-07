"""The ledger's store on Cosmos DB: one container, partitioned by ``service`` (SC-2).

Three kinds of item share the container, told apart by ``item_type``:

- Incident: ``id`` is the incident ID. Kept for good.
- Open-incident marker: the fixed ``id`` :data:`MARKER_ID`, one per service. It
  exists exactly while the service has a non-terminal incident, and names it.
- Inbound event: ``id`` is the idempotency key. It carries ``ttl``, in seconds, so
  Cosmos DB removes it ``idempotency_ttl_days`` after it was written (BR2.3). The
  container must have time-to-live on with no default (``default_ttl = -1``).

Every item of one alert, its incident and its marker has the same ``service``, so
one commit is one transactional batch in one partition: all of it is written or
none. A new item is a ``create``, which fails if the ID exists; a changed or
removed item carries the ETag this attempt read (``if_match_etag``), so a write
by anyone else in between fails the whole batch (BR3.8).

What this module calls on the container, for the data-plane role (SD-1):
``read_item`` (point reads), ``query_items`` (the recovery sweep's cross-partition
query, and the lookup of an incident whose service the caller does not know) and
``execute_item_batch`` (create, replace and delete). It never creates, lists or
changes a database or a container.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from typing import Any, Final, Protocol

from azure.core.exceptions import AzureError, HttpResponseError
from azure.cosmos.exceptions import CosmosBatchOperationError, CosmosResourceNotFoundError

from agents.contracts.incident import InboundEvent, Incident, IncidentStatus
from agents.ledger.store import (
    PutEvent,
    PutIncident,
    SetMarker,
    StoreAttempt,
    StoreConflictError,
    StoreFailureError,
    Write,
)

ITEM_TYPE: Final = "item_type"
INCIDENT_ITEM: Final = "incident"
MARKER_ITEM: Final = "open_incident_marker"
EVENT_ITEM: Final = "inbound_event"
MARKER_ID: Final = "open-incident-marker"
"""The marker's ID in each service's partition. No incident ID or key can equal it."""
PARTITION_KEY: Final = "service"
TTL: Final = "ttl"
ETAG: Final = "_etag"

MAX_BATCH_OPERATIONS: Final = 100
"""Cosmos DB's limit for one transactional batch; the ledger writes at most four items."""

_CONFLICT_STATUSES: Final = frozenset({404, 409, 412})
"""Batch outcomes that mean "changed since read": the item to replace or delete is
gone (404), the item to create exists (409), or its ETag differs (412)."""

_ACTIVE_QUERY: Final = (
    "SELECT * FROM c WHERE c.item_type = @item_type AND ARRAY_CONTAINS(@statuses, c.status)"
)
_BY_ID_QUERY: Final = "SELECT * FROM c WHERE c.id = @id AND c.item_type = @item_type"

BatchOperation = tuple[Any, ...]


class CosmosContainer(Protocol):
    """The part of ``azure.cosmos.ContainerProxy`` the ledger uses."""

    def read_item(self, item: str, partition_key: str) -> Mapping[str, Any]: ...

    def query_items(
        self,
        query: str,
        *,
        parameters: list[dict[str, Any]],
        enable_cross_partition_query: bool,
    ) -> Iterable[Mapping[str, Any]]: ...

    def execute_item_batch(
        self, batch_operations: Sequence[BatchOperation], partition_key: str
    ) -> Any: ...


def error_class(error: Exception) -> str:
    """A name for a store error that is safe to log: the HTTP status, or the class."""
    status = getattr(error, "status_code", None)
    if isinstance(error, HttpResponseError) and isinstance(status, int):
        return f"Cosmos{status}"
    return type(error).__name__


def incident_document(incident: Incident) -> dict[str, Any]:
    document = incident.model_dump(mode="json")
    document.update({"id": incident.incident_id, ITEM_TYPE: INCIDENT_ITEM})
    return document


def event_document(event: InboundEvent) -> dict[str, Any]:
    """BR2.3: the event with its time to live, counted by Cosmos DB from the write."""
    if event.service is None:
        raise ValueError("an inbound event needs its service, the partition key")
    document = event.model_dump(mode="json")
    seconds = int((event.expires_at - event.received_at).total_seconds())
    document.update({"id": event.idempotency_key, ITEM_TYPE: EVENT_ITEM, TTL: max(1, seconds)})
    return document


def marker_document(service: str, incident_id: str) -> dict[str, Any]:
    return {
        "id": MARKER_ID,
        PARTITION_KEY: service,
        ITEM_TYPE: MARKER_ITEM,
        "incident_id": incident_id,
    }


class CosmosLedgerStore:
    """The incident store on one Cosmos DB container."""

    def __init__(self, container: CosmosContainer) -> None:
        self._container = container

    def attempt(self) -> StoreAttempt:
        return _CosmosAttempt(self._container)

    def active_incidents(self) -> Sequence[Incident]:
        """BR2.5: every open or investigating incident, across all services."""
        statuses = [IncidentStatus.OPEN.value, IncidentStatus.INVESTIGATING.value]
        try:
            found = list(
                self._container.query_items(
                    _ACTIVE_QUERY,
                    parameters=[
                        {"name": "@item_type", "value": INCIDENT_ITEM},
                        {"name": "@statuses", "value": statuses},
                    ],
                    enable_cross_partition_query=True,
                )
            )
        except AzureError as error:
            raise StoreFailureError(error_class(error)) from error
        return [Incident.model_validate(document) for document in found]


class _CosmosAttempt:
    """One attempt: its reads, the ETags they returned, and its one batch."""

    def __init__(self, container: CosmosContainer) -> None:
        self._container = container
        self._incident_etags: dict[str, str] = {}
        self._markers: dict[str, tuple[str, str] | None] = {}

    def read_incident(self, incident_id: str, service: str | None) -> Incident | None:
        if service is None:
            document = self._find_incident(incident_id)
        else:
            document = self._read(incident_id, service)
        if document is None or document.get(ITEM_TYPE) != INCIDENT_ITEM:
            return None
        self._incident_etags[incident_id] = str(document[ETAG])
        return Incident.model_validate(document)

    def read_event(self, service: str, idempotency_key: str) -> InboundEvent | None:
        document = self._read(idempotency_key, service)
        if document is None or document.get(ITEM_TYPE) != EVENT_ITEM:
            return None
        return InboundEvent.model_validate(document)

    def read_marker(self, service: str) -> str | None:
        document = self._read(MARKER_ID, service)
        if document is None:
            self._markers[service] = None
            return None
        incident_id = str(document["incident_id"])
        self._markers[service] = (incident_id, str(document[ETAG]))
        return incident_id

    def commit(self, writes: Sequence[Write]) -> None:
        if not writes:
            return
        services = {_service_of(write) for write in writes}
        if len(services) != 1 or len(writes) > MAX_BATCH_OPERATIONS:
            raise ValueError("one commit is one batch in one service's partition")
        operations = [self._operation(write) for write in writes]
        try:
            self._container.execute_item_batch(operations, partition_key=services.pop())
        except CosmosBatchOperationError as error:
            if error.status_code in _CONFLICT_STATUSES:
                raise StoreConflictError from error
            raise StoreFailureError(error_class(error)) from error
        except AzureError as error:
            raise StoreFailureError(error_class(error)) from error

    # Operations --------------------------------------------------------------

    def _operation(self, write: Write) -> BatchOperation:
        if isinstance(write, PutIncident):
            document = incident_document(write.incident)
            if write.read_version is None:
                return ("create", (document,))
            etag = self._incident_etags.get(write.incident.incident_id)
            if etag is None:
                raise ValueError("an incident is replaced only after this attempt read it")
            return ("replace", (document["id"], document), {"if_match_etag": etag})
        if isinstance(write, PutEvent):
            return ("create", (event_document(write.event),))
        if isinstance(write, SetMarker):
            document = marker_document(write.service, write.incident_id)
            if write.previous is None:
                return ("create", (document,))
            etag = self._marker_etag(write.service, write.previous)
            return ("replace", (MARKER_ID, document), {"if_match_etag": etag})
        etag = self._marker_etag(write.service, write.incident_id)
        return ("delete", (MARKER_ID,), {"if_match_etag": etag})

    def _marker_etag(self, service: str, expected_incident_id: str) -> str:
        """The ETag of the marker read in this attempt, which must name the expected incident."""
        if service not in self._markers:
            self.read_marker(service)
        marker = self._markers[service]
        if marker is None or marker[0] != expected_incident_id:
            raise StoreConflictError
        return marker[1]

    # Reads -------------------------------------------------------------------

    def _read(self, item_id: str, service: str) -> Mapping[str, Any] | None:
        try:
            return self._container.read_item(item_id, partition_key=service)
        except CosmosResourceNotFoundError:
            return None
        except AzureError as error:
            raise StoreFailureError(error_class(error)) from error

    def _find_incident(self, incident_id: str) -> Mapping[str, Any] | None:
        """An incident by ID alone: a cross-partition query, for callers without its service."""
        try:
            found = list(
                self._container.query_items(
                    _BY_ID_QUERY,
                    parameters=[
                        {"name": "@id", "value": incident_id},
                        {"name": "@item_type", "value": INCIDENT_ITEM},
                    ],
                    enable_cross_partition_query=True,
                )
            )
        except AzureError as error:
            raise StoreFailureError(error_class(error)) from error
        return found[0] if found else None


def _service_of(write: Write) -> str:
    if isinstance(write, PutIncident):
        return write.incident.service
    if isinstance(write, PutEvent):
        if write.event.service is None:
            raise ValueError("an inbound event needs its service, the partition key")
        return write.event.service
    return write.service
