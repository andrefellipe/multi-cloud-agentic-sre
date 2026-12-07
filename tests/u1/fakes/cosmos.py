"""An in-memory Cosmos DB container for the ledger's tests.

It keeps what the ledger relies on, and refuses what the real service refuses:

- items live in partitions by their ``service`` property, and an item without it
  is refused;
- every write gives the item a new ``_etag``; ``if_match_etag`` fails with 412
  when it is no longer the item's;
- ``create`` fails with 409 when the ID exists in the partition; ``replace`` and
  ``delete`` fail with 404 when it does not;
- a transactional batch names one partition key, refuses an item of another
  partition, and writes all of its operations or none;
- an item with ``ttl`` is gone once that many seconds have passed on the clock.

It raises the SDK's own exception classes (``azure-cosmos`` 4.17.1), built as the
SDK builds them, so the store's error handling is exercised as written.
"""

from __future__ import annotations

import copy
from collections.abc import Callable, Iterable, Mapping, Sequence
from datetime import datetime
from typing import Any

from azure.cosmos.exceptions import (
    CosmosBatchOperationError,
    CosmosHttpResponseError,
    CosmosResourceNotFoundError,
)

Document = dict[str, Any]
PARTITION_KEY = "service"


class FakeContainer:
    """One container, partitioned by ``/service``, with time to live on and no default."""

    def __init__(self, clock: Callable[[], datetime]) -> None:
        self._clock = clock
        self._partitions: dict[str, dict[str, Document]] = {}
        self._etag = 0
        self.failures: list[Exception] = []
        """Errors to raise, one per call, before anything else happens."""
        self.before_batch: list[Callable[[], None]] = []
        """Another writer's actions: one runs just before each of the next batches."""
        self.batches: list[tuple[str, list[str]]] = []
        """Every batch that was applied: its partition and its operation names."""
        self.queries = 0

    # The SDK surface the store uses ------------------------------------------

    def read_item(self, item: str, partition_key: str) -> Mapping[str, Any]:
        self._maybe_fail()
        found = self._live(partition_key).get(item)
        if found is None:
            raise CosmosResourceNotFoundError(status_code=404, message="item not found")
        return copy.deepcopy(found)

    def query_items(
        self,
        query: str,
        *,
        parameters: list[dict[str, Any]],
        enable_cross_partition_query: bool,
    ) -> Iterable[Mapping[str, Any]]:
        """The two queries the store sends, evaluated from their parameters."""
        self._maybe_fail()
        self.queries += 1
        if not enable_cross_partition_query:
            raise CosmosHttpResponseError(
                status_code=400, message="cross partition query is required"
            )
        values = {parameter["name"]: parameter["value"] for parameter in parameters}
        found = [
            copy.deepcopy(document)
            for partition in sorted(self._partitions)
            for document in self._live(partition).values()
            if document.get("item_type") == values["@item_type"]
            and ("@id" not in values or document["id"] == values["@id"])
            and ("@statuses" not in values or document.get("status") in values["@statuses"])
        ]
        return iter(found)

    def execute_item_batch(
        self, batch_operations: Sequence[tuple[Any, ...]], partition_key: str
    ) -> list[dict[str, Any]]:
        self._maybe_fail()
        if self.before_batch:
            self.before_batch.pop(0)()
        staged = copy.deepcopy(self._live(partition_key))
        for index, operation in enumerate(batch_operations):
            status = self._apply(staged, partition_key, operation)
            if status >= 400:
                responses = [{"statusCode": 424} for _ in batch_operations]
                responses[index] = {"statusCode": status}
                raise CosmosBatchOperationError(
                    error_index=index,
                    headers={},
                    status_code=status,
                    message="the batch failed",
                    operation_responses=responses,
                )
        self._partitions[partition_key] = staged
        self.batches.append((partition_key, [operation[0] for operation in batch_operations]))
        return [{"statusCode": 200} for _ in batch_operations]

    # Test helpers ------------------------------------------------------------

    def documents(self, item_type: str) -> list[Document]:
        """Every live item of one type, across partitions."""
        return [
            copy.deepcopy(document)
            for partition in sorted(self._partitions)
            for document in self._live(partition).values()
            if document.get("item_type") == item_type
        ]

    def put(self, document: Document) -> None:
        """Write an item as another writer would, giving it a new ETag."""
        partition = self._partitions.setdefault(document[PARTITION_KEY], {})
        partition[document["id"]] = self._stamp(copy.deepcopy(document))

    # Internals ---------------------------------------------------------------

    def _maybe_fail(self) -> None:
        if self.failures:
            raise self.failures.pop(0)

    def _live(self, partition_key: str) -> dict[str, Document]:
        """The partition's items, after removing those whose time to live has passed."""
        partition = self._partitions.setdefault(partition_key, {})
        now = self._clock().timestamp()
        for item_id in [
            i for i, d in partition.items() if "ttl" in d and d["_ts"] + d["ttl"] <= now
        ]:
            del partition[item_id]
        return partition

    def _stamp(self, document: Document) -> Document:
        self._etag += 1
        document["_etag"] = f'"etag-{self._etag}"'
        document["_ts"] = int(self._clock().timestamp())
        return document

    def _apply(
        self, staged: dict[str, Document], partition_key: str, operation: tuple[Any, ...]
    ) -> int:
        name, arguments = operation[0], operation[1]
        options = operation[2] if len(operation) > 2 else {}
        if name == "create":
            (document,) = arguments
            if document.get(PARTITION_KEY) != partition_key or not document.get("id"):
                return 400
            if document["id"] in staged:
                return 409
            staged[document["id"]] = self._stamp(copy.deepcopy(document))
            return 201
        item_id = arguments[0]
        current = staged.get(item_id)
        if current is None:
            return 404
        if "if_match_etag" in options and options["if_match_etag"] != current["_etag"]:
            return 412
        if name == "delete":
            del staged[item_id]
            return 204
        if name == "replace":
            document = arguments[1]
            if document.get(PARTITION_KEY) != partition_key or document.get("id") != item_id:
                return 400
            staged[item_id] = self._stamp(copy.deepcopy(document))
            return 200
        return 400
