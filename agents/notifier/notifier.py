"""Notifier: the one Slack message of Phase 1, the dead-letter notice (W4, contract C7).

The alert rule "Dead letters waiting" fires when a dead-letter sub-queue (LC8)
goes from empty to holding messages; its action group ``ag-ops`` (LC10) calls
this function with the alert in Azure Monitor's common alert schema. For each
call, the notifier:

1. checks that it is that rule, firing, and drops anything else with a log line:
   every operations alert reaches ``ag-ops``, and only this one has a template;
2. builds the fixed notice: the queue's label and the dead-letter count, both
   taken from the alert itself. The count is the metric value that fired the
   rule, and the label is the alert's queue dimension, used only when it is one
   of the configured queue names. The oldest item's age is left out: the metric
   does not give it (infrastructure design, deviation on SD-1). No text from any
   message, alert or dead-lettered item goes into it (BR6.3, ADR-006);
3. reads the Slack webhook URL from Key Vault at that moment, and keeps it only
   for this send: it is never logged, traced or stored (BR6.4);
4. posts the notice, with 3 attempts and capped backoff; when every attempt
   fails, it logs the failure and returns without raising. The alert stays
   fired in Azure Monitor, and the action group's email still arrives (BR6.5).

Azure Monitor notifies once when the rule fires, so this is one notice per
firing. A notice lost to a Slack outage is not repeated; the runbook's
dead-letter check after each demo covers that (RD-1, OD-4).
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Final

import httpx
from pydantic import BaseModel, ConfigDict, Field

from agents.contracts.common import NonEmptyStr, to_utc_millis, utc_now
from agents.contracts.notify import PHASE_1_KINDS, DeadLetterNotice, NotifyKind, NotifyRequest
from agents.contracts.settings import SkeletonSettings, require_setting
from agents.ports import SecretReader, SecretReadError
from agents.telemetry import Telemetry

DEFAULT_WEBHOOK_SECRET: Final = "slack-webhook-url"  # noqa: S105 - a secret's name, not a secret
DEFAULT_QUEUE_LABELS: Final = ("alerts", "session-starts")
UNKNOWN_QUEUE_LABEL: Final = "a dead-letter sub-queue"
QUEUE_DIMENSION: Final = "EntityName"
POST_TIMEOUT_SECONDS: Final = 5.0
BACKOFF_BASE_SECONDS: Final = 1.0
BACKOFF_CAP_SECONDS: Final = 4.0
"""RD-1: posts are retried after 1 s, then 2 s, capped at 4 s."""
REPLAY_TOOL: Final = "tools/lab/replay_dead_letters.py"
FIRED: Final = "Fired"

SENT: Final = "sent"
FAILED: Final = "failed"
IGNORED: Final = "ignored"

# BR6.4: these libraries log request URLs (httpx at INFO, the Azure SDK's HTTP
# logging policy at INFO). Whatever level the function's logging is set to, they
# never get to.
for _library in ("httpx", "httpcore", "azure", "urllib3"):
    logging.getLogger(_library).setLevel(logging.WARNING)


class NotifierSettings(BaseModel):
    """What the notifier is wired to, read from its environment at start-up."""

    model_config = ConfigDict(frozen=True)

    dead_letter_alert_rule: NonEmptyStr
    webhook_secret_name: NonEmptyStr = DEFAULT_WEBHOOK_SECRET
    queue_labels: tuple[NonEmptyStr, ...] = DEFAULT_QUEUE_LABELS
    skeleton: SkeletonSettings = Field(default_factory=SkeletonSettings)

    @classmethod
    def from_environ(cls, environ: Mapping[str, str]) -> NotifierSettings:
        """Read the settings; a missing one stops start-up with an error naming it."""
        labels = tuple(
            part.strip()
            for part in environ.get("DEAD_LETTER_QUEUE_LABELS", "").split(",")
            if part.strip()
        )
        return cls(
            dead_letter_alert_rule=require_setting(environ, "DEAD_LETTER_ALERT_RULE"),
            webhook_secret_name=environ.get("SLACK_WEBHOOK_SECRET_NAME", "").strip()
            or DEFAULT_WEBHOOK_SECRET,
            queue_labels=labels or DEFAULT_QUEUE_LABELS,
            skeleton=SkeletonSettings.from_environ(environ),
        )


def _plural(count: int, word: str) -> str:
    return f"{count} {word}" if count == 1 else f"{count} {word}s"


def render_dead_letter_notice(notice: DeadLetterNotice) -> str:
    """The fixed template of ``dead_letter_alert`` (BR6.3). Every value is a number or config."""
    if notice.message_count is None:
        count = "item count unknown"
    else:
        count = _plural(notice.message_count, "item")
    if notice.oldest_age_minutes is None:
        age = ""
    elif notice.oldest_age_minutes == 0:
        age = "; the oldest is under a minute old"
    else:
        age = f"; the oldest is about {_plural(notice.oldest_age_minutes, 'minute')} old"
    raised = notice.raised_at.strftime("%Y-%m-%d %H:%M")
    return (
        f":warning: Dead letters are waiting in {notice.queue_label}: {count}{age}."
        f" Raised {raised} UTC. Nothing is lost: once the cause is fixed,"
        f" replay them with {REPLAY_TOOL}."
    )


@dataclass(frozen=True)
class OperationsAlert:
    """What the notifier reads from an operations alert: rule, condition, queue, count, time."""

    rule: str
    condition: str
    queue: str | None
    count: int | None
    fired_at: datetime | None


def read_alert(body: bytes | str) -> OperationsAlert | None:
    """Read one common-schema notification of a metric alert, or return None."""
    try:
        document = json.loads(body)
    except (ValueError, UnicodeDecodeError):
        return None
    data = document.get("data") if isinstance(document, dict) else None
    if not isinstance(data, dict):
        return None
    essentials = data.get("essentials")
    if not isinstance(essentials, dict):
        return None
    rule, condition = essentials.get("alertRule"), essentials.get("monitorCondition")
    if not isinstance(rule, str) or not isinstance(condition, str):
        return None
    queue, count = _queue_and_count(data.get("alertContext"))
    return OperationsAlert(rule, condition, queue, count, _instant(essentials.get("firedDateTime")))


def _queue_and_count(context: Any) -> tuple[str | None, int | None]:
    """The queue dimension and the highest metric value among the alert's criteria."""
    condition = context.get("condition") if isinstance(context, dict) else None
    criteria = condition.get("allOf") if isinstance(condition, dict) else None
    queue: str | None = None
    count: int | None = None
    for criterion in criteria if isinstance(criteria, list) else []:
        if not isinstance(criterion, dict):
            continue
        value = criterion.get("metricValue")
        if isinstance(value, int | float) and not isinstance(value, bool) and value >= 0:
            count = max(count or 0, int(value))
        dimensions = criterion.get("dimensions")
        for dimension in dimensions if isinstance(dimensions, list) else []:
            if (
                isinstance(dimension, dict)
                and dimension.get("name") == QUEUE_DIMENSION
                and isinstance(dimension.get("value"), str)
            ):
                queue = dimension["value"]
    return queue, count


def _instant(raw: object) -> datetime | None:
    if not isinstance(raw, str):
        return None
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError:
        return None
    return to_utc_millis(parsed) if parsed.tzinfo is not None else None


class Notifier:
    """The Notifier of Phase 1: dead-letter notices only (contract C7, ADR-006)."""

    def __init__(
        self,
        settings: NotifierSettings,
        *,
        secrets: SecretReader,
        http: httpx.Client,
        telemetry: Telemetry | None = None,
        clock: Callable[[], datetime] = utc_now,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._settings = settings
        self._secrets = secrets
        self._http = http
        self._telemetry = telemetry or Telemetry("notifier")
        self._clock = clock
        self._sleep = sleep

    def handle(self, body: bytes | str) -> str:
        """Send the notice of one operations alert: ``sent``, ``failed`` or ``ignored``.

        Never raises (BR6.5).
        """
        try:
            return self._handle(body)
        except Exception as error:  # BR6.5: a failed notice never breaks the caller.
            self._failure("notice failed", "unexpected_error", error_class=type(error).__name__)
            return FAILED

    def notify(self, request: NotifyRequest) -> bool:
        """C7 in Phase 1: post one fixed-template notice; True when sent. Never raises."""
        if request.kind not in PHASE_1_KINDS or request.dead_letter is None:
            self._failure(
                "notice refused: Phase 1 sends dead-letter notices only", "kind_not_in_phase_1"
            )
            return False
        text = render_dead_letter_notice(request.dead_letter)
        url = self._webhook_url()
        return url is not None and self._post(url, text)

    def _handle(self, body: bytes | str) -> str:
        alert = read_alert(body)
        expected = self._settings.dead_letter_alert_rule
        if alert is None or alert.rule != expected or alert.condition != FIRED:
            self._telemetry.log("operations alert without a template dropped", outcome=IGNORED)
            return IGNORED
        known = alert.queue is not None and alert.queue in self._settings.queue_labels
        notice = DeadLetterNotice(
            queue_label=alert.queue if known and alert.queue else UNKNOWN_QUEUE_LABEL,
            message_count=alert.count,
            oldest_age_minutes=None,
            raised_at=alert.fired_at or self._clock(),
        )
        sent = self.notify(NotifyRequest(kind=NotifyKind.DEAD_LETTER_ALERT, dead_letter=notice))
        return SENT if sent else FAILED

    def _webhook_url(self) -> str | None:
        """BR6.4: the webhook URL, read from Key Vault now, held only for this send."""
        try:
            url = self._secrets.read(self._settings.webhook_secret_name).strip()
        except SecretReadError as error:
            self._failure(
                "notice not sent: the webhook secret could not be read",
                "secret_unavailable",
                error_class=error.error_class,
            )
            return None
        if not url.startswith("https://"):
            self._failure(
                "notice not sent: the webhook secret is not an https URL", "secret_invalid"
            )
            return None
        return url

    def _post(self, url: str, text: str) -> bool:
        """BR6.5: up to ``notifier_attempts`` posts, 1 s then 2 s apart, capped at 4 s."""
        attempts = self._settings.skeleton.notifier_attempts
        for attempt in range(1, attempts + 1):
            try:
                response = self._http.post(url, json={"text": text}, timeout=POST_TIMEOUT_SECONDS)
            except httpx.HTTPError as error:
                failure = type(error).__name__
            else:
                if response.is_success:
                    self._telemetry.count("NoticesSent")
                    self._telemetry.log("notice sent", outcome=SENT, attempt=attempt)
                    return True
                failure = f"HTTP{response.status_code}"
            self._telemetry.log(
                "notice post failed",
                level="WARNING",
                outcome="retry",
                error_class=failure,
                attempt=attempt,
            )
            if attempt < attempts:
                self._sleep(min(BACKOFF_CAP_SECONDS, BACKOFF_BASE_SECONDS * 2 ** (attempt - 1)))
        self._failure(
            "notice not sent after every attempt; the alert stays fired in Azure Monitor",
            "post_failed",
            attempt=attempts,
        )
        return False

    def _failure(
        self,
        message: str,
        reason: str,
        *,
        error_class: str | None = None,
        attempt: int | None = None,
    ) -> None:
        self._telemetry.count("NoticeFailures")
        self._telemetry.log(
            message,
            level="ERROR",
            outcome=FAILED,
            reason=reason,
            error_class=error_class,
            attempt=attempt,
        )
