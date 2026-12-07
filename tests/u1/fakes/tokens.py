"""Test tokens for the secure webhooks, signed with keys made up at test time.

Nothing here is a real credential: the RSA keys are generated when the tests
start and never leave the process, and the tenant, audience and rule IDs are
synthetic. ``StaticKeys`` stands in for the tenant's published key set.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from functools import cache
from typing import Any

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa

from agents.secure_webhook import GateSettings, KeysUnavailableError, UnknownKeyError

TENANT_ID = "11111111-1111-1111-1111-111111111111"
OTHER_TENANT_ID = "22222222-2222-2222-2222-222222222222"
AUDIENCE = "api://sre-intake-test"
ROLE = "ActionGroupsSecureWebhook"
KEY_ID = "test-key-1"
RULE_PREFIX = (
    "/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/rg-example/providers/"
)

SETTINGS = GateSettings(
    tenant_id=TENANT_ID,
    audiences=(AUDIENCE,),
    rule_id_prefixes=(RULE_PREFIX.lower(),),
)


@cache
def _generated(name: str) -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def private_key(name: str = "tenant") -> rsa.RSAPrivateKey:
    """One generated key per name, for the whole test run (generation is slow)."""
    return _generated(name)


def issue(
    now: datetime,
    *,
    key: str = "tenant",
    key_id: str = KEY_ID,
    algorithm: str = "RS256",
    without: tuple[str, ...] = (),
    **claims: Any,
) -> str:
    """A token as Entra issues one to Azure Monitor for the test registration.

    ``claims`` replace the defaults; ``without`` names claims to leave out.
    """
    payload: dict[str, Any] = {
        "iss": f"https://login.microsoftonline.com/{TENANT_ID}/v2.0",
        "aud": AUDIENCE,
        "iat": int(now.timestamp()),
        "nbf": int(now.timestamp()),
        "exp": int((now + timedelta(hours=1)).timestamp()),
        "roles": [ROLE],
        "ver": "2.0",
        **claims,
    }
    for name in without:
        del payload[name]
    return jwt.encode(payload, private_key(key), algorithm=algorithm, headers={"kid": key_id})


def bearer(now: datetime, **changes: Any) -> str:
    return f"Bearer {issue(now, **changes)}"


@dataclass
class StaticKeys:
    """The tenant's key set: one known key ID; ``unavailable`` simulates a failed fetch."""

    unavailable: bool = False
    lookups: list[str] = field(default_factory=list)

    def key_for(self, token: str) -> Any:
        if self.unavailable:
            raise KeysUnavailableError("PyJWKClientConnectionError")
        try:
            key_id = jwt.get_unverified_header(token).get("kid", "")
        except jwt.InvalidTokenError as error:
            raise UnknownKeyError(type(error).__name__) from error
        self.lookups.append(key_id)
        if key_id != KEY_ID:
            raise UnknownKeyError("PyJWKClientError")
        return private_key().public_key()
