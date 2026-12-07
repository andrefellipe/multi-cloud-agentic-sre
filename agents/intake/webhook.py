"""EventIntake's webhook (LC2a): admits an Azure Monitor notification and enqueues it.

The webhook does two things and nothing else (PD-3):

1. it asks the gate (:mod:`agents.secure_webhook`, SD-2) whether the call carries
   a valid Entra token for this app registration and names one of our alert
   rules, and answers 401, 403 or 503 when it does not;
2. it puts the notification, unchanged, on the Service Bus queue ``alerts`` (the
   lab topic, LC1), and answers 202 only after the queue took it. When the queue
   does not take it, the answer is 503 and the action group calls again
   (contract C1, REQ-140.1).

An empty body is answered 400 and one over 200 kB 413: there is nothing to keep
in the first, and the queue cannot hold the second (a common-schema notification
is a few kB). It never reads the alert, writes the incident store or logs the body.
"""

from __future__ import annotations

from dataclasses import dataclass

from agents.ports import QueueSender, QueueSendError
from agents.secure_webhook import SecureWebhookGate
from agents.telemetry import Telemetry

MAX_BODY_BYTES = 200_000
"""Below the 256 KB a Service Bus Standard message may hold, headers included."""


@dataclass(frozen=True)
class WebhookAnswer:
    status_code: int
    outcome: str


class AlertWebhook:
    def __init__(
        self,
        gate: SecureWebhookGate,
        alerts: QueueSender,
        *,
        telemetry: Telemetry | None = None,
    ) -> None:
        self._gate = gate
        self._alerts = alerts
        self._telemetry = telemetry or Telemetry("webhook")

    def handle(self, authorization: str | None, body: bytes) -> WebhookAnswer:
        """Answer one call. Never raises for a refused call or a failed enqueue."""
        verdict = self._gate.admit(authorization, body)
        if verdict.refusal is not None:
            return WebhookAnswer(verdict.status_code, verdict.refusal.value)
        if not body or len(body) > MAX_BODY_BYTES:
            self._telemetry.count("WebhookCallsRefused")
            self._telemetry.log(
                "notification refused for its size",
                level="WARNING",
                outcome="rejected",
                reason="empty_body" if not body else "body_too_large",
            )
            return WebhookAnswer(400 if not body else 413, "rejected")
        try:
            # A body that is not UTF-8 is still kept: the consumer cannot read it
            # and the queue dead-letters it for a person to look at (BR1.2).
            self._alerts.send(body.decode("utf-8", errors="replace"))
        except QueueSendError as error:
            self._telemetry.count("EnqueueFailures")
            self._telemetry.log(
                "notification not enqueued; the caller retries",
                level="ERROR",
                outcome="failed",
                reason="enqueue_failed",
                error_class=error.error_class,
            )
            return WebhookAnswer(503, "enqueue_failed")
        self._telemetry.count("NotificationsEnqueued")
        self._telemetry.log("notification enqueued", outcome="enqueued")
        return WebhookAnswer(202, "enqueued")
