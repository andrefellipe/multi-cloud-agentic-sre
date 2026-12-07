"""The ports the pipeline's components call instead of a cloud SDK.

The business logic (intake, sweep, notifier, webhook) depends on these two small
interfaces. :mod:`agents.azure` implements them on Service Bus and Key Vault with
the timeouts of RD-3; the tests implement them in memory.

Both errors carry only ``error_class``, a code or class name that is safe to log:
never a message body, a URL or a secret (OD-2, BR6.4).
"""

from __future__ import annotations

from typing import Protocol


class QueueSendError(Exception):
    """The queue did not take a message after the adapter's own retries."""

    def __init__(self, error_class: str) -> None:
        super().__init__(error_class)
        self.error_class = error_class


class QueueSender(Protocol):
    """Sends one message to one queue."""

    def send(self, body: str) -> None:
        """Put ``body`` on the queue, or raise QueueSendError."""
        ...


class SecretReadError(Exception):
    """The secret store did not return the secret after the adapter's own retries."""

    def __init__(self, error_class: str) -> None:
        super().__init__(error_class)
        self.error_class = error_class


class SecretReader(Protocol):
    """Reads one secret's current value, at the moment it is needed (BR6.4)."""

    def read(self, name: str) -> str:
        """Return the secret's value, or raise SecretReadError."""
        ...
