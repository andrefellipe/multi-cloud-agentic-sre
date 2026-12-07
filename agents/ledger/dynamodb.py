"""The ledger's store on DynamoDB, as the AWS build had it (:mod:`agents.ledger.items`).

Kept only for the modules that still run against the AWS shape and are not ported
yet: the session (``agents/session``), ``tools/skeleton/verify.py`` and
``tools/lab/replay_dead_letters.py`` with the legacy intake. It leaves with them
(plan Step 37). New code uses :mod:`agents.ledger.cosmos`.

Each commit is one ``TransactWriteItems`` call of conditional updates. The
incident's condition is its ``version``, and the marker's is the incident it names.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING, Any, Final

from botocore.exceptions import BotoCoreError, ClientError

from agents.contracts.incident import InboundEvent, Incident
from agents.ledger import items
from agents.ledger.store import (
    ClearMarker,
    PutEvent,
    PutIncident,
    SetMarker,
    StoreAttempt,
    StoreConflictError,
    StoreFailureError,
    Write,
)

if TYPE_CHECKING:
    from mypy_boto3_dynamodb.client import DynamoDBClient
    from mypy_boto3_dynamodb.type_defs import TransactWriteItemTypeDef

_CONFLICT_REASONS: Final = frozenset({"ConditionalCheckFailed", "TransactionConflict"})


def _error_class(error: ClientError | BotoCoreError) -> str:
    if isinstance(error, ClientError):
        return str(error.response.get("Error", {}).get("Code", "ClientError"))
    return type(error).__name__


class DynamoLedgerStore:
    """The incident table of the AWS build. It is its own attempt: it keeps no read state."""

    def __init__(self, client: DynamoDBClient, table_name: str) -> None:
        self._client = client
        self._table = table_name

    def attempt(self) -> StoreAttempt:
        return self

    def active_incidents(self) -> Sequence[Incident]:
        """Not available on the AWS build, which had no recovery sweep and never scans."""
        raise NotImplementedError("the DynamoDB store has no recovery sweep")

    def read_incident(self, incident_id: str, service: str | None) -> Incident | None:
        document = self._read(items.incident_key(incident_id))
        return Incident.model_validate(document) if document else None

    def read_event(self, service: str, idempotency_key: str) -> InboundEvent | None:
        document = self._read(items.event_key(idempotency_key))
        return InboundEvent.model_validate(document) if document else None

    def read_marker(self, service: str) -> str | None:
        document = self._read(items.marker_key(service))
        marked = document.get(items.MARKER_INCIDENT) if document else None
        return str(marked) if marked else None

    def commit(self, writes: Sequence[Write]) -> None:
        if not writes:
            return
        try:
            self._client.transact_write_items(
                TransactItems=[self._entry(write) for write in writes]
            )
        except ClientError as error:
            reasons = {
                reason.get("Code") for reason in error.response.get("CancellationReasons", [])
            }
            if reasons & _CONFLICT_REASONS:
                raise StoreConflictError from error
            raise StoreFailureError(_error_class(error)) from error
        except BotoCoreError as error:
            raise StoreFailureError(_error_class(error)) from error

    def _read(self, key: items.Key) -> dict[str, Any] | None:
        try:
            answer = self._client.get_item(TableName=self._table, Key=key, ConsistentRead=True)
        except (ClientError, BotoCoreError) as error:
            raise StoreFailureError(_error_class(error)) from error
        item = answer.get("Item")
        return items.from_item(item) if item else None

    def _entry(self, write: Write) -> TransactWriteItemTypeDef:
        if isinstance(write, PutIncident):
            fields = write.incident.model_dump(mode="json")
            fields[items.ITEM_TYPE] = items.INCIDENT_ITEM
            key = items.incident_key(write.incident.incident_id)
            if write.read_version is None:
                return items.update(self._table, key, items.ITEM_IS_NEW, fields)
            return items.update(self._table, key, items.version_is(write.read_version), fields)
        if isinstance(write, PutEvent):
            event = write.event
            fields = event.model_dump(mode="json")
            fields[items.ITEM_TYPE] = items.EVENT_ITEM
            fields[items.TTL_ATTRIBUTE] = int(event.expires_at.timestamp())
            key = items.event_key(event.idempotency_key)
            return items.update(self._table, key, items.ITEM_IS_NEW, fields)
        key = items.marker_key(write.service)
        if isinstance(write, SetMarker):
            if write.previous is None:
                fields = {
                    items.ITEM_TYPE: items.MARKER_ITEM,
                    "service": write.service,
                    items.MARKER_INCIDENT: write.incident_id,
                }
                return items.update(self._table, key, items.MARKER_IS_FREE, fields)
            condition = items.marker_points_to(write.previous)
            moved = {items.MARKER_INCIDENT: write.incident_id}
            return items.update(self._table, key, condition, moved)
        cleared: ClearMarker = write
        condition = items.marker_points_to(cleared.incident_id)
        return items.update(self._table, key, condition, {}, remove_fields=(items.MARKER_INCIDENT,))
