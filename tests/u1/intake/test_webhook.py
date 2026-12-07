"""Tests of the secure-webhook gate and the alert webhook (plan Steps 26 and 27).

Tokens are signed at test time with generated keys (``tests/u1/fakes/tokens``);
the queue is the in-memory Service Bus fake. The clock is fixed, so a token's
validity period is checked against it and not against the real time.
"""

import json
from typing import Any

import jwt
import pytest

from agents.contracts.settings import SettingsError
from agents.intake.webhook import MAX_BODY_BYTES, AlertWebhook
from agents.secure_webhook import (
    EntraSigningKeys,
    GateSettings,
    KeysUnavailableError,
    SecureWebhookGate,
    UnknownKeyError,
)
from agents.telemetry import Telemetry
from tests.u1.fakes import notifications, tokens
from tests.u1.fakes.service_bus import FakeQueue


class WebhookUnderTest:
    def __init__(self, clock: Any, keys: tokens.StaticKeys | None = None) -> None:
        self.clock = clock
        self.keys = keys or tokens.StaticKeys()
        self.queue = FakeQueue("alerts", clock.now)
        telemetry = Telemetry("webhook")
        gate = SecureWebhookGate(tokens.SETTINGS, self.keys, telemetry=telemetry, clock=clock.now)
        self.webhook = AlertWebhook(gate, self.queue, telemetry=telemetry)

    def call(self, authorization: str | None, body: Any = None) -> tuple[int, str]:
        if body is None:
            body = notifications.notification()
        raw = body if isinstance(body, bytes) else json.dumps(body).encode()
        answer = self.webhook.handle(authorization, raw)
        return answer.status_code, answer.outcome


@pytest.fixture
def under(fake_clock: Any) -> WebhookUnderTest:
    return WebhookUnderTest(fake_clock)


@pytest.mark.parametrize(
    ("authorization", "reason"),
    [
        (None, "missing_token"),
        ("", "missing_token"),
        ("   ", "missing_token"),
        ("Basic dXNlcjpwYXNz", "malformed_token"),
        ("Bearer not-a-token", "malformed_token"),
        ("Bearer a.b", "malformed_token"),
    ],
    ids=["no-header", "empty", "blank", "basic", "not-a-jwt", "two-parts"],
)
def test_req_030_call_without_a_token_is_refused_and_logged(
    under: WebhookUnderTest, telemetry: Any, authorization: str | None, reason: str
) -> None:
    """REQ-030.1: a call with a missing token gets 401, is logged, and enqueues nothing (SD-2)."""
    assert under.call(authorization) == (401, reason)

    assert under.queue.messages == []
    assert under.keys.lookups == []
    assert telemetry.metrics("WebhookCallsRefused", component="webhook") == [1.0]
    (line,) = telemetry.logs()
    assert (line["level"], line["outcome"], line["reason"]) == ("WARNING", "rejected", reason)


FOREIGN_TOKENS: dict[str, tuple[dict[str, Any], str]] = {
    "signed-by-another-key": ({"key": "stranger"}, "invalid_signature"),
    "unknown-key-id": ({"key": "stranger", "key_id": "stranger-key"}, "unknown_key"),
    "another-audience": ({"aud": "api://someone-elses-app"}, "wrong_audience"),
    "another-tenant": (
        {"iss": f"https://login.microsoftonline.com/{tokens.OTHER_TENANT_ID}/v2.0"},
        "wrong_issuer",
    ),
    "no-role": ({"without": ("roles",)}, "missing_role"),
    "another-role": ({"roles": ["Reader"]}, "missing_role"),
    "role-as-text": ({"roles": tokens.ROLE}, "missing_role"),
    "no-expiry": ({"without": ("exp",)}, "invalid_token"),
    "no-audience": ({"without": ("aud",)}, "invalid_token"),
}


@pytest.mark.parametrize("case", sorted(FOREIGN_TOKENS))
def test_req_030_foreign_token_is_refused_and_logged(
    under: WebhookUnderTest, fake_clock: Any, telemetry: Any, case: str
) -> None:
    """REQ-030.1, REQ-103.2: a token that is not ours for this webhook gets 401 (SD-2).

    Another signer, another tenant, another app registration's audience, or no
    app role: each is refused with its reason, nothing is enqueued, and neither
    the token nor the notification reaches a log.
    """
    changes, reason = FOREIGN_TOKENS[case]
    token = tokens.issue(fake_clock.now(), **changes)

    assert under.call(f"Bearer {token}") == (401, reason)

    assert under.queue.messages == []
    assert [line["reason"] for line in telemetry.logs()] == [reason]
    assert token not in telemetry.raw
    assert "PaymentErrorRatioHigh" not in telemetry.raw


def test_req_030_token_outside_its_validity_period_or_with_a_weak_algorithm_is_refused(
    under: WebhookUnderTest, fake_clock: Any, telemetry: Any
) -> None:
    """REQ-030.1: validity is checked on the injected clock, with 60 s of skew; only RS256."""
    issued_at = fake_clock.now()
    token = f"Bearer {tokens.issue(issued_at)}"
    public_pem = b"-----BEGIN PUBLIC KEY-----\nMFwwDQYJKoZIhvcNAQEBBQADSwAwSAJBAL\n"
    symmetric = jwt.encode(
        {"iss": tokens.SETTINGS.issuers[0], "aud": tokens.AUDIENCE, "exp": 4102444800},
        public_pem.hex(),
        algorithm="HS256",
        headers={"kid": tokens.KEY_ID},
    )
    unsigned = jwt.encode(
        {"aud": tokens.AUDIENCE, "roles": [tokens.ROLE]},
        "",
        algorithm="none",
        headers={"kid": tokens.KEY_ID},
    )

    fake_clock.advance(seconds=-61)
    early = under.call(token)
    fake_clock.advance(seconds=2)
    inside_skew = under.call(token)
    fake_clock.advance(hours=1, seconds=118)
    still_inside = under.call(token)
    fake_clock.advance(seconds=2)
    late = under.call(token)

    assert [early, inside_skew, still_inside, late] == [
        (401, "not_yet_valid"),
        (202, "enqueued"),
        (202, "enqueued"),
        (401, "expired"),
    ]
    assert under.call(f"Bearer {symmetric}") == (401, "invalid_token")
    assert under.call(f"Bearer {unsigned}.") == (401, "malformed_token")
    assert under.call(f"Bearer {unsigned}eHh4") == (401, "invalid_token")
    assert under.call(f"Bearer {unsigned}x") == (401, "unknown_key")
    assert len(under.queue.messages) == 2


def test_req_030_valid_token_enqueues_the_notification_unchanged(
    under: WebhookUnderTest, fake_clock: Any, telemetry: Any
) -> None:
    """REQ-030.1, REQ-140.1, REQ-103.2: a valid call is answered 202 only after the enqueue.

    The body reaches the queue ``alerts`` byte for byte, and the consumer can
    read it. A version 1 token of the same tenant is accepted too. The log holds
    the outcome and nothing of the token or the alert.
    """
    body = json.dumps(notifications.notification(), indent=2).encode()
    token = tokens.issue(fake_clock.now())
    v1 = tokens.issue(fake_clock.now(), iss=f"https://sts.windows.net/{tokens.TENANT_ID}/")

    assert under.call(f"Bearer {token}", body) == (202, "enqueued")
    assert under.call(f"Bearer   {v1}", body) == (202, "enqueued")

    assert under.queue.bodies() == [body.decode(), body.decode()]
    assert telemetry.metrics("NotificationsEnqueued", component="webhook") == [1.0, 1.0]
    assert [line["outcome"] for line in telemetry.logs()] == ["enqueued", "enqueued"]
    for secret in (token, v1, "PaymentErrorRatioHigh", "payment"):
        assert secret not in telemetry.raw


def test_req_030_notification_of_a_foreign_alert_rule_is_refused(
    under: WebhookUnderTest, fake_clock: Any, telemetry: Any
) -> None:
    """REQ-030.1, REQ-140.1: Azure Monitor's identity is shared, so the rule must be ours (SD-2).

    A rule in another subscription is refused with 403, whichever field names
    it. A body whose rule cannot be read is kept: it is enqueued, and the
    consumer dead-letters what it cannot use (BR1.2). An empty body and one the
    queue could not hold are refused.
    """
    token = tokens.bearer(fake_clock.now())
    elsewhere = "/subscriptions/99999999-9999-9999-9999-999999999999/resourceGroups/rg/providers/x"
    foreign_group = notifications.notification()
    foreign_group["data"]["alertContext"]["ruleGroup"] = elsewhere
    foreign_rule = notifications.notification()
    foreign_rule["data"]["essentials"]["alertRuleID"] = elsewhere
    other_case = notifications.notification(resolved=True)
    other_case["data"]["essentials"]["alertRuleId"] = tokens.RULE_PREFIX.upper() + "rules/R1"
    unreadable = [b"not json {", b"\xff\xfe", b"[1, 2]", b'{"data": {"essentials": 7}}']

    assert under.call(token, foreign_group) == (403, "foreign_alert_rule")
    assert under.call(token, foreign_rule) == (403, "foreign_alert_rule")
    assert under.queue.messages == []
    assert under.call(token, other_case) == (202, "enqueued")
    assert [under.call(token, body) for body in unreadable] == [(202, "enqueued")] * 4
    assert under.call(token, b"") == (400, "rejected")
    assert under.call(token, b" " * (MAX_BODY_BYTES + 1)) == (413, "rejected")

    assert len(under.queue.messages) == 5
    assert "not json {" in under.queue.bodies()
    reasons = [line.get("reason") for line in telemetry.logs() if line["outcome"] == "rejected"]
    assert reasons == ["foreign_alert_rule", "foreign_alert_rule", "empty_body", "body_too_large"]
    assert "99999999" not in telemetry.raw


def test_req_140_failed_enqueue_or_unavailable_keys_answer_503_so_the_caller_retries(
    fake_clock: Any, telemetry: Any
) -> None:
    """REQ-140.1, REQ-030.1: success is answered only once the queue holds the alert (C1).

    When the queue refuses the send, the answer is 503 and the failure is logged
    with its error class; the action group's retry then succeeds. When Entra's
    keys cannot be fetched no token can be checked: 503 as well, never 202.
    """
    under = WebhookUnderTest(fake_clock)
    token = tokens.bearer(fake_clock.now())
    under.queue.send_failures.append("ServiceBusConnectionError")

    assert under.call(token) == (503, "enqueue_failed")
    assert under.queue.messages == []
    assert under.call(token) == (202, "enqueued")
    assert len(under.queue.messages) == 1

    assert telemetry.metrics("EnqueueFailures", component="webhook") == [1.0]
    failed = [line for line in telemetry.logs() if line["outcome"] == "failed"]
    assert [(line["reason"], line["error_class"]) for line in failed] == [
        ("enqueue_failed", "ServiceBusConnectionError")
    ]

    offline = WebhookUnderTest(fake_clock, tokens.StaticKeys(unavailable=True))

    assert offline.call(token) == (503, "keys_unavailable")
    assert offline.queue.messages == []
    assert telemetry.metrics("WebhookKeyErrors", component="webhook") == [1.0]


def test_req_030_gate_settings_and_the_tenants_published_keys(
    monkeypatch: pytest.MonkeyPatch, fake_clock: Any
) -> None:
    """REQ-030.1: the gate is configured from the environment, and reads Entra's key set.

    A missing or malformed setting stops start-up and names the variable. The
    keys come from the tenant's own discovery URL; a token naming a key the
    tenant does not publish is unknown, and a failed fetch is reported as such.
    """
    environ = {
        "ENTRA_TENANT_ID": tokens.TENANT_ID.upper(),
        "WEBHOOK_AUDIENCE": f"{tokens.AUDIENCE}, 33333333-3333-3333-3333-333333333333",
        "ALERT_RULE_ID_PREFIXES": tokens.RULE_PREFIX,
    }
    settings = GateSettings.from_environ(environ)

    assert settings.tenant_id == tokens.TENANT_ID
    assert settings.audiences == (tokens.AUDIENCE, "33333333-3333-3333-3333-333333333333")
    assert settings.required_role == tokens.ROLE
    assert settings.rule_id_prefixes == (tokens.RULE_PREFIX.lower(),)
    assert settings.keys_url == (
        f"https://login.microsoftonline.com/{tokens.TENANT_ID}/discovery/v2.0/keys"
    )
    for name in environ:
        with pytest.raises(SettingsError, match=name):
            GateSettings.from_environ({**environ, name: " "})
    with pytest.raises(SettingsError, match="ENTRA_TENANT_ID"):
        GateSettings.from_environ({**environ, "ENTRA_TENANT_ID": "common/../x"})

    published = jwt.algorithms.RSAAlgorithm.to_jwk(tokens.private_key().public_key(), as_dict=True)
    fetched: list[str] = []

    def fetch(client: jwt.PyJWKClient) -> Any:
        fetched.append(client.uri)
        return {"keys": [{**published, "kid": tokens.KEY_ID, "use": "sig", "alg": "RS256"}]}

    monkeypatch.setattr(jwt.PyJWKClient, "fetch_data", fetch)
    keys = EntraSigningKeys(settings.keys_url)
    gate = SecureWebhookGate(settings, keys, telemetry=Telemetry("webhook"), clock=fake_clock.now)
    body = json.dumps(notifications.notification())

    assert gate.admit(tokens.bearer(fake_clock.now()), body).admitted
    assert gate.admit(tokens.bearer(fake_clock.now()), body).status_code == 200
    assert fetched == [settings.keys_url], "the key set is cached"
    with pytest.raises(UnknownKeyError):
        keys.key_for(tokens.issue(fake_clock.now(), key_id="rolled-away"))

    def fail(client: jwt.PyJWKClient) -> Any:
        raise jwt.PyJWKClientConnectionError("no route")

    monkeypatch.setattr(jwt.PyJWKClient, "fetch_data", fail)
    with pytest.raises(KeysUnavailableError):
        EntraSigningKeys(settings.keys_url).key_for(tokens.issue(fake_clock.now()))
