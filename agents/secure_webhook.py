"""The check both HTTP entry points make before they act on a call (SD-2, REQ-030.1).

An Azure Monitor action group calls the intake webhook (LC2a) and the notifier
(LC9) as a *secure webhook*: it sends an Entra access token, issued for the
entry point's own app registration, as a bearer token. :class:`SecureWebhookGate`
admits a call only when:

1. the token is signed by a key Entra publishes for this tenant, with RS256;
2. its issuer is this tenant, its audience this entry point's app registration,
   and it is inside its validity period;
3. it carries the app role of the registration (``roles``), which Terraform
   assigns to the Azure Monitor service principal only;
4. the notification's alert rule belongs to this subscription's rules. The Azure
   Monitor service principal is shared by every Azure customer, so the token
   alone does not show whose rule fired.

What the answers mean to the caller: 401 for a missing or refused token, 403 for
a rule that is not ours, 503 when Entra's signing keys cannot be fetched, so that
the action group tries again. Nothing of the token or the body is ever logged:
only a reason.

A body whose alert rule cannot be read at all passes check 4: the intake keeps
it for the consumer, which dead-letters what it cannot use (BR1.2, REQ-140.1),
and the notifier ignores it.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Any, Final, Protocol

import jwt
from pydantic import BaseModel, ConfigDict, Field

from agents.contracts.common import NonEmptyStr, utc_now
from agents.contracts.settings import SettingsError, require_setting
from agents.telemetry import Telemetry

DEFAULT_REQUIRED_ROLE: Final = "ActionGroupsSecureWebhook"
ALGORITHMS: Final = ("RS256",)
CLOCK_SKEW_SECONDS: Final = 60
KEY_FETCH_TIMEOUT_SECONDS: Final = 2
KEY_CACHE_SECONDS: Final = 3600
_BEARER: Final = re.compile(r"^Bearer +([A-Za-z0-9_\-]+\.[A-Za-z0-9_\-]+\.[A-Za-z0-9_\-]+)$")
_TENANT_ID: Final = re.compile(r"^[0-9a-fA-F-]{36}$")


class Refusal(StrEnum):
    """Why a call was not admitted. Safe to log."""

    MISSING_TOKEN = "missing_token"  # noqa: S105 - a reason code, not a credential
    MALFORMED_TOKEN = "malformed_token"  # noqa: S105
    UNKNOWN_KEY = "unknown_key"
    INVALID_SIGNATURE = "invalid_signature"
    WRONG_ISSUER = "wrong_issuer"
    WRONG_AUDIENCE = "wrong_audience"
    EXPIRED = "expired"
    NOT_YET_VALID = "not_yet_valid"
    INVALID_TOKEN = "invalid_token"  # noqa: S105
    MISSING_ROLE = "missing_role"
    FOREIGN_ALERT_RULE = "foreign_alert_rule"
    KEYS_UNAVAILABLE = "keys_unavailable"


_STATUS: Final[Mapping[Refusal, int]] = {
    Refusal.FOREIGN_ALERT_RULE: 403,
    Refusal.KEYS_UNAVAILABLE: 503,
}


@dataclass(frozen=True)
class Verdict:
    """The gate's answer: admitted, or refused with the HTTP status to return."""

    refusal: Refusal | None = None

    @property
    def admitted(self) -> bool:
        return self.refusal is None

    @property
    def status_code(self) -> int:
        return 200 if self.refusal is None else _STATUS.get(self.refusal, 401)


class GateSettings(BaseModel):
    """What one entry point accepts, read from its environment at start-up."""

    model_config = ConfigDict(frozen=True)

    tenant_id: str = Field(pattern=_TENANT_ID.pattern)
    audiences: tuple[NonEmptyStr, ...] = Field(min_length=1)
    required_role: NonEmptyStr = DEFAULT_REQUIRED_ROLE
    rule_id_prefixes: tuple[NonEmptyStr, ...] = Field(min_length=1)

    @classmethod
    def from_environ(cls, environ: Mapping[str, str]) -> GateSettings:
        """Read ``ENTRA_TENANT_ID``, ``WEBHOOK_AUDIENCE`` and ``ALERT_RULE_ID_PREFIXES``
        (the last two are comma-separated lists), and optionally ``WEBHOOK_REQUIRED_ROLE``."""
        tenant_id = require_setting(environ, "ENTRA_TENANT_ID")
        if not _TENANT_ID.fullmatch(tenant_id):
            raise SettingsError("the environment variable ENTRA_TENANT_ID is not a tenant ID")
        return cls(
            tenant_id=tenant_id.lower(),
            audiences=_listed(require_setting(environ, "WEBHOOK_AUDIENCE")),
            required_role=environ.get("WEBHOOK_REQUIRED_ROLE", "").strip() or DEFAULT_REQUIRED_ROLE,
            rule_id_prefixes=tuple(
                prefix.lower()
                for prefix in _listed(require_setting(environ, "ALERT_RULE_ID_PREFIXES"))
            ),
        )

    @property
    def issuers(self) -> tuple[str, ...]:
        """This tenant as Entra names it in version 2 and version 1 access tokens.

        Which version an app registration's tokens use is a property of the
        registration; both are this tenant, signed with the same keys.
        """
        return (
            f"https://login.microsoftonline.com/{self.tenant_id}/v2.0",
            f"https://sts.windows.net/{self.tenant_id}/",
        )

    @property
    def keys_url(self) -> str:
        return f"https://login.microsoftonline.com/{self.tenant_id}/discovery/v2.0/keys"


def _listed(value: str) -> tuple[str, ...]:
    return tuple(part.strip() for part in value.split(",") if part.strip())


class KeysUnavailableError(Exception):
    """The signing keys could not be fetched, so no token can be checked right now."""


class UnknownKeyError(Exception):
    """The token names a signing key that the tenant does not publish."""


class SigningKeys(Protocol):
    """Finds the public key a token says it was signed with."""

    def key_for(self, token: str) -> Any:
        """Return the key, or raise UnknownKeyError or KeysUnavailableError."""
        ...


class EntraSigningKeys:
    """SigningKeys on the tenant's published key set, cached for an hour.

    A token naming a key that is not in the cache makes the client fetch the set
    again, which is how a key Entra has just rolled in is picked up.
    """

    def __init__(self, keys_url: str) -> None:
        self._client = jwt.PyJWKClient(
            keys_url,
            cache_keys=True,
            lifespan=KEY_CACHE_SECONDS,
            timeout=KEY_FETCH_TIMEOUT_SECONDS,
        )

    def key_for(self, token: str) -> Any:
        try:
            return self._client.get_signing_key_from_jwt(token).key
        except jwt.PyJWKClientConnectionError as error:
            raise KeysUnavailableError(type(error).__name__) from error
        except (jwt.PyJWKClientError, jwt.InvalidTokenError) as error:
            raise UnknownKeyError(type(error).__name__) from error


_DECODE_REFUSALS: Final[tuple[tuple[type[jwt.InvalidTokenError], Refusal], ...]] = (
    (jwt.InvalidSignatureError, Refusal.INVALID_SIGNATURE),
    (jwt.InvalidIssuerError, Refusal.WRONG_ISSUER),
    (jwt.InvalidAudienceError, Refusal.WRONG_AUDIENCE),
)


class SecureWebhookGate:
    """Admits or refuses one call, and logs and counts every refusal."""

    def __init__(
        self,
        settings: GateSettings,
        keys: SigningKeys,
        *,
        telemetry: Telemetry,
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        self._settings = settings
        self._keys = keys
        self._telemetry = telemetry
        self._clock = clock

    def admit(self, authorization: str | None, body: bytes | str) -> Verdict:
        """Check the ``Authorization`` header's token, then the body's alert rule."""
        refusal = self._check_token(authorization) or self._check_rule(body)
        if refusal is None:
            return Verdict()
        unavailable = refusal is Refusal.KEYS_UNAVAILABLE
        self._telemetry.count("WebhookKeyErrors" if unavailable else "WebhookCallsRefused")
        self._telemetry.log(
            "webhook call not admitted",
            level="ERROR" if unavailable else "WARNING",
            outcome="failed" if unavailable else "rejected",
            reason=refusal,
        )
        return Verdict(refusal)

    def _check_token(self, authorization: str | None) -> Refusal | None:
        if not authorization or not authorization.strip():
            return Refusal.MISSING_TOKEN
        match = _BEARER.fullmatch(authorization.strip())
        if match is None:
            return Refusal.MALFORMED_TOKEN
        token = match.group(1)
        try:
            key = self._keys.key_for(token)
        except KeysUnavailableError:
            return Refusal.KEYS_UNAVAILABLE
        except UnknownKeyError:
            return Refusal.UNKNOWN_KEY
        try:
            # The validity period is checked below against the injected clock.
            claims = jwt.decode(
                token,
                key,
                algorithms=list(ALGORITHMS),
                audience=list(self._settings.audiences),
                issuer=list(self._settings.issuers),
                options={
                    "require": ["exp", "iss", "aud"],
                    "verify_exp": False,
                    "verify_nbf": False,
                    "verify_iat": False,
                },
            )
        except jwt.InvalidTokenError as error:
            for error_type, refusal in _DECODE_REFUSALS:
                if isinstance(error, error_type):
                    return refusal
            return Refusal.INVALID_TOKEN
        return self._check_claims(claims)

    def _check_claims(self, claims: Mapping[str, Any]) -> Refusal | None:
        now = self._clock().timestamp()
        expires, not_before = claims.get("exp"), claims.get("nbf")
        if isinstance(expires, bool) or not isinstance(expires, int | float):
            return Refusal.INVALID_TOKEN
        if expires + CLOCK_SKEW_SECONDS <= now:
            return Refusal.EXPIRED
        if not_before is not None:
            if isinstance(not_before, bool) or not isinstance(not_before, int | float):
                return Refusal.INVALID_TOKEN
            if not_before - CLOCK_SKEW_SECONDS > now:
                return Refusal.NOT_YET_VALID
        roles = claims.get("roles")
        if not isinstance(roles, list) or self._settings.required_role not in roles:
            return Refusal.MISSING_ROLE
        return None

    def _check_rule(self, body: bytes | str) -> Refusal | None:
        for rule_id in alert_rule_ids(body):
            if not rule_id.lower().startswith(self._settings.rule_id_prefixes):
                return Refusal.FOREIGN_ALERT_RULE
        return None


def alert_rule_ids(body: bytes | str) -> tuple[str, ...]:
    """The alert rule's resource IDs a common-schema notification names, if it can be read.

    ``essentials.alertRuleId`` (Azure also spells it ``alertRuleID``) and, for a
    managed Prometheus alert, ``alertContext.ruleGroup``.
    """
    try:
        data = json.loads(body).get("data")
        essentials, context = data.get("essentials"), data.get("alertContext")
    except (ValueError, AttributeError):  # not JSON (or not UTF-8), or not objects
        return ()
    found = []
    for source, names in ((essentials, ("alertRuleId", "alertRuleID")), (context, ("ruleGroup",))):
        if isinstance(source, dict):
            found += [source[name] for name in names if isinstance(source.get(name), str)]
    return tuple(value for value in found if value.strip())
