#!/usr/bin/env python3
"""Configure the lab's Rancher after you apply ``infra/azure/lab`` (plan Step 13).

The Azure port of ``configure_rancher.py``, which stays beside it for the AWS
build until plan Step 37 removes that one. You run this from your own terminal,
signed in with ``az login``, after each lab rebuild. It is idempotent: a second
run finds everything in place and changes nothing, except that it issues the
agent a fresh token, so the token is replaced on every rebuild, well within its
30-day expiry. In order, it:

1. waits for Rancher at the URL in the settings, then signs in as the local
   admin with the break-glass password in the Rancher host's Key Vault;
2. keeps that password valid for break-glass use and sets Rancher's server URL;
3. turns on Microsoft Entra ID sign-in with the app registration
   ``sre-lab-rancher``, whose client secret it reads from Key Vault, for your
   identity alone, and makes that identity a Rancher admin (REQ-021.1);
4. creates the ``agent-readonly`` cluster role: get, list and watch on pods, pod
   logs, events, namespaces, deployments, replica sets, services and nodes,
   nothing on Secrets and no write verb (REQ-050.1);
5. creates the ``sre-agent`` local user, with login access and nothing else;
6. registers the AKS cluster as an imported cluster labelled ``cloud=azure`` and
   binds ``sre-agent`` to it with ``agent-readonly``. It prints the commands you
   run against AKS with your Entra sign-in, and waits until the cluster is ready;
7. points Fleet at ``platform/`` on ``main`` of the public repository, over HTTPS
   with no credentials, for clusters labelled ``cloud=azure`` (REQ-022);
8. issues the ``sre-agent`` API token with a 30-day expiry, writes it to the Key
   Vault secret ``rancher-agent-token``, and deletes every other token of
   ``sre-agent``, whoever issued it (REQ-050.1, REQ-103.1);
9. creates or updates the Secret ``otel-collector-azure``, key
   ``connection-string``, in the namespace ``observability`` of the AKS cluster,
   through Rancher's Kubernetes API for that cluster (REQ-024, ADR-0016). The
   value is the connection string of the Application Insights resource
   ``appi-sre-demo``, which the platform Collector's exporter signs in with. The
   script reads it from Azure Resource Manager with your sign-in, before it
   changes anything, and stops there when the resource does not exist or the
   value does not look like a connection string. Fleet creates the namespace
   when it deploys the Collector's bundle, so the script waits up to 10 minutes
   for it and never creates it; if it does not appear, run the script again
   once Fleet has deployed.

The waits of steps 1, 6 and 9 last up to 30 minutes (step 9 up to 10). In them a
connection error, a timeout or a 5xx answer from Rancher means "not ready yet",
and the wait goes on until its deadline; a 4xx answer stops the run at once,
except in step 1, where K3s's ingress can answer 404 while Rancher starts.
Outside the waits, any failed request stops the run. A body that is not JSON
stops it with the request's method and path, never its token.

It never prints a password, the Entra client secret, the connection string, a
session token or the agent's token. It does print one thing that is sensitive:
the cluster registration command of step 6, which you have to run. That command
holds a registration token and Rancher's host name, so run it and paste it
nowhere; the script says so each time it prints it. The Secret of step 9 is the
script's one write to the AKS cluster, and the one object there that Git does
not describe; you apply the registration manifest yourself. Its admin session
is logged out when the run ends, whether it succeeds or fails.
The settings are names, URLs and IDs, never secrets; they come from Terraform:

    tools/tf.sh permanent output -json rancher_configuration \\
      | uv run python tools/lab/configure_rancher_azure.py --settings -

Rancher's v3 token API is deprecated since Rancher 2.14 but still served by the
pinned 2.15; move step 8 to ``tokens.ext.cattle.io`` before Rancher removes it.

Exit status: 0 when Rancher is configured, 1 when a step fails (fix the cause and
run it again), 2 on a usage error.
"""

from __future__ import annotations

import argparse
import base64
import json
import re
import secrets
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from types import TracebackType
from typing import Any, Protocol, TextIO

import httpx
from azure.core.exceptions import AzureError, ResourceNotFoundError
from azure.identity import AzureCliCredential
from azure.keyvault.secrets import SecretClient

JSON = dict[str, Any]

READ_VERBS = ("get", "list", "watch")
# The agent-readonly cluster role (REQ-050.1, security-design.md SD-4). Nothing on
# Secrets, no write verb, no wildcard. Events are listed in both API groups.
AGENT_READ_RULES: tuple[JSON, ...] = (
    {
        "apiGroups": [""],
        "resources": ["events", "namespaces", "nodes", "pods", "pods/log", "services"],
        "verbs": list(READ_VERBS),
    },
    {"apiGroups": ["apps"], "resources": ["deployments", "replicasets"], "verbs": list(READ_VERBS)},
    {"apiGroups": ["events.k8s.io"], "resources": ["events"], "verbs": list(READ_VERBS)},
)
LOGIN_ONLY_GLOBAL_ROLE = "user-base"
FLEET_WORKSPACE = "fleet-default"
CLOUD_LABEL = "azure"
GLOBAL_ROLE_BINDINGS = "/v1/management.cattle.io.globalrolebindings"
ENTRA_AUTH_CONFIG = "/v3/authConfigs/azuread"
ENTRA_LOGIN = "https://login.microsoftonline.com/"
ENTRA_GRAPH = "https://graph.microsoft.com"
AGENT_CREDENTIAL_DESCRIPTION = (
    "sre-agent read token, issued by tools/lab/configure_rancher_azure.py"
)
MILLISECONDS_PER_DAY = 86_400_000
GUID = re.compile(r"^[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}$")
VAULT_URL = re.compile(r"^https://[a-z0-9-]{3,24}\.vault\.azure\.net/?$")
RANCHER_URL = re.compile(r"^https://[a-z0-9]([a-z0-9.-]*[a-z0-9])?$")
# The resource ID of an Application Insights component, as azurerm writes it.
COMPONENT_ID = re.compile(
    r"^/subscriptions/[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}"
    r"/resourceGroups/[A-Za-z0-9._()-]{1,90}"
    r"/providers/Microsoft\.Insights/components/[A-Za-z0-9._()-]{1,255}$"
)
INGESTION_ENDPOINT = re.compile(r"^https://[a-z0-9]([a-z0-9.-]*[a-z0-9])?/?$")
RESOURCE_MANAGER = "https://management.azure.com"
RESOURCE_MANAGER_SCOPE = "https://management.azure.com/.default"
# Microsoft.Insights/components, whose properties.ConnectionString is read-only.
COMPONENTS_API_VERSION = "2020-02-02"
# What platform/otel-collector/values-azure.yaml names (secretKeyRef).
COLLECTOR_NAMESPACE = "observability"
COLLECTOR_SECRET_NAME = "otel-collector-azure"  # noqa: S105 (a Secret's name, not a value)
COLLECTOR_SECRET_KEY = "connection-string"  # noqa: S105 (a key's name, not a value)


class ConfigureError(Exception):
    """A step failed. The message is safe to print: it never holds a secret."""


class RancherError(ConfigureError):
    """A Rancher API call failed."""


class RancherNotReadyError(RancherError):
    """Rancher did not answer this time: a connection error, a timeout or a 5xx.

    A polling loop counts it as "not ready yet" until its deadline; anywhere
    else it fails the step like any other RancherError.
    """


@dataclass(frozen=True)
class Settings:
    """Names, URLs, IDs and limits. No secret is ever a setting."""

    # From the Terraform output rancher_configuration (infra/azure/permanent).
    rancher_url: str
    tenant_id: str
    application_id: str
    operator_object_id: str
    key_vault_url: str
    rancher_key_vault_url: str
    # The resource ID of appi-sre-demo: an identifier, not its connection string.
    demo_telemetry_component_id: str
    # Names of Key Vault secrets (the values never appear in this file).
    admin_credential_name: str = "rancher-bootstrap-password"
    entra_credential_name: str = "rancher-entra-client-secret"
    agent_credential_name: str = "rancher-agent-token"
    # The defaults match infra/azure/lab.
    cluster_name: str = "aks-sre-lab"
    cluster_resource_group: str = "rg-sre-lab-env"
    agent_username: str = "sre-agent"
    role_template_name: str = "agent-readonly"
    gitrepo_name: str = "sre-lab-platform"
    repo_url: str = "https://github.com/andrefellipe/multi-cloud-agentic-sre"
    branch: str = "main"
    fleet_path: str = "platform"
    token_ttl_days: int = 30
    wait_seconds: float = 1800.0
    # How long step 9 waits for Fleet to create the Collector's namespace, at
    # most; never longer than wait_seconds.
    namespace_wait_seconds: float = 600.0
    poll_seconds: float = 10.0

    @property
    def operator_principal_id(self) -> str:
        """Your identity as Rancher's Entra provider names it."""
        return f"azuread_user://{self.operator_object_id}"


@dataclass(frozen=True)
class Clock:
    """Time functions, replaced in tests so that waits take no real time."""

    sleep: Callable[[float], None] = time.sleep
    monotonic: Callable[[], float] = time.monotonic


@dataclass
class Console:
    """Prints progress and errors, with every registered secret value redacted."""

    out: TextIO = field(default_factory=lambda: sys.stdout)
    err: TextIO = field(default_factory=lambda: sys.stderr)
    _secrets: set[str] = field(default_factory=set, init=False, repr=False)

    def secret(self, value: str) -> str:
        """Register ``value`` so that it is never printed, and return it."""
        if value:
            self._secrets.add(value)
        return value

    def redact(self, text: str) -> str:
        """Return ``text`` with every registered secret value replaced."""
        for value in sorted(self._secrets, key=len, reverse=True):
            text = text.replace(value, "[redacted]")
        return text

    def say(self, text: str) -> None:
        print(self.redact(text), file=self.out, flush=True)

    def error(self, text: str) -> None:
        print(f"configure_rancher_azure: {self.redact(text)}", file=self.err, flush=True)


class SecretStore(Protocol):
    """Key Vault secrets, as this script uses them. Replaced by a fake in tests."""

    def get(self, vault_url: str, name: str) -> str | None:
        """Return the secret's current value, or None when the vault has no such secret."""
        ...

    def set(self, vault_url: str, name: str, value: str) -> None:
        """Store ``value`` as the secret's new version."""
        ...


class KeyVaultSecrets:
    """Key Vault through your own ``az login`` sign-in: no key, no stored credential."""

    def __init__(self) -> None:
        self._credential = AzureCliCredential()

    def _client(self, vault_url: str) -> SecretClient:
        return SecretClient(vault_url=vault_url, credential=self._credential)

    def get(self, vault_url: str, name: str) -> str | None:
        try:
            return self._client(vault_url).get_secret(name).value
        except ResourceNotFoundError:
            return None

    def set(self, vault_url: str, name: str, value: str) -> None:
        self._client(vault_url).set_secret(name, value)


def _cli_token() -> str:
    """Return a Resource Manager token for your own ``az login`` sign-in."""
    return str(AzureCliCredential().get_token(RESOURCE_MANAGER_SCOPE).token)


def _is_connection_string(value: str) -> bool:
    """Return True when ``value`` has the form of an Application Insights connection string.

    That is ``Key=Value`` pairs joined by semicolons, with no white space, an
    ``InstrumentationKey`` that is a GUID and an HTTPS ``IngestionEndpoint``.
    """
    if not value or any(character.isspace() for character in value):
        return False
    fields = dict(part.split("=", 1) for part in value.split(";") if "=" in part)
    return bool(
        GUID.fullmatch(fields.get("InstrumentationKey", ""))
        and INGESTION_ENDPOINT.fullmatch(fields.get("IngestionEndpoint", ""))
    )


class ResourceManager:
    """Azure Resource Manager through your own ``az login`` sign-in, for one read.

    The token source and the transport are replaced in tests. Errors name the
    resource and the HTTP status only, never a response body.
    """

    def __init__(
        self,
        token: Callable[[], str] | None = None,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._token = token or _cli_token
        self._transport = transport

    def connection_string(self, component_id: str, console: Console) -> str:
        """Return the connection string of an Application Insights resource (ADR-0016).

        The value is registered with ``console`` before anything else is done
        with it, and refused unless it looks like a connection string.
        """
        name = component_id.rsplit("/", 1)[-1]
        try:
            bearer = console.secret(self._token())
        except AzureError as error:
            raise ConfigureError(
                "could not get a Resource Manager token from your az login sign-in: "
                f"{type(error).__name__}"
            ) from error
        try:
            with httpx.Client(
                base_url=RESOURCE_MANAGER, transport=self._transport, timeout=30.0
            ) as client:
                response = client.get(
                    component_id,
                    params={"api-version": COMPONENTS_API_VERSION},
                    headers={"Authorization": f"Bearer {bearer}", "Accept": "application/json"},
                )
        except httpx.HTTPError as error:
            raise ConfigureError(
                f"reading the Application Insights resource {name} failed: {type(error).__name__}"
            ) from error
        if response.status_code == 404:
            raise ConfigureError(
                f"the Application Insights resource {name} does not exist yet. Apply "
                "infra/azure/permanent from the merged main, then run this again"
            )
        if response.status_code != 200:
            raise ConfigureError(
                f"reading the Application Insights resource {name} failed: "
                f"HTTP {response.status_code}"
            )
        try:
            payload = response.json()
        except ValueError:
            payload = None
        properties = payload.get("properties") if isinstance(payload, dict) else None
        found = properties.get("ConnectionString") if isinstance(properties, dict) else None
        value = console.secret(found) if isinstance(found, str) else ""
        if not _is_connection_string(value):
            raise ConfigureError(
                f"Azure returned no usable connection string for {name}: it is empty or "
                "malformed, so nothing was written"
            )
        return value


def _items(collection: JSON) -> list[JSON]:
    data = collection.get("data")
    if not isinstance(data, list):
        raise RancherError("Rancher answered a list request without a data list")
    return [item for item in data if isinstance(item, dict)]


def _text(obj: Mapping[str, Any], key: str) -> str:
    value = obj.get(key)
    if not isinstance(value, str) or not value:
        raise RancherError(f"Rancher's answer has no {key}")
    return value


class RancherAPI:
    """A signed-in session with Rancher's API. Errors never quote request bodies."""

    def __init__(
        self,
        rancher_url: str,
        token: str,
        console: Console,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._console = console
        self._client = httpx.Client(
            base_url=rancher_url,
            transport=transport,
            timeout=30.0,
            headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
        )

    def __enter__(self) -> RancherAPI:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self._client.close()

    def _send(
        self,
        method: str,
        path: str,
        body: JSON | None = None,
        params: Mapping[str, str] | None = None,
    ) -> httpx.Response:
        try:
            return self._client.request(method, path, json=body, params=params)
        except httpx.TransportError as error:
            raise RancherNotReadyError(f"{method} {path} failed: {type(error).__name__}") from error
        except httpx.HTTPError as error:
            raise RancherError(f"{method} {path} failed: {type(error).__name__}") from error

    def _decode(self, method: str, path: str, response: httpx.Response) -> JSON:
        if response.status_code >= 300:
            detail = ""
            try:
                payload = response.json()
                if isinstance(payload, dict):
                    detail = f" {payload.get('code', '')}: {str(payload.get('message', ''))[:200]}"
            except ValueError:
                pass
            failure = RancherNotReadyError if response.status_code >= 500 else RancherError
            raise failure(
                self._console.redact(f"{method} {path} failed: HTTP {response.status_code}{detail}")
            )
        if not response.content:
            return {}
        try:
            payload = response.json()
        except ValueError as error:
            raise RancherError(
                f"{method} {path} returned a body that is not JSON (HTTP {response.status_code})"
            ) from error
        if not isinstance(payload, dict):
            raise RancherError(f"{method} {path} returned something other than an object")
        return payload

    def get(self, path: str, params: Mapping[str, str] | None = None) -> JSON:
        return self._decode("GET", path, self._send("GET", path, params=params))

    def get_optional(self, path: str) -> JSON | None:
        """Return the object at ``path``, or None when Rancher answers 404."""
        response = self._send("GET", path)
        if response.status_code == 404:
            return None
        return self._decode("GET", path, response)

    def post(self, path: str, body: JSON, params: Mapping[str, str] | None = None) -> JSON:
        return self._decode("POST", path, self._send("POST", path, body, params))

    def put(self, path: str, body: JSON) -> JSON:
        return self._decode("PUT", path, self._send("PUT", path, body))

    def delete(self, path: str) -> None:
        self._decode("DELETE", path, self._send("DELETE", path))


def read_secret(store: SecretStore, vault_url: str, name: str, how_to_create: str) -> str:
    """Return the value of a Key Vault secret that must already exist."""
    value = store.get(vault_url, name)
    if not value:
        raise ConfigureError(f"the Key Vault secret {name} has no value. {how_to_create}")
    return value


def poll[T](
    read: Callable[[], T | None],
    clock: Clock,
    wait_seconds: float,
    poll_seconds: float,
    timeout_message: str,
    on_first_wait: Callable[[], None] | None = None,
) -> T:
    """Call ``read`` until it returns something other than None, and return that.

    A ``RancherNotReadyError`` from ``read`` (a connection error, a timeout or a
    5xx) counts as "not ready yet", like None; any other error, a 4xx among
    them, stops the wait at once. When ``wait_seconds`` have passed, it raises
    ``ConfigureError`` with ``timeout_message`` and, when the last attempt
    failed, that failure. ``on_first_wait`` runs once, before the first sleep.
    """
    deadline = clock.monotonic() + wait_seconds
    waiting = False
    while True:
        last = ""
        try:
            value = read()
        except RancherNotReadyError as error:
            value = None
            last = str(error)
        if value is not None:
            return value
        if clock.monotonic() >= deadline:
            raise ConfigureError(
                f"{timeout_message} (last error: {last})" if last else timeout_message
            )
        if on_first_wait is not None and not waiting:
            on_first_wait()
            waiting = True
        clock.sleep(poll_seconds)


def wait_for_rancher(
    rancher_url: str, settings: Settings, clock: Clock, transport: httpx.BaseTransport | None
) -> None:
    """Return once Rancher answers ``/ping`` with ``pong``.

    Unlike the other waits, every answer but ``pong`` means "not ready yet",
    4xx included: while Rancher starts, K3s's ingress can answer ``/ping`` with a
    404 until Rancher's own route exists.
    """
    deadline = clock.monotonic() + settings.wait_seconds
    with httpx.Client(base_url=rancher_url, transport=transport, timeout=10.0) as client:
        while True:
            try:
                response = client.get("/ping")
                if response.status_code == 200 and response.text.strip() == "pong":
                    return
                last = f"HTTP {response.status_code}"
            except httpx.HTTPError as error:
                last = type(error).__name__
            if clock.monotonic() >= deadline:
                raise ConfigureError(
                    f"Rancher did not answer at {rancher_url} (last answer: {last}). Check that "
                    "your address is in the allow-list, and read the host's log with "
                    "az vm run-command: journalctl -t rancher-bootstrap"
                )
            clock.sleep(settings.poll_seconds)


def login(
    rancher_url: str, username: str, password: str, transport: httpx.BaseTransport | None
) -> str:
    """Sign in as a local user and return the session's bearer token."""
    body = {
        "type": "localProvider",
        "username": username,
        "password": password,
        "responseType": "json",
        "description": f"configure_rancher_azure.py session ({username})",
    }
    try:
        with httpx.Client(base_url=rancher_url, transport=transport, timeout=30.0) as client:
            response = client.post("/v1-public/login", json=body)
    except httpx.HTTPError as error:
        raise ConfigureError(f"signing in as {username} failed: {type(error).__name__}") from error
    if response.status_code not in (200, 201):
        raise ConfigureError(
            f"Rancher refused the sign-in as {username} (HTTP {response.status_code})"
        )
    try:
        payload = response.json()
    except ValueError as error:
        raise ConfigureError(
            f"POST /v1-public/login returned a body that is not JSON (HTTP {response.status_code})"
        ) from error
    if not isinstance(payload, dict):
        raise ConfigureError("POST /v1-public/login returned something other than an object")
    return _text(payload, "token")


def end_session(api: RancherAPI, token: str, console: Console) -> None:
    """Log the session out once it is no longer needed.

    Rancher refuses to delete the token of the session that makes the request
    ("Use logout instead"), so the session logs itself out.
    """
    try:
        api.post("/v3/tokens", {}, {"action": "logout"})
    except RancherError as error:
        name = token.split(":", 1)[0]
        console.say(f"Note: could not log out the session {name}; it expires on its own. {error}")


def keep_admin_password(api: RancherAPI, password: str, console: Console) -> None:
    """Clear the change-on-first-login flag by setting the same password.

    Rancher marks a bootstrap admin password as one to change at first login.
    Kept as it is, the password in Key Vault stays valid for break-glass use.
    """
    admins = _items(api.get("/v3/users", {"username": "admin"}))
    if len(admins) != 1:
        raise RancherError(f"expected one local admin user, found {len(admins)}")
    if admins[0].get("mustChangePassword"):
        admin_id = _text(admins[0], "id")
        api.post(f"/v3/users/{admin_id}", {"newPassword": password}, {"action": "setpassword"})
        console.say("Admin: kept the Key Vault password as the break-glass password.")


def ensure_setting(api: RancherAPI, name: str, value: str, console: Console) -> None:
    if api.get(f"/v3/settings/{name}").get("value") != value:
        api.put(f"/v3/settings/{name}", {"value": value})
        console.say(f"Setting {name}: set.")


def ensure_entra_sign_in(
    api: RancherAPI, settings: Settings, client_secret: str, console: Console
) -> None:
    """Turn on Microsoft Entra ID sign-in for your identity only (REQ-021.1).

    The fields are those of Rancher 2.15's AzureADConfig. Access mode
    ``required`` admits only the listed principals; the app registration itself
    also admits only users assigned to it. MFA is enforced by Entra, not here.
    """
    tenant = f"{ENTRA_LOGIN}{settings.tenant_id}/oauth2/v2.0"
    current = api.get(ENTRA_AUTH_CONFIG)
    links = current.get("links")
    target = links.get("self") if isinstance(links, dict) else None
    api.put(
        target if isinstance(target, str) and target else ENTRA_AUTH_CONFIG,
        {
            "type": "azureADConfig",
            "name": "azuread",
            "enabled": True,
            "accessMode": "required",
            "allowedPrincipalIds": [settings.operator_principal_id],
            "tenantId": settings.tenant_id,
            "applicationId": settings.application_id,
            "applicationSecret": client_secret,
            "endpoint": ENTRA_LOGIN,
            "graphEndpoint": ENTRA_GRAPH,
            "tokenEndpoint": f"{tenant}/token",
            "authEndpoint": f"{tenant}/authorize",
            "rancherUrl": f"{settings.rancher_url}/verify-auth-azure",
        },
    )
    console.say("Sign-in: Microsoft Entra ID, required for the operator identity only.")


def ensure_operator_is_admin(api: RancherAPI, principal_id: str, console: Console) -> None:
    """Make your Entra identity a Rancher admin, before its first sign-in.

    Rancher's v3 API binds a global role only to an existing user or to a group,
    and you have no Rancher user until you sign in. A binding created through
    Rancher's Kubernetes API (/v1) may name the user principal instead: Rancher
    then creates the user for that principal and binds the role to it
    (Rancher 2.15, GlobalRoleBinding.userPrincipalName).
    """
    for binding in _items(api.get(GLOBAL_ROLE_BINDINGS)):
        if (
            binding.get("globalRoleName") == "admin"
            and binding.get("userPrincipalName") == principal_id
        ):
            return
    api.post(
        GLOBAL_ROLE_BINDINGS,
        {
            "type": "management.cattle.io.globalrolebinding",
            "metadata": {"generateName": "grb-"},
            "globalRoleName": "admin",
            "userPrincipalName": principal_id,
        },
    )
    console.say("Sign-in: the operator identity is a Rancher admin.")


RuleKey = tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...], tuple[str, ...]]


def _rule_set(rules: object) -> set[RuleKey]:
    """Return rules in a comparable form, ignoring order and empty fields."""
    if not isinstance(rules, list):
        return set()
    return {
        (
            tuple(sorted(rule.get("apiGroups") or [])),
            tuple(sorted(rule.get("resources") or [])),
            tuple(sorted(rule.get("resourceNames") or [])),
            tuple(sorted(rule.get("verbs") or [])),
        )
        for rule in rules
        if isinstance(rule, dict)
    }


def ensure_role_template(api: RancherAPI, name: str, console: Console) -> str:
    """Create or correct the read-only cluster role and return its ID (REQ-050.1)."""
    body: JSON = {
        "type": "roleTemplate",
        "name": name,
        "description": "Read-only access for the SRE agent: no Secrets, no write verb (REQ-050.1).",
        "context": "cluster",
        "rules": [dict(rule) for rule in AGENT_READ_RULES],
        "roleTemplateIds": [],
        "administrative": False,
        "clusterCreatorDefault": False,
        "projectCreatorDefault": False,
        "external": False,
        "hidden": False,
        "locked": False,
    }
    found = _items(api.get("/v3/roletemplates", {"name": name}))
    if not found:
        console.say(f"Role {name}: created.")
        return _text(api.post("/v3/roletemplates", body), "id")
    template = found[0]
    template_id = _text(template, "id")
    drifted = _rule_set(template.get("rules")) != _rule_set(list(AGENT_READ_RULES))
    if drifted or template.get("roleTemplateIds") or template.get("context") != "cluster":
        api.put(f"/v3/roletemplates/{template_id}", body)
        console.say(f"Role {name}: corrected to the read-only rules.")
    return template_id


def ensure_agent_user(api: RancherAPI, username: str, password: str, console: Console) -> str:
    """Create the agent's local user, or give it a new password, and return its ID."""
    found = _items(api.get("/v3/users", {"username": username}))
    if not found:
        created = api.post(
            "/v3/users",
            {
                "type": "user",
                "username": username,
                "name": username,
                "description": "The SRE agent's read-only identity (REQ-050.1).",
                "password": password,
                "mustChangePassword": False,
                "enabled": True,
            },
        )
        console.say(f"User {username}: created.")
        return _text(created, "id")
    user_id = _text(found[0], "id")
    api.post(f"/v3/users/{user_id}", {"newPassword": password}, {"action": "setpassword"})
    if found[0].get("enabled") is False:
        api.put(f"/v3/users/{user_id}", {"enabled": True})
    return user_id


def ensure_login_access_only(api: RancherAPI, user_id: str, console: Console) -> None:
    """Leave the user exactly one global role: login access."""
    bindings = _items(api.get("/v3/globalrolebindings", {"userId": user_id}))
    for binding in bindings:
        if binding.get("globalRoleId") != LOGIN_ONLY_GLOBAL_ROLE:
            api.delete(f"/v3/globalrolebindings/{_text(binding, 'id')}")
            console.say(f"User: removed the global role {binding.get('globalRoleId')}.")
    if not any(b.get("globalRoleId") == LOGIN_ONLY_GLOBAL_ROLE for b in bindings):
        api.post(
            "/v3/globalrolebindings",
            {
                "type": "globalRoleBinding",
                "globalRoleId": LOGIN_ONLY_GLOBAL_ROLE,
                "userId": user_id,
            },
        )


def ensure_cluster(api: RancherAPI, name: str, console: Console) -> str:
    """Create the imported cluster record labelled cloud=azure, and return its ID (REQ-022)."""
    found = _items(api.get("/v3/clusters", {"name": name}))
    if not found:
        created = api.post(
            "/v3/clusters",
            {
                "type": "cluster",
                "name": name,
                "description": "The lab's AKS cluster, imported; Fleet targets it by cloud=azure.",
                "labels": {"cloud": CLOUD_LABEL},
            },
        )
        console.say(f"Cluster {name}: created as an imported cluster.")
        return _text(created, "id")
    cluster = found[0]
    cluster_id = _text(cluster, "id")
    found_labels = cluster.get("labels")
    labels: JSON = found_labels if isinstance(found_labels, dict) else {}
    if labels.get("cloud") != CLOUD_LABEL:
        api.put(f"/v3/clusters/{cluster_id}", {"labels": {**labels, "cloud": CLOUD_LABEL}})
        console.say(f"Cluster {name}: labelled cloud={CLOUD_LABEL}.")
    return cluster_id


def ensure_cluster_binding(
    api: RancherAPI, cluster_id: str, user_id: str, role_template_id: str, console: Console
) -> None:
    """Bind the user to the cluster with the read-only role, and with nothing else."""
    bindings = _items(
        api.get("/v3/clusterroletemplatebindings", {"clusterId": cluster_id, "userId": user_id})
    )
    for binding in bindings:
        if binding.get("roleTemplateId") != role_template_id:
            api.delete(f"/v3/clusterroletemplatebindings/{_text(binding, 'id')}")
            console.say(f"Cluster: removed the extra role {binding.get('roleTemplateId')}.")
    if not any(b.get("roleTemplateId") == role_template_id for b in bindings):
        api.post(
            "/v3/clusterroletemplatebindings",
            {
                "type": "clusterRoleTemplateBinding",
                "clusterId": cluster_id,
                "userId": user_id,
                "roleTemplateId": role_template_id,
            },
        )


def registration_command(api: RancherAPI, cluster_id: str, settings: Settings, clock: Clock) -> str:
    """Return the cluster's ``kubectl apply`` registration command, creating a token if needed."""
    query = {"clusterId": cluster_id}
    if not _items(api.get("/v3/clusterregistrationtokens", query)):
        api.post(
            "/v3/clusterregistrationtokens",
            {"type": "clusterRegistrationToken", "clusterId": cluster_id},
        )

    def first_command() -> str | None:
        commands = [
            t.get("command") for t in _items(api.get("/v3/clusterregistrationtokens", query))
        ]
        ready = [command for command in commands if isinstance(command, str) and command]
        return ready[0] if ready else None

    return poll(
        first_command,
        clock,
        settings.wait_seconds,
        settings.poll_seconds,
        "Rancher has not produced a registration command for the cluster",
    )


def _cluster_ready(cluster: JSON) -> bool:
    """Return True when Rancher reports the cluster's Ready condition as True.

    A cluster record reads "active" for a moment after it is created, before
    Rancher adds any conditions, so its state alone does not show that the
    cluster agent has connected.
    """
    conditions = cluster.get("conditions")
    return isinstance(conditions, list) and any(
        isinstance(c, dict) and c.get("type") == "Ready" and c.get("status") == "True"
        for c in conditions
    )


def ensure_cluster_active(
    api: RancherAPI, cluster_id: str, settings: Settings, clock: Clock, console: Console
) -> None:
    """Print the registration commands until Rancher reports the cluster Ready, and wait."""
    if _cluster_ready(api.get(f"/v3/clusters/{cluster_id}")):
        return
    command = registration_command(api, cluster_id, settings, clock)
    console.say(
        "Register the AKS cluster: in a second terminal, signed in with az login, run\n"
        f"    az aks get-credentials --resource-group {settings.cluster_resource_group} "
        f"--name {settings.cluster_name}\n"
        "    kubelogin convert-kubeconfig -l azurecli\n"
        f"    {command}\n"
        "WARNING: the last command holds a registration token and Rancher's host name. "
        "Run it; do not paste it into a chat, an issue, a pull request or a file.\n"
        "Waiting for Rancher to report the cluster Ready..."
    )
    poll(
        lambda: True if _cluster_ready(api.get(f"/v3/clusters/{cluster_id}")) else None,
        clock,
        settings.wait_seconds,
        settings.poll_seconds,
        f"the cluster {settings.cluster_name} did not turn Ready. Check that the "
        "registration command ran, and the cattle-system pods on AKS",
    )
    console.say(f"Cluster {settings.cluster_name}: ready, with the Rancher ID {cluster_id}.")


def ensure_gitrepo(api: RancherAPI, settings: Settings, console: Console) -> None:
    """Point Fleet at platform/ on main, for clusters labelled cloud=azure (REQ-022)."""
    if not settings.repo_url.startswith("https://"):
        raise ConfigureError("the repository URL must use HTTPS")
    target = {
        "name": f"cloud-{CLOUD_LABEL}",
        "clusterSelector": {"matchLabels": {"cloud": CLOUD_LABEL}},
    }
    spec: JSON = {
        "repo": settings.repo_url,
        "branch": settings.branch,
        "paths": [settings.fleet_path],
        "targets": [target],
    }
    path = f"/v1/fleet.cattle.io.gitrepos/{FLEET_WORKSPACE}/{settings.gitrepo_name}"
    existing = api.get_optional(path)
    if existing is None:
        metadata = {"name": settings.gitrepo_name, "namespace": FLEET_WORKSPACE}
        api.post(
            "/v1/fleet.cattle.io.gitrepos",
            {"type": "fleet.cattle.io.gitrepo", "metadata": metadata, "spec": spec},
        )
        console.say(f"Fleet: GitRepo {settings.gitrepo_name} created.")
        return
    found_spec = existing.get("spec")
    current: JSON = found_spec if isinstance(found_spec, dict) else {}
    if all(current.get(key) == value for key, value in spec.items()) and not current.get(
        "clientSecretName"
    ):
        return
    updated = {key: value for key, value in current.items() if key != "clientSecretName"}
    api.put(path, {**existing, "spec": {**updated, **spec}})
    console.say(f"Fleet: GitRepo {settings.gitrepo_name} corrected.")


def ensure_collector_secret(
    api: RancherAPI,
    cluster_id: str,
    connection_string: str,
    settings: Settings,
    clock: Clock,
    console: Console,
) -> None:
    """Create or update the Collector's Secret on the AKS cluster (REQ-024, ADR-0016).

    It goes through Rancher's Kubernetes API proxy for the cluster, with the
    admin session. The namespace belongs to Fleet's Helm release of the
    Collector, so it is waited for and never created here. The Secret holds
    one key and is written only when it is missing or differs.
    """
    namespace = f"/k8s/clusters/{cluster_id}/api/v1/namespaces/{COLLECTOR_NAMESPACE}"
    poll(
        lambda: api.get_optional(namespace),
        clock,
        min(settings.wait_seconds, settings.namespace_wait_seconds),
        settings.poll_seconds,
        f"the namespace {COLLECTOR_NAMESPACE} is not on {settings.cluster_name} yet, so "
        f"the Secret {COLLECTOR_SECRET_NAME} was not written. Fleet creates the namespace "
        "when it deploys the Collector's bundle; run this script again once Fleet has "
        "deployed",
        on_first_wait=lambda: console.say(
            f"Waiting for Fleet to create the namespace {COLLECTOR_NAMESPACE} ..."
        ),
    )

    encoded = console.secret(base64.b64encode(connection_string.encode()).decode("ascii"))
    wanted = {COLLECTOR_SECRET_KEY: encoded}
    path = f"{namespace}/secrets/{COLLECTOR_SECRET_NAME}"
    existing = api.get_optional(path)
    if existing is None:
        api.post(
            f"{namespace}/secrets",
            {
                "apiVersion": "v1",
                "kind": "Secret",
                "metadata": {"name": COLLECTOR_SECRET_NAME, "namespace": COLLECTOR_NAMESPACE},
                "type": "Opaque",
                "data": wanted,
            },
        )
        console.say(f"Secret {COLLECTOR_SECRET_NAME}: created in {COLLECTOR_NAMESPACE}.")
        return
    current = existing.get("data")
    if isinstance(current, dict):
        for value in current.values():
            if isinstance(value, str):
                console.secret(value)
    if current == wanted:
        return
    # The whole object goes back with its resourceVersion, so a change made
    # between the read and this write is refused, not overwritten.
    replaced = {key: value for key, value in existing.items() if key != "stringData"}
    api.put(path, {**replaced, "data": wanted})
    console.say(
        f"Secret {COLLECTOR_SECRET_NAME}: updated in {COLLECTOR_NAMESPACE}. Running Collector "
        "pods keep the old value until they restart: kubectl --namespace "
        f"{COLLECTOR_NAMESPACE} rollout restart deployment otel-collector"
    )


def rotate_agent_token(
    agent_password: str,
    store: SecretStore,
    settings: Settings,
    console: Console,
    transport: httpx.BaseTransport | None,
) -> None:
    """Issue the agent's 30-day token, store it, then delete every other token of the agent.

    Every other token goes, not only those this script issued: a token of
    ``sre-agent`` that someone made by hand, or a session an interrupted run
    left behind, would otherwise stay valid beside the one in Key Vault. The
    token is not scoped to one cluster; that is decided with the tool gateway.
    """
    url = settings.rancher_url
    session = console.secret(login(url, settings.agent_username, agent_password, transport))
    session_name = session.split(":", 1)[0]
    with RancherAPI(url, session, console, transport) as agent:
        try:
            ttl = settings.token_ttl_days * MILLISECONDS_PER_DAY
            created = agent.post(
                "/v3/tokens",
                {"type": "token", "description": AGENT_CREDENTIAL_DESCRIPTION, "ttl": ttl},
            )
            token = console.secret(_text(created, "token"))
            new_name = token.split(":", 1)[0]
            store.set(settings.key_vault_url, settings.agent_credential_name, token)
            # Rancher sets expiresAt on a token's first use, so read the stored token
            # back with itself: that shows its expiry and proves it signs in.
            with RancherAPI(url, token, console, transport) as stored:
                expires = stored.get(f"/v3/tokens/{new_name}").get("expiresAt")
            console.say(
                f"Token: a new {settings.agent_username} token, which signs in and expires "
                f"{expires or f'in {settings.token_ttl_days} days'}, is in the Key Vault secret "
                f"{settings.agent_credential_name}."
            )
            # The list holds the agent's own tokens only. This session is not
            # deleted here: Rancher refuses that, and it logs out just below.
            for old in _items(agent.get("/v3/tokens")):
                name = old.get("name")
                if isinstance(name, str) and name not in (new_name, session_name):
                    agent.delete(f"/v3/tokens/{name}")
        finally:
            end_session(agent, session, console)


def configure(
    settings: Settings,
    store: SecretStore,
    resource_manager: ResourceManager,
    clock: Clock,
    console: Console,
    transport: httpx.BaseTransport | None = None,
) -> None:
    """Run every step in order. Each one is safe to repeat."""
    url = settings.rancher_url
    console.say("Waiting for Rancher ...")
    wait_for_rancher(url, settings, clock, transport)
    password = console.secret(
        read_secret(
            store,
            settings.rancher_key_vault_url,
            settings.admin_credential_name,
            "The Rancher host writes it at first boot; read its log with az vm run-command: "
            "journalctl -t rancher-bootstrap",
        )
    )
    client_secret = console.secret(
        read_secret(
            store,
            settings.key_vault_url,
            settings.entra_credential_name,
            "Create the sre-lab-rancher app registration's client secret and store it there "
            "(docs/runbooks, or the PR description's steps)",
        )
    )
    # Read with the other inputs, before any change: a missing resource or a
    # malformed value stops the run here (it registers the value itself).
    connection_string = resource_manager.connection_string(
        settings.demo_telemetry_component_id, console
    )
    admin_session = console.secret(login(url, "admin", password, transport))
    agent_password = console.secret(secrets.token_urlsafe(32))
    with RancherAPI(url, admin_session, console, transport) as api:
        try:
            keep_admin_password(api, password, console)
            ensure_setting(api, "server-url", url, console)
            ensure_entra_sign_in(api, settings, client_secret, console)
            ensure_operator_is_admin(api, settings.operator_principal_id, console)
            role_template_id = ensure_role_template(api, settings.role_template_name, console)
            user_id = ensure_agent_user(api, settings.agent_username, agent_password, console)
            ensure_login_access_only(api, user_id, console)
            cluster_id = ensure_cluster(api, settings.cluster_name, console)
            ensure_cluster_binding(api, cluster_id, user_id, role_template_id, console)
            ensure_cluster_active(api, cluster_id, settings, clock, console)
            ensure_gitrepo(api, settings, console)
            rotate_agent_token(agent_password, store, settings, console, transport)
            # Last: it waits for Fleet, which the GitRepo above set to work, and
            # a namespace that is late must not hold back the agent's token.
            ensure_collector_secret(api, cluster_id, connection_string, settings, clock, console)
        finally:
            # Also when a step failed: an admin session must not stay valid
            # after the run.
            end_session(api, admin_session, console)
    console.say("Rancher is configured.")


def load_settings(text: str) -> Settings:
    """Build the settings from the JSON of the Terraform output rancher_configuration."""
    try:
        raw = json.loads(text)
    except ValueError as error:
        raise ConfigureError("the settings are not JSON") from error
    if not isinstance(raw, dict):
        raise ConfigureError("the settings must be a JSON object")
    checks = {
        "rancher_url": RANCHER_URL,
        "tenant_id": GUID,
        "application_id": GUID,
        "operator_object_id": GUID,
        "key_vault_url": VAULT_URL,
        "rancher_key_vault_url": VAULT_URL,
        "demo_telemetry_component_id": COMPONENT_ID,
    }
    values: dict[str, str] = {}
    for key, pattern in checks.items():
        value = raw.get(key)
        if not isinstance(value, str) or not pattern.fullmatch(value):
            raise ConfigureError(f"the setting {key} is missing or malformed")
        values[key] = value.rstrip("/")
    return Settings(
        rancher_url=values["rancher_url"],
        tenant_id=values["tenant_id"],
        application_id=values["application_id"],
        operator_object_id=values["operator_object_id"],
        key_vault_url=values["key_vault_url"],
        rancher_key_vault_url=values["rancher_key_vault_url"],
        demo_telemetry_component_id=values["demo_telemetry_component_id"],
    )


def parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Configure the lab's Rancher on Azure: Entra sign-in, the agent's read-only "
        "access, the AKS registration and Fleet. Safe to run again."
    )
    parser.add_argument(
        "--settings",
        required=True,
        metavar="FILE",
        help="JSON of the Terraform output rancher_configuration; - reads standard input",
    )
    parser.add_argument("--cluster-name", default=Settings.cluster_name)
    parser.add_argument("--repo-url", default=Settings.repo_url, help="public HTTPS Git URL")
    parser.add_argument("--branch", default=Settings.branch)
    parser.add_argument(
        "--wait-minutes",
        type=float,
        default=Settings.wait_seconds / 60,
        help="how long each wait may last (default: %(default)s)",
    )
    return parser.parse_args(argv)


def main(
    argv: Sequence[str] | None = None,
    *,
    store: SecretStore | None = None,
    resource_manager: ResourceManager | None = None,
    clock: Clock | None = None,
    transport: httpx.BaseTransport | None = None,
    stdin: TextIO | None = None,
) -> int:
    """Configure Rancher and return the exit status."""
    args = parse_args(argv)
    console = Console()
    try:
        if args.settings == "-":
            text = (stdin or sys.stdin).read()
        else:
            text = Path(args.settings).read_text(encoding="utf-8")
        settings = replace(
            load_settings(text),
            cluster_name=args.cluster_name,
            repo_url=args.repo_url,
            branch=args.branch,
            wait_seconds=args.wait_minutes * 60,
        )
        configure(
            settings,
            store or KeyVaultSecrets(),
            resource_manager or ResourceManager(),
            clock or Clock(),
            console,
            transport,
        )
    except ConfigureError as error:
        console.error(
            f"{error}. Nothing after this step ran; run the script again once it is fixed."
        )
        return 1
    except OSError as error:
        console.error(f"cannot read the settings: {type(error).__name__}")
        return 1
    except AzureError as error:
        # The type only: an SDK message can quote a request.
        console.error(f"a Key Vault call failed: {type(error).__name__}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
