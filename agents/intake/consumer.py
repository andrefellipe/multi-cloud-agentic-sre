"""EventIntake's consumer (LC2b): turns each alert on the lab topic into an incident change (W1).

The webhook (:mod:`agents.intake.webhook`) puts every Azure Monitor notification,
unchanged, on the Service Bus queue ``alerts``, the lab topic (LC1). Azure Monitor
sends one notification per alert. For each message, the consumer:

1. records ``received_at``, and discards a message that came from any queue other
   than the lab topic, logging and counting it (BR1.1);
2. reads the notification: one that is not in the common alert schema fails with
   ``invalid_payload`` (BR1.2), and so does an alert without its start time, its
   rule or one of its five labels (BR1.3);
3. normalizes the alert to what the skeleton keeps, with its derived fingerprint
   (BR1.4 to BR1.7, BR2.1), and applies it with one ledger write (BR2.2 to BR4.6).
   An alert the incident store does not take after the ledger's attempts fails
   with ``store_unavailable`` (BR6.1), and any other error with
   ``unexpected_error`` (BR6.2);
4. hands the session request the ledger recorded to the queue ``session-starts``,
   and moves on: it never calls the hosted agent or waits for a session (PD-1).

How a failed message is kept (REQ-140.1). A Python function on Azure Functions
cannot dead-letter or complete a Service Bus message itself: the host completes
the message when the function returns and abandons it when the function raises,
and Service Bus moves it to the queue's dead-letter sub-queue (LC8) at the
maximum delivery count. So :meth:`IntakeConsumer.handle` raises
:class:`MessageNotProcessedError` for every failure above. The message goes to
the dead-letter sub-queue whole and unchanged after its last delivery, which
replays through the same queue; the reason is in the log line and in the
``AlertsDeadLettered`` metric of that last delivery, not on the message. An alert
that was applied before a later failure is a duplicate on redelivery and changes
nothing (BR2.2).

A session request the queue ``session-starts`` does not take cannot be parked
anywhere by this code, and redelivering the alert would not ask again (the
request is already recorded). It is logged and counted, the message completes,
and the recovery sweep asks again once the 120-second window has passed (BR2.5,
BR4.5).

Logs and metrics follow OD-2 and OD-3: no message body, label or URL is ever
logged, only the first 12 characters of an alert's key.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Mapping
from datetime import datetime
from typing import Final

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from agents.contracts.alert import AlertRecord, CommonAlert, CommonAlertNotification
from agents.contracts.common import NonEmptyStr, utc_now
from agents.contracts.dead_letter import DeadLetterKind, DeadLetterReason
from agents.contracts.session import SessionStartRequest
from agents.contracts.settings import SettingsError, SkeletonSettings
from agents.ledger.errors import StoreUnavailable
from agents.ledger.ledger import AppliedAlert, ApplyOutcome, IncidentLedger
from agents.ports import QueueSender, QueueSendError
from agents.telemetry import Telemetry

DEFAULT_LAB_TOPIC: Final = "alerts"
DEFAULT_MAX_DELIVERY_COUNT: Final = 3
"""SC-3: the queue's maximum delivery count. The consumer needs it only to know
which delivery is the last, so that a dead-lettered alert is counted once."""


class ConsumerSettings(BaseModel):
    """What the consumer is wired to, read from its environment at start-up."""

    model_config = ConfigDict(frozen=True)

    lab_topic: NonEmptyStr = DEFAULT_LAB_TOPIC
    max_delivery_count: int = Field(default=DEFAULT_MAX_DELIVERY_COUNT, ge=1)
    skeleton: SkeletonSettings = Field(default_factory=SkeletonSettings)

    @classmethod
    def from_environ(cls, environ: Mapping[str, str]) -> ConsumerSettings:
        """Read ``ALERTS_QUEUE`` and ``ALERTS_MAX_DELIVERY_COUNT``; both have defaults."""
        values: dict[str, object] = {"skeleton": SkeletonSettings.from_environ(environ)}
        if environ.get("ALERTS_QUEUE", "").strip():
            values["lab_topic"] = environ["ALERTS_QUEUE"].strip()
        if environ.get("ALERTS_MAX_DELIVERY_COUNT", "").strip():
            values["max_delivery_count"] = environ["ALERTS_MAX_DELIVERY_COUNT"].strip()
        try:
            return cls.model_validate(values)
        except ValidationError as error:
            raise SettingsError("ALERTS_MAX_DELIVERY_COUNT must be a whole number") from error


class MessageNotProcessedError(Exception):
    """The message was not handled, so the host must abandon it (REQ-140.1).

    Service Bus delivers it again, and dead-letters it at the maximum delivery
    count. The text names the reason only, never the content.
    """

    def __init__(
        self, kind: DeadLetterKind, reason: DeadLetterReason, *, last_delivery: bool
    ) -> None:
        super().__init__(f"{kind.value} not processed: {reason.value}")
        self.kind = kind
        self.reason = reason
        self.last_delivery = last_delivery


def _text(body: bytes | str) -> str:
    return body.decode("utf-8") if isinstance(body, bytes) else body


class IntakeConsumer:
    """EventIntake's alert path (W1), one Service Bus message at a time."""

    def __init__(
        self,
        settings: ConsumerSettings,
        ledger: IncidentLedger,
        session_starts: QueueSender,
        *,
        telemetry: Telemetry | None = None,
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        self._settings = settings
        self._ledger = ledger
        self._session_starts = session_starts
        self._telemetry = telemetry or Telemetry("intake")
        self._clock = clock

    def handle(self, body: bytes | str, *, queue: str, delivery_count: int = 1) -> dict[str, int]:
        """Process one message, and return what was done.

        ``queue`` is the queue the trigger read it from, and ``delivery_count``
        Service Bus's count for this delivery, starting at 1. Raises
        MessageNotProcessedError when the message must be delivered again or
        dead-lettered.
        """
        received_at = self._clock()
        counts: Counter[str] = Counter()
        if queue != self._settings.lab_topic:
            counts["rejected"] += 1
            self._telemetry.count("NotificationsRejected")
            self._telemetry.log(
                "notification from another topic discarded",
                level="WARNING",
                outcome="rejected",
                reason="wrong_topic",
            )
            return dict(counts)
        first_delivery = delivery_count <= 1
        try:
            notification = CommonAlertNotification.model_validate_json(_text(body))
        except (ValidationError, UnicodeDecodeError):
            raise self._failed(
                DeadLetterKind.ALERT_NOTIFICATION, DeadLetterReason.INVALID_PAYLOAD, delivery_count
            ) from None
        counts["alerts"] += 1
        if first_delivery:
            self._telemetry.count("AlertsReceived")
        try:
            alert = AlertRecord.from_common_alert(
                CommonAlert.from_notification(notification), received_at
            )
        except ValidationError:
            raise self._failed(
                DeadLetterKind.ALERT, DeadLetterReason.INVALID_PAYLOAD, delivery_count
            ) from None
        applied = self._apply(alert, received_at, delivery_count)
        self._record(counts, alert, applied)
        if applied.session_start is not None:
            self._hand_off(counts, applied.session_start)
        return dict(sorted(counts.items()))

    def _apply(
        self, alert: AlertRecord, received_at: datetime, delivery_count: int
    ) -> AppliedAlert:
        try:
            return self._ledger.apply_alert(alert, received_at)
        except StoreUnavailable as error:
            raise self._failed(
                DeadLetterKind.ALERT,
                DeadLetterReason.STORE_UNAVAILABLE,
                delivery_count,
                key_prefix=alert.key_prefix,
                error_class=error.last_error,
            ) from error
        except Exception as error:  # BR6.2: the alert is kept, whatever failed.
            self._telemetry.count("IntakeErrors")
            raise self._failed(
                DeadLetterKind.ALERT,
                DeadLetterReason.UNEXPECTED_ERROR,
                delivery_count,
                key_prefix=alert.key_prefix,
                error_class=type(error).__name__,
            ) from error

    def _record(self, counts: Counter[str], alert: AlertRecord, applied: AppliedAlert) -> None:
        counts[applied.outcome.value] += 1
        if applied.outcome is ApplyOutcome.DUPLICATE:
            self._telemetry.count("AlertsDuplicate")
        if applied.outcome is ApplyOutcome.CREATED:
            self._telemetry.count("IncidentsCreated")
        if applied.alert_to_record_seconds is not None:
            self._telemetry.seconds("AlertToRecordSeconds", applied.alert_to_record_seconds)
        self._telemetry.log(
            "alert applied",
            outcome=applied.outcome.value,
            incident_id=applied.incident_id,
            key_prefix=alert.key_prefix,
        )
        if applied.released_incident_id is not None:
            counts["released"] += 1
            self._telemetry.log(
                "stale session released",
                level="WARNING",
                outcome="escalated",
                reason="session_lost",
                incident_id=applied.released_incident_id,
            )

    def _hand_off(self, counts: Counter[str], request: SessionStartRequest) -> None:
        """PD-1: put the request on the session-start queue, and move on."""
        try:
            self._session_starts.send(request.model_dump_json())
        except QueueSendError as error:
            counts["session_starts_failed"] += 1
            self._telemetry.count("SessionStartFailures")
            self._telemetry.log(
                "session start not handed off; the recovery sweep asks again",
                level="ERROR",
                outcome="failed",
                reason=DeadLetterReason.SESSION_START_FAILED,
                incident_id=request.incident_id,
                error_class=error.error_class,
            )
            return
        counts["session_starts"] += 1
        self._telemetry.log(
            "session start handed off", outcome="session_requested", incident_id=request.incident_id
        )

    def _failed(
        self,
        kind: DeadLetterKind,
        reason: DeadLetterReason,
        delivery_count: int,
        *,
        key_prefix: str | None = None,
        error_class: str | None = None,
    ) -> MessageNotProcessedError:
        """Log the failure, count it on the last delivery, and build the error to raise."""
        last = delivery_count >= self._settings.max_delivery_count
        if last:
            self._telemetry.count("AlertsDeadLettered", reason=reason)
        self._telemetry.log(
            "message not processed; the queue dead-letters it"
            if last
            else "message not processed; the queue delivers it again",
            level="ERROR",
            outcome="dead_lettered" if last else "retry",
            reason=reason,
            key_prefix=key_prefix,
            error_class=error_class,
            attempt=delivery_count,
        )
        return MessageNotProcessedError(kind, reason, last_delivery=last)
