"""What the read server (LC19) is wired to, read from its environment at start-up.

A missing or invalid value stops start-up with an error naming the variable.

- ``RANCHER_URL``: Rancher's address, ``https://<host>``, with no path. The
  server checks Rancher's certificate for that host name; there is no setting
  that turns the check off (ADR-0002, ADR-0007);
- ``RANCHER_CLUSTER_NAME`` (default ``aks-sre-lab``): the lab cluster's name in
  Rancher. Its Rancher ID changes on every rebuild, so the server looks it up
  by name, with the agent's token, and keeps it until Rancher stops knowing it;
- ``RANCHER_CLUSTER_ID`` (optional): the cluster's Rancher ID, to skip that
  lookup when the token may not read the cluster's record;
- ``ALLOWED_NAMESPACES`` (default ``otel-demo``): the namespaces whose pods may
  be listed, comma-separated. Any other is refused without a call to Rancher;
- ``ALLOWED_CALLER_OID``: the object ID of the gateway's managed identity, the
  only caller the server answers (BR9.2). Container Apps authentication admits
  only that identity first; this is the second check;
- ``RANCHER_TIMEOUT_SECONDS`` (default 10): the limit of each call to Rancher;
- ``RANCHER_ADDRESS`` (optional): an IP address to connect to instead of the
  address DNS gives for ``RANCHER_URL``'s host. In the lab it is the Rancher
  VM's private address, which the read server reaches through the virtual
  network (ADR-0022). TLS is unchanged: the connection names the host of
  ``RANCHER_URL`` (SNI and ``Host``), and the certificate is checked against
  that name, never against the address.

The Rancher token is not a setting. The gateway reads it from Key Vault, where
only the gateway's identity may read it, and sends it with each call in the
header ``X-Rancher-Token`` (SD-4).
"""

from __future__ import annotations

import ipaddress
import re
from collections.abc import Mapping
from typing import Final
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError

from agents.contracts.common import NonEmptyStr
from agents.contracts.settings import KubernetesName, SettingsError, require_setting

DEFAULT_CLUSTER_NAME: Final = "aks-sre-lab"
DEFAULT_NAMESPACES: Final = ("otel-demo",)
DEFAULT_TIMEOUT_SECONDS: Final = 10.0
_OBJECT_ID: Final = re.compile(r"^[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}$")
_CLUSTER_ID: Final = re.compile(r"^[a-z0-9]([-a-z0-9]{0,61}[a-z0-9])?$")
_NAMESPACES: Final = TypeAdapter(tuple[KubernetesName, ...])


class ReadServerSettings(BaseModel):
    """The read server's settings."""

    model_config = ConfigDict(frozen=True)

    rancher_url: NonEmptyStr
    cluster_name: NonEmptyStr = DEFAULT_CLUSTER_NAME
    cluster_id: str | None = None
    allowed_namespaces: tuple[str, ...] = Field(default=DEFAULT_NAMESPACES, min_length=1)
    allowed_caller_oid: NonEmptyStr
    rancher_address: str | None = None
    timeout_seconds: float = Field(default=DEFAULT_TIMEOUT_SECONDS, gt=0, le=25)

    @classmethod
    def from_environ(cls, environ: Mapping[str, str]) -> ReadServerSettings:
        """Read the settings; a missing or invalid one stops start-up with an error naming it."""
        url = require_setting(environ, "RANCHER_URL").rstrip("/")
        parts = urlsplit(url)
        if parts.scheme != "https" or not parts.hostname or parts.path or parts.query:
            raise SettingsError("the environment variable RANCHER_URL must be https://<host>")
        oid = require_setting(environ, "ALLOWED_CALLER_OID")
        if not _OBJECT_ID.fullmatch(oid):
            raise SettingsError("the environment variable ALLOWED_CALLER_OID must be an object ID")
        cluster_id = environ.get("RANCHER_CLUSTER_ID", "").strip() or None
        if cluster_id is not None and not _CLUSTER_ID.fullmatch(cluster_id):
            raise SettingsError("the environment variable RANCHER_CLUSTER_ID is not a cluster ID")
        address = environ.get("RANCHER_ADDRESS", "").strip() or None
        if address is not None:
            try:
                address = str(ipaddress.ip_address(address))
            except ValueError:
                raise SettingsError(
                    "the environment variable RANCHER_ADDRESS must be an IP address"
                ) from None
        listed = environ.get("ALLOWED_NAMESPACES", "").strip()
        try:
            namespaces = (
                _NAMESPACES.validate_python(tuple(n.strip() for n in listed.split(",")))
                if listed
                else DEFAULT_NAMESPACES
            )
        except ValidationError:
            raise SettingsError(
                "the environment variable ALLOWED_NAMESPACES must list namespace names"
            ) from None
        values: dict[str, object] = {
            "rancher_url": url,
            "cluster_name": environ.get("RANCHER_CLUSTER_NAME", "").strip() or DEFAULT_CLUSTER_NAME,
            "cluster_id": cluster_id,
            "allowed_namespaces": namespaces,
            "allowed_caller_oid": oid.lower(),
            "rancher_address": address,
        }
        if environ.get("RANCHER_TIMEOUT_SECONDS", "").strip():
            values["timeout_seconds"] = environ["RANCHER_TIMEOUT_SECONDS"].strip()
        try:
            return cls.model_validate(values)
        except ValidationError:
            raise SettingsError(
                "the environment variable RANCHER_TIMEOUT_SECONDS must be between 0 and 25"
            ) from None
