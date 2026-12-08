"""What the hosted agent (LC6) is wired to, read from its environment at start-up.

A missing or invalid value stops start-up with an error naming the variable
(BR5.9; the same rule as every other component). The hosted agent's platform
refuses settings whose names begin with ``FOUNDRY_`` or ``AGENT_``, so none of
these does.

- ``SKELETON_MODEL_ID``: the Claude deployment the session calls (BR5.9). It
  must be one of the deployments Terraform declares on the Foundry resource
  (BR10.2, REQ-108): ``claude-haiku-5-5`` is the skeleton's small tier;
- ``CLAUDE_FOUNDRY_RESOURCE``: the Foundry resource's name. Claude is called at
  ``https://<name>.services.ai.azure.com/anthropic/``, with the hosted agent
  identity's Entra token for ``https://ai.azure.com/.default`` (BR10.1);
- ``GATEWAY_URL``: the tool gateway's MCP address (LC7), ``https://...``;
- ``GATEWAY_AUDIENCE``: the application ID URI the gateway checks the agent's
  token against, ``api://<application ID>``;
- ``COSMOS_ENDPOINT``, and optionally ``COSMOS_DATABASE`` and
  ``COSMOS_CONTAINER``: the incident store (LC3), through the ledger only;
- ``AZURE_CLIENT_ID`` (optional): a user-assigned identity to use instead of the
  agent identity Foundry gives the hosted agent;
- the ``SRE_*`` settings of :class:`agents.contracts.settings.SkeletonSettings`.

No key is read, and none may be present: BR10.1 says no API key exists in the
environment, so start-up stops when ``ANTHROPIC_API_KEY`` or
``ANTHROPIC_FOUNDRY_API_KEY`` is set. The Anthropic client would otherwise
prefer it to the token.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Final

from pydantic import BaseModel, ConfigDict, Field

from agents.contracts.common import NonEmptyStr
from agents.contracts.settings import SettingsError, SkeletonSettings, require_setting

DECLARED_DEPLOYMENTS: Final = ("claude-haiku-5-5", "claude-sonnet-5-5", "claude-opus-5-5")
"""BR10.2: the Claude deployments Terraform declares (version 2, Data Zone Standard)."""

SETTING_NAMES: Final = (
    "SKELETON_MODEL_ID",
    "CLAUDE_FOUNDRY_RESOURCE",
    "GATEWAY_URL",
    "GATEWAY_AUDIENCE",
    "COSMOS_ENDPOINT",
)
"""The required settings, which the hosted agent's deploy script sets."""

TELEMETRY_SETTING: Final = "SRE_TELEMETRY_CONNECTION_STRING"
"""REQ-104: the connection string of the Application Insights the session's spans go to.

It has a name of our own because Foundry keeps ``APPLICATIONINSIGHTS_*`` for its
project monitoring, which links Application Insights by its connection string as
a key; ours takes Entra sign-in only, so the session exports as its own identity.
"""

KEY_SETTINGS: Final = ("ANTHROPIC_API_KEY", "ANTHROPIC_FOUNDRY_API_KEY")
RESERVED_PREFIXES: Final = ("FOUNDRY_", "AGENT_")
RESERVED_NAMES: Final = (
    "PORT",
    "HOME",
    "SSE_KEEPALIVE_INTERVAL",
    "WS_KEEPALIVE_INTERVAL",
    "APPLICATIONINSIGHTS_CONNECTION_STRING",
    "APPLICATIONINSIGHTS_AUTH_MODE",
)
"""Names Foundry sets in a hosted agent itself, beside the reserved prefixes; a
version that sets one is refused."""
MODEL_SCOPE: Final = "https://ai.azure.com/.default"
"""BR10.1: the scope of the Entra token for Claude on Foundry."""

_RESOURCE_NAME: Final = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{0,62}$")


class SessionSettings(BaseModel):
    """The hosted agent's settings."""

    model_config = ConfigDict(frozen=True)

    model_id: NonEmptyStr
    foundry_resource: NonEmptyStr
    gateway_url: NonEmptyStr
    gateway_audience: NonEmptyStr
    skeleton: SkeletonSettings = Field(default_factory=SkeletonSettings)

    @property
    def claude_base_url(self) -> str:
        """Foundry's Anthropic endpoint on the resource (not the project)."""
        return f"https://{self.foundry_resource}.services.ai.azure.com/anthropic/"

    @classmethod
    def from_environ(cls, environ: Mapping[str, str]) -> SessionSettings:
        """Read the settings; a missing or invalid one stops start-up with an error naming it."""
        for name in KEY_SETTINGS:
            if environ.get(name, "").strip():
                raise SettingsError(
                    f"the environment variable {name} is set: the session calls Claude "
                    "with its Entra token only (BR10.1); remove the key"
                )
        model_id = require_setting(environ, "SKELETON_MODEL_ID")
        if model_id not in DECLARED_DEPLOYMENTS:
            raise SettingsError(
                "the environment variable SKELETON_MODEL_ID must name a declared Claude "
                f"deployment: {', '.join(DECLARED_DEPLOYMENTS)} (BR10.2)"
            )
        resource = require_setting(environ, "CLAUDE_FOUNDRY_RESOURCE")
        if not _RESOURCE_NAME.fullmatch(resource):
            raise SettingsError(
                "the environment variable CLAUDE_FOUNDRY_RESOURCE must be the Foundry "
                "resource's name, not a URL"
            )
        gateway_url = require_setting(environ, "GATEWAY_URL")
        if not gateway_url.startswith("https://"):
            raise SettingsError("the environment variable GATEWAY_URL must be an https URL")
        audience = require_setting(environ, "GATEWAY_AUDIENCE")
        if not audience.startswith(("api://", "https://")):
            raise SettingsError(
                "the environment variable GATEWAY_AUDIENCE must be an application ID URI"
            )
        require_setting(environ, "COSMOS_ENDPOINT")
        return cls(
            model_id=model_id,
            foundry_resource=resource,
            gateway_url=gateway_url,
            gateway_audience=audience,
            skeleton=SkeletonSettings.from_environ(environ),
        )
