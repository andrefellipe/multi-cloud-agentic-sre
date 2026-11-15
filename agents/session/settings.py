"""What the agent runtime (LC6) is wired to, read from its environment at start-up.

A missing or invalid value stops start-up with an error naming the variable
(BR5.9 for the model ID; the same rule as every other component).

- ``INCIDENT_TABLE_NAME``: the incident table (LC3), through the ledger only;
- ``GATEWAY_URL``: the Gateway's MCP address (LC7), ``https://...``;
- ``GATEWAY_TOOL_NAME``: the one tool in the Gateway's catalogue, as the Gateway
  names it: ``<target>___<tool>``;
- ``RANCHER_CLUSTER_ID_PARAMETER``: the SSM parameter holding the lab cluster's
  Rancher ID, which ``tools/lab/configure_rancher.py`` writes on each rebuild;
- ``SKELETON_MODEL_ID``: the small-tier model, through a ``us.`` inference
  profile (BR5.9, REQ-106);
- ``AWS_REGION``, or ``AWS_DEFAULT_REGION``: set by the runtime;
- the ``SRE_*`` settings of :class:`agents.contracts.settings.SkeletonSettings`.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Final

from pydantic import BaseModel, ConfigDict, Field

from agents.contracts.common import NonEmptyStr
from agents.contracts.settings import SettingsError, SkeletonSettings, require_setting

CLUSTER_ID_UNSET: Final = "unset"
"""The value the lab's SSM parameter holds until configure_rancher.py writes the cluster's ID."""


class SessionSettings(BaseModel):
    """The agent runtime's settings."""

    model_config = ConfigDict(frozen=True)

    incident_table_name: NonEmptyStr
    gateway_url: NonEmptyStr
    gateway_tool: NonEmptyStr
    cluster_id_parameter: NonEmptyStr
    model_id: NonEmptyStr
    region: NonEmptyStr
    skeleton: SkeletonSettings = Field(default_factory=SkeletonSettings)

    @classmethod
    def from_environ(cls, environ: Mapping[str, str]) -> SessionSettings:
        """Read the settings; a missing one stops start-up with an error naming it."""
        gateway_url = require_setting(environ, "GATEWAY_URL")
        if not gateway_url.startswith("https://"):
            raise SettingsError("the environment variable GATEWAY_URL must be an https URL")
        region = environ.get("AWS_REGION", "").strip() or environ.get("AWS_DEFAULT_REGION", "")
        return cls(
            incident_table_name=require_setting(environ, "INCIDENT_TABLE_NAME"),
            gateway_url=gateway_url,
            gateway_tool=require_setting(environ, "GATEWAY_TOOL_NAME"),
            cluster_id_parameter=require_setting(environ, "RANCHER_CLUSTER_ID_PARAMETER"),
            model_id=require_setting(environ, "SKELETON_MODEL_ID"),
            region=region.strip() or require_setting(environ, "AWS_REGION"),
            skeleton=SkeletonSettings.from_environ(environ),
        )
