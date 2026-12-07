"""EventIntake, the alert path (W1).

- :mod:`agents.intake.webhook` (LC2a): checks Azure Monitor's Entra token and
  puts the notification on the lab topic.
- :mod:`agents.intake.consumer` (LC2b): reads the lab topic and applies each
  alert through the ledger.

The function apps under ``agents/functions`` wire them to Service Bus and Cosmos DB.
"""
