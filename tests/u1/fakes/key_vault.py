"""An in-memory key vault for the tests: a ``SecretReader`` holding test values only.

``TEST_WEBHOOK_URL`` is a made-up address under the reserved ``.invalid`` domain.
Tests search every log line for it, to show the secret is never logged (BR6.4).
"""

from __future__ import annotations

from dataclasses import dataclass, field

from agents.ports import SecretReadError

TEST_WEBHOOK_URL = "https://hooks.slack.invalid/services/TEST/ONLY/not-a-real-webhook"


@dataclass
class FakeKeyVault:
    secrets: dict[str, str] = field(default_factory=dict)
    reads: list[str] = field(default_factory=list)
    failures: list[str] = field(default_factory=list)
    """Error classes to fail the next reads with, before looking the secret up."""

    def read(self, name: str) -> str:
        self.reads.append(name)
        if self.failures:
            raise SecretReadError(self.failures.pop(0))
        if name not in self.secrets:
            raise SecretReadError("ResourceNotFoundError")
        return self.secrets[name]
