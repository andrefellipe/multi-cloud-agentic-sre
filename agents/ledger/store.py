"""The port between the ledger's rules and the store that keeps its three kinds of item.

The ledger (:mod:`agents.ledger.ledger`) decides what to write; a store says how.
One ledger attempt is one :class:`StoreAttempt`: it reads what the rules need,
remembers the concurrency token of everything it read, and commits the writes in
one all-or-nothing call that fails with :class:`StoreConflictError` when anything
it read has changed since (BR3.8). The ledger then starts a new attempt.

Every write of one commit concerns one service, so a store that partitions by
``service`` can put them in one transaction.

Stores: :mod:`agents.ledger.cosmos` (Cosmos DB, the incident store of the Azure
build) and :mod:`agents.ledger.dynamodb` (DynamoDB, kept until the AWS session
and its tools are ported or removed, plan Step 37).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

from agents.contracts.incident import InboundEvent, Incident


class StoreConflictError(Exception):
    """A conditional write found an item changed since this attempt read it (BR3.8)."""


class StoreFailureError(Exception):
    """A call to the store failed. ``error_class`` is safe to log: a code or a class name."""

    def __init__(self, error_class: str) -> None:
        super().__init__(error_class)
        self.error_class = error_class


@dataclass(frozen=True)
class PutIncident:
    """Write every field of ``incident``.

    ``read_version`` is the version this attempt read, and the write holds only if
    the stored incident is still the one read; None creates the incident, and
    holds only if no item has its ID.
    """

    incident: Incident
    read_version: int | None


@dataclass(frozen=True)
class PutEvent:
    """Create the inbound event, which holds only if its key is not stored yet (BR2.2)."""

    event: InboundEvent


@dataclass(frozen=True)
class SetMarker:
    """Point the service's open-incident marker at ``incident_id`` (BR3.1).

    ``previous`` is the incident the marker named when this attempt read it; None
    means the marker was free, and the write holds only if it still is.
    """

    service: str
    incident_id: str
    previous: str | None


@dataclass(frozen=True)
class ClearMarker:
    """Free the service's marker, which holds only if it still names ``incident_id``."""

    service: str
    incident_id: str


Write = PutIncident | PutEvent | SetMarker | ClearMarker


class StoreAttempt(Protocol):
    """One read-then-write attempt. Reads raise StoreFailureError; so does ``commit``."""

    def read_incident(self, incident_id: str, service: str | None) -> Incident | None:
        """The incident, or None. ``service`` is its partition; None when the caller lacks it."""
        ...

    def read_event(self, service: str, idempotency_key: str) -> InboundEvent | None: ...

    def read_marker(self, service: str) -> str | None:
        """The ID of the service's non-terminal incident, or None when the marker is free."""
        ...

    def commit(self, writes: Sequence[Write]) -> None:
        """Apply every write or none. Raises StoreConflictError when a condition fails."""
        ...


class LedgerStore(Protocol):
    """Where incidents, markers and inbound events are kept."""

    def attempt(self) -> StoreAttempt: ...

    def active_incidents(self) -> Sequence[Incident]:
        """Every incident that is open or investigating, for the recovery sweep (BR2.5)."""
        ...
