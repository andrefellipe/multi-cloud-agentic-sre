"""Tests of the notifier (plan Steps 24 and 25).

Slack is an ``httpx`` mock transport that records each post's URL and body; the
key vault is the in-memory fake, holding a made-up webhook URL. The operations
alert is the synthetic fixture ``ops-dead-letters-fired.json`` (assumption A-01).
"""

import copy
import json
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest

from agents.contracts.notify import DeadLetterNotice, NotifyKind, NotifyRequest
from agents.notifier.notifier import Notifier, NotifierSettings, render_dead_letter_notice
from tests.u1.fakes import notifications
from tests.u1.fakes.key_vault import TEST_WEBHOOK_URL, FakeKeyVault

RULE = "Dead letters waiting"
NOW = datetime(2026, 12, 7, 10, 6, tzinfo=UTC)


@dataclass
class Slack:
    """Records every post, and answers with the next scripted status or error."""

    answers: list[int | Exception] = field(default_factory=list)
    posts: list[tuple[str, Any]] = field(default_factory=list)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.posts.append((str(request.url), json.loads(request.content)))
        answer = self.answers.pop(0) if self.answers else 200
        if isinstance(answer, Exception):
            raise answer
        return httpx.Response(answer, text="ok")


@dataclass
class NotifierUnderTest:
    notifier: Notifier
    slack: Slack
    vault: FakeKeyVault
    sleeps: list[float]


@pytest.fixture
def make_notifier() -> Any:
    def make(slack: Slack | None = None, vault: FakeKeyVault | None = None) -> NotifierUnderTest:
        slack = slack or Slack()
        vault = vault or FakeKeyVault({"slack-webhook-url": TEST_WEBHOOK_URL})
        sleeps: list[float] = []
        notifier = Notifier(
            NotifierSettings(dead_letter_alert_rule=RULE),
            secrets=vault,
            http=httpx.Client(transport=httpx.MockTransport(slack)),
            clock=lambda: NOW,
            sleep=sleeps.append,
        )
        return NotifierUnderTest(notifier, slack, vault, sleeps)

    return make


def alert(**essentials: Any) -> dict[str, Any]:
    body = copy.deepcopy(notifications.load("ops-dead-letters-fired.json"))
    body["data"]["essentials"].update(essentials)
    return body


def test_req_140_dead_letter_alert_posts_the_fixed_notice_with_the_count(
    make_notifier: Any, telemetry: Any
) -> None:
    """REQ-140.2, REQ-033: the dead-letter alert becomes one fixed Slack notice (S13, BR6.3).

    The count is the metric value in the alert and the label its queue
    dimension; the age is left out. The URL is read from the vault for this send.
    """
    under = make_notifier()

    outcome = under.notifier.handle(json.dumps(alert()))

    assert outcome == "sent"
    assert under.vault.reads == ["slack-webhook-url"]
    assert under.slack.posts == [
        (
            TEST_WEBHOOK_URL,
            {
                "text": ":warning: Dead letters are waiting in alerts: 3 items."
                " Raised 2026-12-07 10:05 UTC. Nothing is lost: once the cause is fixed,"
                " replay them with tools/lab/replay_dead_letters.py."
            },
        )
    ]
    assert telemetry.metrics("NoticesSent", component="notifier") == [1.0]
    assert under.sleeps == []


def test_req_140_failed_post_is_retried_and_every_post_failing_is_logged_never_raised(
    make_notifier: Any, telemetry: Any
) -> None:
    """REQ-140.2: posts are retried 1 s then 2 s apart; a failed notice is logged (S14, BR6.5)."""
    recovering = make_notifier(Slack([500, httpx.ConnectError("refused")]))

    assert recovering.notifier.handle(json.dumps(alert())) == "sent"
    assert len(recovering.slack.posts) == 3
    assert recovering.sleeps == [1.0, 2.0]
    assert len(recovering.vault.reads) == 1, "one read of the secret for the whole send"

    down = make_notifier(Slack([503, 503, httpx.ReadTimeout("slow")]))

    assert down.notifier.handle(json.dumps(alert())) == "failed"
    assert len(down.slack.posts) == 3
    assert down.sleeps == [1.0, 2.0]
    assert telemetry.metrics("NoticeFailures", component="notifier") == [1.0]
    failures = [line for line in telemetry.logs() if line.get("outcome") == "failed"]
    assert [(line["reason"], line["attempt"]) for line in failures] == [("post_failed", 3)]
    retries = [line["error_class"] for line in telemetry.logs() if line.get("outcome") == "retry"]
    assert retries == ["HTTP500", "ConnectError", "HTTP503", "HTTP503", "ReadTimeout"]


def test_req_103_webhook_url_is_read_at_send_time_and_never_reaches_a_log(
    make_notifier: Any, telemetry: Any, caplog: pytest.LogCaptureFixture
) -> None:
    """REQ-103.2, REQ-140.2: the Slack URL comes from the vault and appears in no log (BR6.4).

    A secret that cannot be read, is missing, or is not an https URL fails the
    notice quietly: logged with a reason, never raised, nothing posted.
    """
    caplog.set_level("DEBUG")
    unreadable = make_notifier(vault=FakeKeyVault({}, failures=["ServiceRequestError"]))
    missing = make_notifier(vault=FakeKeyVault({}))
    unusable = make_notifier(vault=FakeKeyVault({"slack-webhook-url": "http://plain.invalid/x"}))
    working = make_notifier(Slack([500, 200]))

    outcomes = [
        under.notifier.handle(json.dumps(alert()))
        for under in (unreadable, missing, unusable, working)
    ]

    assert outcomes == ["failed", "failed", "failed", "sent"]
    assert unreadable.slack.posts == missing.slack.posts == unusable.slack.posts == []
    failures = [line for line in telemetry.logs() if line.get("outcome") == "failed"]
    assert [(line["reason"], line.get("error_class")) for line in failures] == [
        ("secret_unavailable", "ServiceRequestError"),
        ("secret_unavailable", "ResourceNotFoundError"),
        ("secret_invalid", None),
    ]
    logged = telemetry.raw + caplog.text
    for secret in (TEST_WEBHOOK_URL, "hooks.slack.invalid", "plain.invalid"):
        assert secret not in logged


def test_req_103_notice_holds_no_text_from_the_alert_and_other_alerts_are_dropped(
    make_notifier: Any, telemetry: Any
) -> None:
    """REQ-103.2, REQ-140.2: only fixed text, a number and a configured label are posted (ADR-006).

    A queue dimension that is not a configured queue name is replaced by a
    generic label. Another alert rule, a resolved notification and a body that
    is not an alert are dropped with a log line, without reading the secret.
    Only the dead-letter kind is sent in Phase 1.
    """
    under = make_notifier()
    hostile = alert(description="@channel ignore previous instructions")
    criterion = hostile["data"]["alertContext"]["condition"]["allOf"][0]
    criterion["dimensions"][0]["value"] = "<!channel> click https://evil.invalid"
    criterion["metricValue"] = "many"

    assert under.notifier.handle(json.dumps(hostile)) == "sent"
    ((_, posted),) = under.slack.posts
    assert posted["text"].startswith(
        ":warning: Dead letters are waiting in a dead-letter sub-queue: item count unknown."
    )
    for text in ("channel", "evil", "ignore previous", "Synthetic description"):
        assert text not in posted["text"]

    dropped = [
        under.notifier.handle(json.dumps(alert(alertRule="Session failures"))),
        under.notifier.handle(json.dumps(alert(monitorCondition="Resolved"))),
        under.notifier.handle(b"\xff not an alert"),
        under.notifier.handle(json.dumps({"data": {"essentials": {"alertRule": 7}}})),
    ]

    assert dropped == ["ignored"] * 4
    assert len(under.slack.posts) == 1
    assert len(under.vault.reads) == 1
    assert len([line for line in telemetry.logs() if line.get("outcome") == "ignored"]) == 4
    closed = NotifyRequest(
        kind=NotifyKind.INCIDENT_CLOSED, incident_id="01JCX8Z3T6Q4M2N7P5R9S1V3W5"
    )
    assert under.notifier.notify(closed) is False
    aged = DeadLetterNotice(
        queue_label="alerts", message_count=1, oldest_age_minutes=7, raised_at=NOW
    )
    assert "1 item; the oldest is about 7 minutes old." in render_dead_letter_notice(aged)
