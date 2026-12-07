"""An in-memory Service Bus queue for the tests, with the host's settlement rules.

The queue keeps what the pipeline relies on (SC-3):

- a received message is locked for ``lock_seconds`` and hidden meanwhile; a lock
  that expires on the clock makes the message deliverable again;
- each delivery raises the message's delivery count; a message whose count has
  reached ``max_delivery_count`` is moved, unchanged, to the dead-letter
  sub-queue with the reason ``MaxDeliveryCountExceeded`` instead of being
  delivered again;
- messages in the dead-letter sub-queue stay until a test takes them.

:meth:`FakeQueue.run` plays the Azure Functions host for a Python function: it
completes the message when the function returns and abandons it when the
function raises, which makes it available again at once.

The queue is also a ``QueueSender`` (:mod:`agents.ports`), so components that
send to it get it directly; ``send_failures`` makes sends fail.

:class:`FakeDeadLetterReceiver` is the queue's dead-letter sub-queue as the
Service Bus SDK's receiver shows it, for tools/lab/replay_dead_letters.py:
peeking locks nothing, a received dead letter is locked for ``lock_seconds``, and
only a dead letter whose lock still holds can be completed.
"""

from __future__ import annotations

import itertools
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from azure.servicebus.exceptions import MessageLockLostError

from agents.ports import QueueSendError

MAX_DELIVERY_COUNT_EXCEEDED = "MaxDeliveryCountExceeded"
TTL_EXPIRED = "TTLExpiredException"


@dataclass
class FakeMessage:
    """One message, as the trigger hands it to the function."""

    body: str
    message_id: str
    delivery_count: int = 0
    locked_until: datetime | None = None

    def get_body(self) -> bytes:
        return self.body.encode("utf-8")


@dataclass
class FakeQueue:
    name: str
    clock: Callable[[], datetime]
    lock_seconds: int = 30
    max_delivery_count: int = 3
    messages: list[FakeMessage] = field(default_factory=list)
    dead_letters: list[tuple[FakeMessage, str]] = field(default_factory=list)
    completed: list[FakeMessage] = field(default_factory=list)
    send_failures: list[str] = field(default_factory=list)
    _ids: itertools.count[int] = field(default_factory=lambda: itertools.count(1))

    # Sending -----------------------------------------------------------------

    def send(self, body: str) -> None:
        if self.send_failures:
            raise QueueSendError(self.send_failures.pop(0))
        self.messages.append(FakeMessage(body, f"{self.name}-{next(self._ids)}"))

    def bodies(self) -> list[str]:
        return [message.body for message in self.messages]

    # Receiving and settling --------------------------------------------------

    def receive(self) -> FakeMessage | None:
        """The next deliverable message, locked; None when nothing can be delivered."""
        now = self.clock()
        for message in list(self.messages):
            if message.locked_until is not None and message.locked_until > now:
                continue
            if message.delivery_count >= self.max_delivery_count:
                self.messages.remove(message)
                message.locked_until = None
                self.dead_letters.append((message, MAX_DELIVERY_COUNT_EXCEEDED))
                continue
            message.delivery_count += 1
            message.locked_until = now + timedelta(seconds=self.lock_seconds)
            return message
        return None

    def complete(self, message: FakeMessage) -> None:
        if message.locked_until is None or message.locked_until <= self.clock():
            raise RuntimeError("the message's lock was lost before it was completed")
        self.messages.remove(message)
        self.completed.append(message)

    def abandon(self, message: FakeMessage) -> None:
        message.locked_until = None

    def run(self, function: Callable[[FakeMessage], object]) -> list[BaseException | None]:
        """Deliver messages to ``function`` as the Functions host does, until none is left.

        Returns, per invocation, None or the exception the function raised.
        """
        results: list[BaseException | None] = []
        while (message := self.receive()) is not None:
            try:
                function(message)
            except Exception as error:
                self.abandon(message)
                results.append(error)
            else:
                self.complete(message)
                results.append(None)
        return results

    def dead_letter(self, body: str, reason: str = MAX_DELIVERY_COUNT_EXCEEDED) -> FakeMessage:
        """Put a message straight into the dead-letter sub-queue, as after its last delivery."""
        message = FakeMessage(body, f"{self.name}-{next(self._ids)}", self.max_delivery_count)
        self.dead_letters.append((message, reason))
        return message


@dataclass
class FakeDeadLetter:
    """A dead-lettered message as the SDK's receiver hands it over.

    ``message_id`` is None unless a test sets it: the pipeline's senders set
    none, so Service Bus keeps none, and the sequence number is what tells two
    dead letters apart.
    """

    source: FakeMessage
    sequence_number: int
    dead_letter_reason: str
    message_id: str | None = None

    @property
    def body(self) -> Iterator[bytes]:
        return iter([self.source.body.encode("utf-8")])


@dataclass
class FakeDeadLetterReceiver:
    """The receiver the SDK opens on a queue's dead-letter sub-queue.

    ``failures`` are raised, one per call, before anything else happens;
    ``message_ids`` gives chosen dead letters a message ID, by body.
    """

    queue: FakeQueue
    failures: list[Exception] = field(default_factory=list)
    message_ids: dict[str, str] = field(default_factory=dict)
    _sequences: dict[int, int] = field(default_factory=dict)
    _next_sequence: itertools.count[int] = field(default_factory=lambda: itertools.count(1))

    def _letters(self) -> list[FakeDeadLetter]:
        letters = []
        for message, reason in self.queue.dead_letters:
            if id(message) not in self._sequences:
                self._sequences[id(message)] = next(self._next_sequence)
            letters.append(
                FakeDeadLetter(
                    message,
                    self._sequences[id(message)],
                    reason,
                    self.message_ids.get(message.body),
                )
            )
        return letters

    def _fail_if_asked(self) -> None:
        if self.failures:
            raise self.failures.pop(0)

    def peek_messages(
        self, max_message_count: int = 1, *, sequence_number: int = 0, timeout: float | None = None
    ) -> list[FakeDeadLetter]:
        self._fail_if_asked()
        waiting = [
            letter for letter in self._letters() if letter.sequence_number >= sequence_number
        ]
        return waiting[:max_message_count]

    def receive_messages(
        self, max_message_count: int | None = 1, max_wait_time: float | None = None
    ) -> list[FakeDeadLetter]:
        self._fail_if_asked()
        now = self.queue.clock()
        received = []
        for letter in self._letters():
            if len(received) == (max_message_count or 1):
                break
            locked_until = letter.source.locked_until
            if locked_until is not None and locked_until > now:
                continue
            letter.source.locked_until = now + timedelta(seconds=self.queue.lock_seconds)
            received.append(letter)
        return received

    def complete_message(self, message: FakeDeadLetter) -> None:
        self._fail_if_asked()
        locked_until = message.source.locked_until
        if locked_until is None or locked_until <= self.queue.clock():
            raise MessageLockLostError
        self.queue.dead_letters = [
            (kept, reason) for kept, reason in self.queue.dead_letters if kept is not message.source
        ]
