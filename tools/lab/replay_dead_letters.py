#!/usr/bin/env python3
"""List the pipeline's dead letters and, once their cause is fixed, replay them (W5, BR6.6, RD-7).

You run it from your admin terminal, never from the coding agent's session. It
signs in to Azure as you (``DefaultAzureCredential``, so your ``az login``) and
reads the dead-letter sub-queue of each of the pipeline's two Service Bus queues
(LC8). A message is there because its three deliveries failed or it outlived its
day on the queue (ADR-0020).

Without ``--apply`` it only lists: it peeks, which locks nothing and changes
nothing, and prints what ``--apply`` would do with each dead letter.

With ``--apply`` each dead letter goes back by its own path:

1. on ``alerts``, a notification the intake accepted: it is sent back to
   ``alerts`` unchanged, and the pipeline records it as it would have. Recording
   is idempotent, so an alert that was in fact recorded has no second effect
   (BR2.2);
2. on ``session-starts``, a session start: when its incident is still
   non-terminal and has no session started, the request is sent back to
   ``session-starts``; otherwise it is dropped, and the reason printed (BR4.4).

A dead letter is removed only after its replay was sent, or it was deliberately
dropped. One whose replay fails, or whose shape is not recognised, is left where
it is: the script does not settle it, so its lock (30 seconds) runs out and it is
there again for the next run; a run started sooner says how many it could not
read. One run replays only the dead letters that were waiting when it began, so
a replay that fails again is not picked up a second time. Running the script
twice is safe. It prints one line per dead letter, with its queue, its message ID
(its sequence number when it has none), why the queue dead-lettered it, what was
done and the result, never its content, and an Azure error by its class only.

Usage, from the repository root (it imports the repository's ``agents`` package):
    uv run python -m tools.lab.replay_dead_letters [--apply] [--max-items N]

It needs the Service Bus namespace's host name and the incident ledger's
endpoint, from ``--namespace`` and ``--cosmos-endpoint`` or from the environment
variables the function apps use, ``SERVICE_BUS_NAMESPACE`` and ``COSMOS_ENDPOINT``
(``tools/deploy/functions.md`` has the line that sets both from Terraform's
outputs). Your identity needs to receive from and send to the two queues and to
read the ledger; ``infra/azure/permanent`` gives your account those roles.

Exit status: 0 when the listing worked or every dead letter was replayed or
dropped, 1 when some stay or an Azure call failed, 2 on a usage error.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from typing import TYPE_CHECKING, Any, Final, Protocol, TextIO

from azure.core.exceptions import AzureError
from azure.identity import DefaultAzureCredential
from azure.servicebus import ServiceBusClient, ServiceBusSubQueue
from pydantic import ValidationError

from agents import azure
from agents.contracts.session import SessionStartRequest
from agents.intake.consumer import DEFAULT_LAB_TOPIC
from agents.ledger.errors import StoreUnavailable
from agents.ledger.ledger import IncidentLedger, SessionStartVerdict
from agents.ports import QueueSender, QueueSendError

if TYPE_CHECKING:
    from azure.servicebus import ServiceBusReceivedMessage, ServiceBusReceiver

ALERTS_QUEUE: Final = DEFAULT_LAB_TOPIC
SESSION_STARTS_QUEUE: Final = azure.DEFAULT_SESSION_START_QUEUE
RECEIVE_WAIT_SECONDS: Final = 5.0
"""How long one receive waits for a dead letter before the sub-queue counts as read."""
PEEK_PAGE: Final = 50


class Shape(StrEnum):
    ALERT = "alert notification"
    SESSION_START = "session start"
    UNRECOGNISED = "unrecognised"


class DeadLetterError(Exception):
    """A call to a dead-letter sub-queue failed. ``error_class`` names the SDK's error.

    Only the class: an Azure error message can carry a namespace or a tenant.
    """

    def __init__(self, error_class: str) -> None:
        super().__init__(f"the dead-letter sub-queue answered {error_class}")
        self.error_class = error_class


@dataclass(frozen=True)
class DeadLetter:
    """One dead-lettered message, as far as the script needs it."""

    message_id: str
    body: str
    reason: str
    """Why the queue dead-lettered it, in Service Bus's word, such as MaxDeliveryCountExceeded."""
    handle: Any = None
    """What its sub-queue settles it by; None for a message that was only peeked."""


class DeadLetterQueue(Protocol):
    """The dead-letter sub-queue of one queue."""

    def peek(self, limit: int) -> list[DeadLetter]:
        """Up to ``limit`` dead letters, oldest first, without locking any."""
        ...

    def receive(self) -> DeadLetter | None:
        """The next dead letter that is not locked, locked for this caller; None when none is."""
        ...

    def complete(self, letter: DeadLetter) -> None:
        """Remove a received dead letter for good."""
        ...


@dataclass(frozen=True)
class ReplayQueue:
    """One of the pipeline's queues: its dead letters, and the way back onto it."""

    name: str
    shape: Shape
    dead_letters: DeadLetterQueue
    sender: QueueSender


@dataclass(frozen=True)
class Settings:
    namespace: str
    cosmos_endpoint: str
    apply: bool = False
    max_items: int = 100


@dataclass(frozen=True)
class Plan:
    """What one dead letter is, and what replaying it means."""

    shape: Shape
    label: str
    resend: str | None = None
    """The body to send back to the queue; None when nothing is sent."""
    drop: bool = False
    """Remove the dead letter without sending anything."""
    action: str = ""


@dataclass
class Console:
    out: TextIO = field(default_factory=lambda: sys.stdout)
    err: TextIO = field(default_factory=lambda: sys.stderr)

    def say(self, text: str) -> None:
        print(text, file=self.out, flush=True)

    def error(self, text: str) -> None:
        print(f"replay_dead_letters: {text}", file=self.err, flush=True)


# --- Service Bus ---------------------------------------------------------------------


def _body(message: ServiceBusReceivedMessage) -> str:
    """The message's body as text; empty when it is not bytes or text."""
    raw = message.body
    try:
        data = raw if isinstance(raw, (bytes, str)) else b"".join(raw)
    except TypeError:
        return ""
    return data if isinstance(data, str) else data.decode("utf-8", errors="replace")


def _letter(message: ServiceBusReceivedMessage, *, received: bool) -> DeadLetter:
    reason = message.dead_letter_reason or ""
    return DeadLetter(
        message_id=str(message.message_id or message.sequence_number or "no ID"),
        body=_body(message),
        # Service Bus's own reasons are one word. Anything else is not printed.
        reason=reason if reason.isalnum() else "a reason not printed",
        handle=message if received else None,
    )


class ServiceBusDeadLetters:
    """DeadLetterQueue on a Service Bus receiver opened on a dead-letter sub-queue."""

    def __init__(
        self, receiver: ServiceBusReceiver, wait_seconds: float = RECEIVE_WAIT_SECONDS
    ) -> None:
        self._receiver = receiver
        self._wait_seconds = wait_seconds

    def peek(self, limit: int) -> list[DeadLetter]:
        letters: list[DeadLetter] = []
        next_sequence = 0
        try:
            while len(letters) < limit:
                page = self._receiver.peek_messages(
                    max_message_count=min(PEEK_PAGE, limit - len(letters)),
                    sequence_number=next_sequence,
                )
                if not page:
                    break
                letters += [_letter(message, received=False) for message in page]
                next_sequence = (page[-1].sequence_number or 0) + 1
        except AzureError as error:
            raise DeadLetterError(type(error).__name__) from error
        return letters

    def receive(self) -> DeadLetter | None:
        try:
            messages = self._receiver.receive_messages(
                max_message_count=1, max_wait_time=self._wait_seconds
            )
        except AzureError as error:
            raise DeadLetterError(type(error).__name__) from error
        return _letter(messages[0], received=True) if messages else None

    def complete(self, letter: DeadLetter) -> None:
        try:
            self._receiver.complete_message(letter.handle)
        except (AzureError, ValueError) as error:
            raise DeadLetterError(type(error).__name__) from error


def replay_queues(client: ServiceBusClient) -> list[ReplayQueue]:
    """The pipeline's two queues on the namespace, each with its dead-letter sub-queue."""
    return [
        ReplayQueue(
            name,
            shape,
            ServiceBusDeadLetters(
                client.get_queue_receiver(name, sub_queue=ServiceBusSubQueue.DEAD_LETTER)
            ),
            azure.queue_sender(client, name),
        )
        for name, shape in (
            (ALERTS_QUEUE, Shape.ALERT),
            (SESSION_STARTS_QUEUE, Shape.SESSION_START),
        )
    ]


# --- Replaying ------------------------------------------------------------------------


class Replayer:
    """Goes through each queue's dead letters once: lists them, or replays what it can."""

    def __init__(
        self,
        queues: Sequence[ReplayQueue],
        ledger: IncidentLedger,
        console: Console,
        *,
        apply: bool = False,
        max_items: int = 100,
    ) -> None:
        self._queues = queues
        self._ledger = ledger
        self._console = console
        self._apply = apply
        self._max_items = max_items

    def run(self) -> int:
        read = kept = locked = 0
        for queue in self._queues:
            room = self._max_items - read
            if room <= 0:
                break
            if self._apply:
                queue_read, queue_kept, queue_locked = self._replay(queue, room)
            else:
                queue_read, queue_kept, queue_locked = self._list(queue, room), 0, 0
            read, kept, locked = read + queue_read, kept + queue_kept, locked + queue_locked
        if not self._apply:
            self._console.say(
                f"{read} dead letter(s) listed; nothing was changed. "
                "Run again with --apply to replay."
            )
            return 0
        self._console.say(
            f"{read} dead letter(s) read; {read - kept} replayed or dropped; {kept} left."
        )
        if locked:
            self._console.say(
                f"{locked} more could not be read: an earlier run or another reader "
                "still holds them. Run again in a minute."
            )
        return 1 if kept or locked else 0

    def _list(self, queue: ReplayQueue, room: int) -> int:
        letters = queue.dead_letters.peek(room)
        for letter in letters:
            plan = self._plan(queue, letter)
            self._say(
                queue, letter, plan, f"would be {plan.action}" if plan.action else "would be left"
            )
        return len(letters)

    def _replay(self, queue: ReplayQueue, room: int) -> tuple[int, int, int]:
        """Replay one queue's dead letters. Return how many were read, left, and not readable."""
        # Only as many as were waiting when the run began: a replay that fails
        # again comes back here while the run goes on, and is the next run's.
        waiting = len(queue.dead_letters.peek(room))
        seen: set[str] = set()
        kept = 0
        while len(seen) < waiting:
            letter = queue.dead_letters.receive()
            # None: what is left is locked. A dead letter seen before is one
            # this run left, whose lock ran out: everything after it was read.
            if letter is None or letter.message_id in seen:
                break
            seen.add(letter.message_id)
            plan = self._plan(queue, letter)
            done, result = self._settle(queue, letter, plan)
            kept += 0 if done else 1
            self._say(queue, letter, plan, result)
        return len(seen), kept, waiting - len(seen)

    def _plan(self, queue: ReplayQueue, letter: DeadLetter) -> Plan:
        """Tell what a dead letter is and what to do with it. Reads the ledger, changes nothing."""
        if queue.shape is Shape.ALERT:
            return _alert_plan(queue, letter)
        try:
            request = SessionStartRequest.model_validate_json(letter.body)
        except ValidationError:
            return Plan(Shape.UNRECOGNISED, "not a session start")
        label = f"incident {request.incident_id}"
        if request.service is None:
            # The starter refuses a request that names no service, so sending
            # it back would only dead-letter it again.
            return Plan(Shape.UNRECOGNISED, f"{label}, with no service")
        try:
            verdict = self._ledger.session_start_check(request.incident_id, request.service)
        except StoreUnavailable as error:
            return Plan(Shape.SESSION_START, f"{label}; the ledger answered {error.last_error}")
        if verdict is not SessionStartVerdict.ALLOWED:
            return Plan(Shape.SESSION_START, label, drop=True, action=f"dropped: {verdict}")
        return Plan(
            Shape.SESSION_START, label, resend=letter.body, action=f"sent back to {queue.name}"
        )

    def _settle(self, queue: ReplayQueue, letter: DeadLetter, plan: Plan) -> tuple[bool, str]:
        """Send the replay, then remove the dead letter. Return whether it is done, and how."""
        if plan.resend is None and not plan.drop:
            return False, "left"
        if plan.resend is not None:
            try:
                queue.sender.send(plan.resend)
            except QueueSendError as error:
                return False, f"not sent back ({error.error_class}); left"
        try:
            queue.dead_letters.complete(letter)
        except DeadLetterError as error:
            # Sent, or decided, and still there: the next run does it again,
            # which recording an alert and checking a session start both allow.
            return False, f"{plan.action}, but not removed ({error.error_class}); left"
        return True, plan.action

    def _say(self, queue: ReplayQueue, letter: DeadLetter, plan: Plan, result: str) -> None:
        self._console.say(
            f"{queue.name}: {letter.message_id}: {plan.shape} ({plan.label}), "
            f"dead-lettered for {letter.reason}: {result}"
        )


def _alert_plan(queue: ReplayQueue, letter: DeadLetter) -> Plan:
    """An alert notification goes back as it is, when it is the JSON object the intake enqueues."""
    try:
        document = json.loads(letter.body)
    except ValueError:
        return Plan(Shape.UNRECOGNISED, "not JSON")
    if not isinstance(document, dict):
        return Plan(Shape.UNRECOGNISED, "not an object")
    return Plan(
        Shape.ALERT,
        "as the intake accepted it",
        resend=letter.body,
        action=f"sent back to {queue.name}",
    )


# --- Command line ---------------------------------------------------------------------


def parse_args(argv: Sequence[str] | None, environ: Mapping[str, str]) -> Settings:
    parser = argparse.ArgumentParser(
        description="List the dead letters of the pipeline's two queues, and with --apply "
        "replay them once their cause is fixed. Safe to run again."
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="replay and remove; without it the dead letters are only listed",
    )
    parser.add_argument(
        "--namespace",
        default=environ.get("SERVICE_BUS_NAMESPACE", "").strip(),
        help="the Service Bus namespace's host name (default: SERVICE_BUS_NAMESPACE)",
    )
    parser.add_argument(
        "--cosmos-endpoint",
        default=environ.get("COSMOS_ENDPOINT", "").strip(),
        help="the incident ledger's endpoint (default: COSMOS_ENDPOINT)",
    )
    parser.add_argument(
        "--max-items", type=int, default=100, help="stop after this many dead letters"
    )
    args = parser.parse_args(argv)
    if not args.namespace or not args.cosmos_endpoint:
        parser.error(
            "give --namespace and --cosmos-endpoint, "
            "or set SERVICE_BUS_NAMESPACE and COSMOS_ENDPOINT"
        )
    if args.max_items < 1:
        parser.error("--max-items must be 1 or more")
    return Settings(args.namespace, args.cosmos_endpoint, args.apply, args.max_items)


def main(
    argv: Sequence[str] | None = None,
    *,
    environ: Mapping[str, str] | None = None,
    queues: Sequence[ReplayQueue] | None = None,
    ledger: IncidentLedger | None = None,
    console: Console | None = None,
) -> int:
    """List or replay the dead letters and return the exit status.

    ``queues`` and ``ledger`` stand in for Azure in the tests; left out, the
    script signs in and opens the real ones.
    """
    environ = os.environ if environ is None else environ
    settings = parse_args(argv, environ)
    console = console or Console()
    client: ServiceBusClient | None = None
    try:
        if queues is None or ledger is None:
            credential = DefaultAzureCredential()
            client = azure.service_bus({"SERVICE_BUS_NAMESPACE": settings.namespace}, credential)
            queues = replay_queues(client)
            store = azure.ledger_store(
                {**environ, "COSMOS_ENDPOINT": settings.cosmos_endpoint}, credential
            )
            ledger = IncidentLedger(store)
        replayer = Replayer(
            queues, ledger, console, apply=settings.apply, max_items=settings.max_items
        )
        return replayer.run()
    except DeadLetterError as error:
        console.error(f"reading the dead letters failed: {error.error_class}")
    except AzureError as error:
        console.error(f"an Azure call failed: {type(error).__name__}")
    finally:
        if client is not None:
            client.close()
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
