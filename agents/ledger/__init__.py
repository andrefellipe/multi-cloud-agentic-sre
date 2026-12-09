"""IncidentLedger (contract C3): the incident table's only writer (ADR-002).

- :mod:`agents.ledger.ledger`: ``apply_alert``, ``advance`` and the reads;
- :mod:`agents.ledger.store`: the port between the ledger's rules and its store;
- :mod:`agents.ledger.cosmos`: the store on Cosmos DB, its item layout and the
  conditional writes;
- :mod:`agents.ledger.errors`: the errors of C3.
"""
