"""Fixtures for the tests of the lab scripts in tools/lab/ (plan Step 11).

AWS is moto, in-process. Rancher is ``FakeRancher``: an in-memory stand-in that
answers the API calls tools/lab/configure_rancher.py makes, with the response
shapes of Rancher 2.15's v1-public login, v3 (Norman) and v1 (Steve) APIs. Every
address and value here is synthetic: example.com names and generated secrets.
"""

import importlib.util
import json
import secrets
import sys
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType
from typing import Any

import boto3
import httpx
import pytest
from moto import mock_aws

LAB_TOOLS = Path(__file__).resolve().parents[3] / "tools" / "lab"
REGION = "us-east-1"
DOMAIN = "example.com"
RANCHER_HOST = f"rancher.{DOMAIN}"
ADMIN_CREDENTIAL = "sre-lab/rancher-admin-password"
AGENT_CREDENTIAL = "sre-lab/rancher-agent-token"
CLUSTER_ID_PARAMETER = "/sre-lab/rancher-cluster-id"

JSON = dict[str, Any]


def load_script(path: Path) -> ModuleType:
    """Load a script from its path: tools/lab/ is a script folder, not a package."""
    spec = importlib.util.spec_from_file_location(path.stem, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="session")
def configure_rancher() -> ModuleType:
    """tools/lab/configure_rancher.py."""
    return load_script(LAB_TOOLS / "configure_rancher.py")


@pytest.fixture(scope="session")
def put_secret_value() -> ModuleType:
    """tools/lab/rancher_host/put_secret_value.py."""
    return load_script(LAB_TOOLS / "rancher_host" / "put_secret_value.py")


@pytest.fixture(scope="session")
def replay_dead_letters() -> ModuleType:
    """tools/lab/replay_dead_letters.py."""
    return load_script(LAB_TOOLS / "replay_dead_letters.py")


@dataclass
class FakeClock:
    """A clock whose sleep only moves time forward, so waits finish at once."""

    now: float = 0.0
    sleeps: list[float] = field(default_factory=list)

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds

    def monotonic(self) -> float:
        return self.now


@pytest.fixture
def clock(configure_rancher: ModuleType) -> tuple[FakeClock, Any]:
    """A fake clock, and the script's Clock built on it."""
    fake = FakeClock()
    return fake, configure_rancher.Clock(sleep=fake.sleep, monotonic=fake.monotonic)


@dataclass
class LabAws:
    """The moto-backed account: what infra/aws/permanent and infra/aws/lab create."""

    session: boto3.Session
    admin_password: str
    user_pool_id: str
    client_secret: str
    operator_sub: str

    def secret_value(self, name: str) -> str | None:
        client = self.session.client("secretsmanager")
        try:
            return client.get_secret_value(SecretId=name)["SecretString"]
        except client.exceptions.ResourceNotFoundException:
            return None

    def agent_token(self) -> str | None:
        """The sre-agent token, from the JSON the Gateway's credential provider reads."""
        stored = self.secret_value(AGENT_CREDENTIAL)
        if stored is None:
            return None
        value = json.loads(stored)
        assert list(value) == ["token"], "the secret holds one key, token"
        return str(value["token"])

    def cluster_id(self) -> str:
        """What the cluster ID parameter, created by infra/aws/lab, holds now."""
        parameter = self.session.client("ssm").get_parameter(Name=CLUSTER_ID_PARAMETER)
        return parameter["Parameter"]["Value"]

    def set_mfa(self, configuration: str) -> None:
        self.session.client("cognito-idp").set_user_pool_mfa_config(
            UserPoolId=self.user_pool_id,
            SoftwareTokenMfaConfiguration={"Enabled": True},
            MfaConfiguration=configuration,
        )


@pytest.fixture
def lab_aws(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[LabAws]:
    """A fake account holding the SSM parameters, both secrets and the Cognito pool."""
    for name in ("AWS_PROFILE", "AWS_DEFAULT_PROFILE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("AWS_CONFIG_FILE", str(tmp_path / "no-config"))
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", str(tmp_path / "no-credentials"))
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    monkeypatch.setenv("AWS_SESSION_TOKEN", "testing")
    monkeypatch.setenv("AWS_DEFAULT_REGION", REGION)
    with mock_aws():
        session = boto3.Session(region_name=REGION)
        ssm = session.client("ssm")
        ssm.put_parameter(Name="/sre-lab/domain-name", Value=DOMAIN, Type="String")
        ssm.put_parameter(Name=CLUSTER_ID_PARAMETER, Value="unset", Type="String")
        admin_password = secrets.token_urlsafe(40)
        sm = session.client("secretsmanager")
        sm.create_secret(Name=ADMIN_CREDENTIAL, SecretString=admin_password)
        sm.create_secret(Name=AGENT_CREDENTIAL)
        cognito = session.client("cognito-idp")
        pool_id = cognito.create_user_pool(PoolName="sre-lab")["UserPool"]["Id"]
        cognito.set_user_pool_mfa_config(
            UserPoolId=pool_id,
            SoftwareTokenMfaConfiguration={"Enabled": True},
            MfaConfiguration="ON",
        )
        client = cognito.create_user_pool_client(
            UserPoolId=pool_id, ClientName="rancher", GenerateSecret=True
        )["UserPoolClient"]
        user = cognito.admin_create_user(
            UserPoolId=pool_id,
            Username="operator",
            UserAttributes=[{"Name": "email", "Value": "operator@example.com"}],
        )["User"]
        sub = next(a["Value"] for a in user["Attributes"] if a["Name"] == "sub")
        yield LabAws(session, admin_password, pool_id, client["ClientSecret"], sub)


def _error(status: int, code: str) -> httpx.Response:
    return httpx.Response(status, json={"type": "error", "code": code, "message": code.lower()})


def _kube_status(status: int, reason: str) -> httpx.Response:
    """A failure as the Kubernetes API reports it: a Status object."""
    return httpx.Response(
        status,
        json={
            "kind": "Status",
            "apiVersion": "v1",
            "status": "Failure",
            "reason": reason,
            "code": status,
            "message": reason.lower(),
        },
    )


def _collection(items: list[JSON]) -> httpx.Response:
    return httpx.Response(200, json={"type": "collection", "data": items})


@dataclass
class FakeRancher:
    """An in-memory Rancher API for configure_rancher.py.

    Switches: ``ready`` (answers /ping), ``reject_logins``, ``refuse_logout``,
    ``refuse_global_role_bindings`` (the /v1 API refuses new bindings), and
    ``polls_until_active``: how many cluster reads after the registration command
    was handed out before Rancher reports the cluster Ready, or None for never.

    As in Rancher 2.15, a new cluster record reads "active" before it has any
    conditions, a session cannot delete its own token (it logs out instead), and a
    token's ``expiresAt`` is set on its first use, as ``expires_on_first_use``.
    """

    admin_password: str
    ready: bool = True
    reject_logins: bool = False
    refuse_logout: bool = False
    refuse_global_role_bindings: bool = False
    polls_until_active: int | None = 1
    expires_on_first_use: str = "2026-12-12T00:00:00Z"
    passwords: dict[str, str] = field(default_factory=dict)
    users: dict[str, JSON] = field(default_factory=dict)
    tokens: dict[str, JSON] = field(default_factory=dict)
    settings: dict[str, str] = field(default_factory=lambda: {"server-url": ""})
    authconfig: JSON = field(default_factory=dict)
    globalrolebindings: dict[str, JSON] = field(default_factory=dict)
    globalroles: dict[str, JSON] = field(default_factory=dict)
    roletemplates: dict[str, JSON] = field(default_factory=dict)
    clusters: dict[str, JSON] = field(default_factory=dict)
    crtbs: dict[str, JSON] = field(default_factory=dict)
    registration_tokens: dict[str, JSON] = field(default_factory=dict)
    gitrepos: dict[str, JSON] = field(default_factory=dict)
    # The imported cluster's own Kubernetes API, behind /k8s/clusters/<id>:
    # how many reads of a namespace answer 404 before Fleet has created it
    # (None for never), and its Secrets, keyed namespace/name.
    namespace_polls_until_created: int | None = 0
    kube_secrets: dict[str, JSON] = field(default_factory=dict)
    calls: list[tuple[str, str]] = field(default_factory=list)
    issued_bearers: list[str] = field(default_factory=list)
    commands_handed_out: int = 0
    _next: int = 0
    _current_token: str | None = None

    def __post_init__(self) -> None:
        self.passwords["admin"] = self.admin_password
        self.users["user-admin"] = {
            "id": "user-admin",
            "type": "user",
            "username": "admin",
            "mustChangePassword": True,
            "enabled": True,
        }
        self.authconfig = {
            "id": "cognito",
            "type": "cognitoConfig",
            "name": "cognito",
            "enabled": False,
            "links": {"self": f"https://{RANCHER_HOST}/v3/cognitoConfigs/cognito"},
        }

    # Helpers for tests ------------------------------------------------------

    def new_id(self, prefix: str) -> str:
        self._next += 1
        return f"{prefix}-{self._next:05d}"

    def writes(self) -> list[tuple[str, str]]:
        return [(method, path) for method, path in self.calls if method != "GET"]

    def user_id(self, username: str) -> str:
        return next(uid for uid, user in self.users.items() if user.get("username") == username)

    def api_tokens_of(self, username: str) -> list[JSON]:
        uid = self.user_id(username)
        return [t for t in self.tokens.values() if t["userId"] == uid and t["kind"] != "session"]

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle)

    # Request handling -------------------------------------------------------

    def handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        self.calls.append((request.method, path))
        if path == "/ping":
            return httpx.Response(200, text="pong") if self.ready else _error(503, "Unavailable")
        if path == "/v1-public/login" and request.method == "POST":
            return self._login(json.loads(request.content))
        caller = self._caller(request)
        if caller is None:
            return _error(401, "Unauthorized")
        body = json.loads(request.content) if request.content else {}
        return self._route(request.method, path, dict(request.url.params), body, caller)

    def _caller(self, request: httpx.Request) -> str | None:
        bearer = request.headers.get("authorization", "").removeprefix("Bearer ")
        name, _, key = bearer.partition(":")
        token = self.tokens.get(name)
        if not token or token["key"] != key:
            return None
        self._current_token = name
        if not token["expiresAt"]:
            token["expiresAt"] = self.expires_on_first_use
        return str(token["userId"])

    def _issue(self, user_id: str, kind: str, description: str, ttl: int = 0) -> JSON:
        name = self.new_id("token")
        key = secrets.token_urlsafe(32)
        self.tokens[name] = {
            "id": name,
            "name": name,
            "type": "token",
            "userId": user_id,
            "kind": kind,
            "description": description,
            "ttl": ttl,
            "expiresAt": "",
            "key": key,
        }
        bearer = f"{name}:{key}"
        self.issued_bearers.append(bearer)
        return {"id": name, "name": name, "type": "token", "token": bearer, "expiresAt": ""}

    def _login(self, body: JSON) -> httpx.Response:
        username = body.get("username", "")
        if self.reject_logins or self.passwords.get(username) != body.get("password"):
            return _error(401, "Unauthorized")
        issued = self._issue(self.user_id(username), "session", body.get("description", ""))
        return httpx.Response(201, json=issued)

    def _route(
        self, method: str, path: str, params: dict[str, str], body: JSON, caller: str
    ) -> httpx.Response:
        parts = path.strip("/").split("/")
        if parts[:2] == ["v3", "tokens"]:
            return self._tokens(method, parts, params, body, caller)
        if caller != "user-admin":
            return _error(403, "Forbidden")
        if parts[:2] == ["k8s", "clusters"]:
            return self._kubernetes(method, parts, body)
        if parts[:2] == ["v3", "settings"]:
            return self._settings(method, parts[2], body)
        if parts[:2] in (
            ["v3", "authConfigs"],
            ["v3", "cognitoConfigs"],
            ["v3", "azureADConfigs"],
        ):
            if method == "PUT":
                self.authconfig.update(body)
            return httpx.Response(200, json=self.authconfig)
        if parts[:2] == ["v3", "users"]:
            return self._users(method, parts, params, body)
        if parts[:2] == ["v3", "clusters"]:
            return self._clusters(method, parts, params, body)
        if parts[:2] == ["v3", "clusterregistrationtokens"]:
            return self._registration_tokens(method, params, body)
        if parts[:2] == ["v1", "fleet.cattle.io.gitrepos"]:
            return self._gitrepos(method, parts, body)
        if parts[:2] == ["v1", "management.cattle.io.globalrolebindings"]:
            return self._v1_globalrolebindings(method, body)
        if parts[:2] == ["v3", "globalrolebindings"]:
            return self._v3_globalrolebindings(method, parts, params, body)
        collections = {
            "roletemplates": (self.roletemplates, "rt"),
            "globalroles": (self.globalroles, "gr"),
            "clusterroletemplatebindings": (self.crtbs, "crtb"),
        }
        store, prefix = collections[parts[1]]
        return self._generic(store, prefix, method, parts, params, body)

    def _generic(
        self,
        store: dict[str, JSON],
        prefix: str,
        method: str,
        parts: list[str],
        params: dict[str, str],
        body: JSON,
    ) -> httpx.Response:
        if method == "GET":
            return _collection([o for o in store.values() if _matches(o, params)])
        if method == "POST":
            new = {**body, "id": self.new_id(prefix)}
            store[new["id"]] = new
            return httpx.Response(201, json=new)
        if method == "PUT":
            store[parts[2]].update(body)
            return httpx.Response(200, json=store[parts[2]])
        store.pop(parts[2])
        return httpx.Response(200, json={})

    def _v3_globalrolebindings(
        self, method: str, parts: list[str], params: dict[str, str], body: JSON
    ) -> httpx.Response:
        """Rancher 2.15's v3 validator: a new binding names exactly one user or one group.

        A binding that names only a user principal is refused, as the real Rancher
        refused it (pkg/api/norman/customization/globalrolebinding/validator.go).
        """
        if method == "POST" and (body.get("userId") is None) == (
            body.get("groupPrincipalId") is None
        ):
            return httpx.Response(
                422,
                json={
                    "type": "error",
                    "code": "InvalidBodyContent",
                    "message": "must contain field [groupPrincipalId] OR field [userId]",
                },
            )
        return self._generic(self.globalrolebindings, "grb", method, parts, params, body)

    def _v1_globalrolebindings(self, method: str, body: JSON) -> httpx.Response:
        """The /v1 (Kubernetes) view of the same bindings, with the webhook and controller rules.

        The webhook needs a user (userName or userPrincipalName) or a group, not both.
        For a binding that names only a user principal, the controller creates the
        Rancher user for that principal and binds the role to it.
        """
        if method == "GET":
            return _collection([_as_v1_binding(g) for g in self.globalrolebindings.values()])
        principal = body.get("userPrincipalName")
        group = body.get("groupPrincipalName")
        if self.refuse_global_role_bindings or bool(body.get("userName") or principal) == bool(
            group
        ):
            return _error(422, "Invalid")
        binding_id = self.new_id("grb")
        binding: JSON = {"id": binding_id, "globalRoleId": body["globalRoleName"]}
        if group:
            binding["groupPrincipalId"] = group
        else:
            binding["userId"] = body.get("userName") or self._ensure_user(principal)
            binding["userPrincipalId"] = principal
        self.globalrolebindings[binding_id] = binding
        return httpx.Response(201, json=_as_v1_binding(binding))

    def _ensure_user(self, principal: str) -> str:
        """Return the user that holds ``principal``, creating it as Rancher's EnsureUser does."""
        for user_id, user in self.users.items():
            if principal in user.get("principalIds", []):
                return user_id
        user_id = self.new_id("u")
        self.users[user_id] = {
            "id": user_id,
            "type": "user",
            "principalIds": [principal],
            "enabled": True,
        }
        return user_id

    def _settings(self, method: str, name: str, body: JSON) -> httpx.Response:
        if method == "PUT":
            self.settings[name] = body["value"]
        return httpx.Response(200, json={"id": name, "value": self.settings.get(name, "")})

    def _users(
        self, method: str, parts: list[str], params: dict[str, str], body: JSON
    ) -> httpx.Response:
        if method == "GET":
            return _collection([u for u in self.users.values() if _matches(u, params)])
        if method == "POST" and len(parts) == 2:
            uid = self.new_id("u")
            self.passwords[body["username"]] = body.pop("password")
            self.users[uid] = {**body, "id": uid}
            return httpx.Response(201, json=self.users[uid])
        user = self.users[parts[2]]
        if params.get("action") == "setpassword":
            self.passwords[user["username"]] = body["newPassword"]
            user["mustChangePassword"] = False
        else:
            user.update(body)
        return httpx.Response(200, json=user)

    def _clusters(
        self, method: str, parts: list[str], params: dict[str, str], body: JSON
    ) -> httpx.Response:
        if method == "POST":
            cid = self.new_id("c")
            # Like Rancher's, a new record reads "active" until it gets conditions.
            self.clusters[cid] = {**body, "id": cid, "state": "active", "conditions": []}
            return httpx.Response(201, json=self.clusters[cid])
        if len(parts) == 2:
            return _collection([c for c in self.clusters.values() if _matches(c, params)])
        cluster = self.clusters[parts[2]]
        if method == "PUT":
            cluster.update(body)
        elif not _is_ready(cluster) and self.commands_handed_out:
            self._maybe_activate(cluster)
        return httpx.Response(200, json=cluster)

    def _maybe_activate(self, cluster: JSON) -> None:
        if self.polls_until_active is None:
            return
        if self.polls_until_active <= 0:
            cluster["state"] = "active"
            cluster["conditions"] = [READY]
        self.polls_until_active -= 1

    def _registration_tokens(
        self, method: str, params: dict[str, str], body: JSON
    ) -> httpx.Response:
        if method == "POST":
            tid = self.new_id("crt")
            command = (
                f"kubectl apply -f https://{RANCHER_HOST}/v3/import/"
                f"{secrets.token_hex(8)}_{body['clusterId']}.yaml"
            )
            self.registration_tokens[tid] = {**body, "id": tid, "command": command}
            return httpx.Response(201, json=self.registration_tokens[tid])
        found = [t for t in self.registration_tokens.values() if _matches(t, params)]
        if found:
            self.commands_handed_out += 1
        return _collection(found)

    def _gitrepos(self, method: str, parts: list[str], body: JSON) -> httpx.Response:
        if method == "POST":
            key = f"{body['metadata']['namespace']}/{body['metadata']['name']}"
            self.gitrepos[key] = {
                **body,
                "id": key,
                "metadata": {**body["metadata"], "resourceVersion": "1"},
            }
            return httpx.Response(201, json=self.gitrepos[key])
        key = "/".join(parts[2:4])
        if key not in self.gitrepos:
            return _error(404, "NotFound")
        if method == "PUT":
            self.gitrepos[key] = body
        return httpx.Response(200, json=self.gitrepos[key])

    def _kubernetes(self, method: str, parts: list[str], body: JSON) -> httpx.Response:
        """Rancher's proxy to an imported cluster's Kubernetes API, for namespaces and Secrets.

        Paths are /k8s/clusters/<id>/api/v1/namespaces/<namespace>[/secrets[/<name>]].
        Answers have the Kubernetes shapes: the object itself, or a Status with
        the HTTP code. As the API server does, a write to a namespace that does
        not exist is a 404, and an update with a stale resourceVersion is a 409.
        """
        if parts[2] not in self.clusters or parts[3:6] != ["api", "v1", "namespaces"]:
            return _kube_status(404, "NotFound")
        namespace = parts[6]
        if len(parts) == 7:
            if self.namespace_polls_until_created is None:
                return _kube_status(404, "NotFound")
            if self.namespace_polls_until_created > 0:
                self.namespace_polls_until_created -= 1
                return _kube_status(404, "NotFound")
            return httpx.Response(
                200, json={"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": namespace}}
            )
        if self.namespace_polls_until_created != 0 or parts[7] != "secrets":
            return _kube_status(404, "NotFound")
        if method == "POST":
            key = f"{namespace}/{body['metadata']['name']}"
            if key in self.kube_secrets:
                return _kube_status(409, "AlreadyExists")
            self.kube_secrets[key] = {
                **body,
                "metadata": {**body["metadata"], "uid": self.new_id("uid"), "resourceVersion": "1"},
            }
            return httpx.Response(201, json=self.kube_secrets[key])
        key = f"{namespace}/{parts[8]}"
        stored = self.kube_secrets.get(key)
        if stored is None:
            return _kube_status(404, "NotFound")
        if method == "PUT":
            version = stored["metadata"]["resourceVersion"]
            if body.get("metadata", {}).get("resourceVersion") != version:
                return _kube_status(409, "Conflict")
            metadata = {**body["metadata"], "resourceVersion": str(int(version) + 1)}
            self.kube_secrets[key] = {**body, "metadata": metadata}
        return httpx.Response(200, json=self.kube_secrets[key])

    def _tokens(
        self, method: str, parts: list[str], params: dict[str, str], body: JSON, caller: str
    ) -> httpx.Response:
        """Rancher 2.15's v3 tokens (pkg/auth/tokens/manager.go, pkg/auth/logout).

        The logout action deletes the token that signs the request; a DELETE of
        that same session token is refused with "Use logout instead".
        """
        if method == "POST" and params.get("action") == "logout":
            if self.refuse_logout:
                return _error(500, "ServerError")
            self.tokens.pop(self._current_token or "", None)
            return httpx.Response(200)
        if method == "POST":
            ttl = int(body.get("ttl", 0))
            return httpx.Response(
                201, json=self._issue(caller, "", body.get("description", ""), ttl)
            )
        if method == "GET" and len(parts) == 2:
            mine = [t for t in self.tokens.values() if t["userId"] == caller]
            return _collection([_without_key(t) for t in mine])
        token = self.tokens.get(parts[2])
        if token is None or (token["userId"] != caller and caller != "user-admin"):
            return _error(404, "NotFound")
        if method == "GET":
            return httpx.Response(200, json=_without_key(token))
        if parts[2] == self._current_token and token["kind"] == "session":
            return httpx.Response(
                400,
                json={
                    "type": "error",
                    "code": "ServerError",
                    "message": "Cannot delete token for current session. Use logout instead",
                },
            )
        del self.tokens[parts[2]]
        return httpx.Response(200, json={})


READY: JSON = {"type": "Ready", "status": "True"}


def _matches(item: JSON, params: dict[str, str]) -> bool:
    return all(str(item.get(key)) == value for key, value in params.items())


def _is_ready(cluster: JSON) -> bool:
    return READY in (cluster.get("conditions") or [])


def _without_key(token: JSON) -> JSON:
    return {k: v for k, v in token.items() if k != "key"}


def _as_v1_binding(binding: JSON) -> JSON:
    """Show a stored binding as Rancher's /v1 API does, with Kubernetes field names."""
    fields = {
        "globalRoleName": binding.get("globalRoleId"),
        "userName": binding.get("userId"),
        "userPrincipalName": binding.get("userPrincipalId"),
        "groupPrincipalName": binding.get("groupPrincipalId"),
    }
    return {
        "id": binding["id"],
        "type": "management.cattle.io.globalrolebinding",
        "metadata": {"name": binding["id"]},
        **{key: value for key, value in fields.items() if value is not None},
    }


@pytest.fixture
def rancher(lab_aws: LabAws) -> FakeRancher:
    """A fresh Rancher, as the Rancher host leaves it after its first boot."""
    return FakeRancher(admin_password=lab_aws.admin_password)


# The Azure build (plan Steps 13 and 14) ---------------------------------------
# tools/lab/configure_rancher_azure.py runs against the same FakeRancher; Key
# Vault is an in-memory fake. Every value is synthetic: example.invalid names,
# all-zero GUIDs and generated secrets.

AZURE_RANCHER_URL = "https://rancher.lab.example.invalid"
AZURE_LAB_VAULT = "https://kv-sre-lab-000000.vault.azure.net"
AZURE_RANCHER_VAULT = "https://kv-sre-rancher-000000.vault.azure.net"
AZURE_TENANT_ID = "00000000-0000-0000-0000-000000000001"
AZURE_APPLICATION_ID = "00000000-0000-0000-0000-000000000002"
AZURE_OPERATOR_OBJECT_ID = "00000000-0000-0000-0000-000000000003"
AZURE_DEMO_COMPONENT_ID = (
    "/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/rg-sre-lab"
    "/providers/Microsoft.Insights/components/appi-sre-demo"
)


@dataclass
class FakeKeyVault:
    """In-memory Key Vault secrets, keyed by vault URL and name, with a record of every write."""

    values: dict[tuple[str, str], str] = field(default_factory=dict)
    writes: list[tuple[str, str]] = field(default_factory=list)
    fail_writes: bool = False

    def get(self, vault_url: str, name: str) -> str | None:
        return self.values.get((vault_url, name))

    def set(self, vault_url: str, name: str, value: str) -> None:
        if self.fail_writes:
            from azure.core.exceptions import HttpResponseError

            raise HttpResponseError(message=f"refused while storing {value}")
        self.writes.append((vault_url, name))
        self.values[(vault_url, name)] = value


@dataclass
class FakeResourceManager:
    """Azure Resource Manager, for the one read the script makes of it.

    It answers GET on the demo's Application Insights component with the
    component's ``properties.ConnectionString`` (API version 2020-02-02), and
    only to the bearer token the test's sign-in hands out. ``status`` other
    than 200 is answered as an ARM error; ``unreachable`` fails the connection;
    ``omit_properties`` answers 200 without the component's properties.
    """

    connection_string: str
    token: str = field(default_factory=lambda: secrets.token_urlsafe(32))
    status: int = 200
    unreachable: bool = False
    omit_properties: bool = False
    calls: list[tuple[str, str]] = field(default_factory=list)

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.calls.append((request.method, request.url.path))
        if self.unreachable:
            raise httpx.ConnectError("no route", request=request)
        if request.headers.get("authorization") != f"Bearer {self.token}":
            return httpx.Response(401, json={"error": {"code": "InvalidAuthenticationToken"}})
        if (
            request.method != "GET"
            or request.url.host != "management.azure.com"
            or request.url.path != AZURE_DEMO_COMPONENT_ID
            or request.url.params.get("api-version") != "2020-02-02"
        ):
            return httpx.Response(400, json={"error": {"code": "InvalidRequest"}})
        if self.status != 200:
            # A real ARM error names the resource; the script must not print the body.
            return httpx.Response(
                self.status,
                json={"error": {"code": "Failed", "message": f"about {self.connection_string}"}},
            )
        if self.omit_properties:
            return httpx.Response(200, json={"id": AZURE_DEMO_COMPONENT_ID})
        return httpx.Response(
            200,
            json={
                "id": AZURE_DEMO_COMPONENT_ID,
                "name": "appi-sre-demo",
                "properties": {"ConnectionString": self.connection_string},
            },
        )


def new_connection_string() -> str:
    """A connection string of the real form, with a generated key and a synthetic endpoint."""
    key = secrets.token_hex(16)
    guid = f"{key[:8]}-{key[8:12]}-{key[12:16]}-{key[16:20]}-{key[20:]}"
    return (
        f"InstrumentationKey={guid};"
        "IngestionEndpoint=https://ingest.example.invalid/;"
        "LiveEndpoint=https://live.example.invalid/"
    )


@dataclass
class LabAzure:
    """What infra/azure/permanent, the Rancher host and you leave behind before the script runs."""

    vault: FakeKeyVault
    admin_password: str
    client_secret: str
    arm: FakeResourceManager

    def settings_json(self) -> str:
        """The JSON of the Terraform output rancher_configuration."""
        return json.dumps(
            {
                "rancher_url": AZURE_RANCHER_URL,
                "tenant_id": AZURE_TENANT_ID,
                "application_id": AZURE_APPLICATION_ID,
                "operator_object_id": AZURE_OPERATOR_OBJECT_ID,
                "key_vault_url": f"{AZURE_LAB_VAULT}/",
                "rancher_key_vault_url": f"{AZURE_RANCHER_VAULT}/",
                "demo_telemetry_component_id": AZURE_DEMO_COMPONENT_ID,
            }
        )

    def agent_token(self) -> str | None:
        return self.vault.get(AZURE_LAB_VAULT, "rancher-agent-token")

    def replace_connection_string(self) -> str:
        """Give appi-sre-demo a new connection string, as recreating the resource would."""
        self.arm.connection_string = new_connection_string()
        return self.arm.connection_string


@pytest.fixture(scope="session")
def configure_rancher_azure() -> ModuleType:
    """tools/lab/configure_rancher_azure.py."""
    return load_script(LAB_TOOLS / "configure_rancher_azure.py")


@pytest.fixture(scope="session")
def key_vault_helper() -> ModuleType:
    """tools/lab/rancher_host/key_vault.py."""
    return load_script(LAB_TOOLS / "rancher_host" / "key_vault.py")


@pytest.fixture
def azure_clock(configure_rancher_azure: ModuleType) -> tuple[FakeClock, Any]:
    """A fake clock, and the Azure script's Clock built on it."""
    fake = FakeClock()
    return fake, configure_rancher_azure.Clock(sleep=fake.sleep, monotonic=fake.monotonic)


@pytest.fixture
def lab_azure() -> LabAzure:
    """The two vaults as they are before the first run: the host's password, your client secret."""
    admin_password = secrets.token_urlsafe(24)
    client_secret = secrets.token_urlsafe(30)
    vault = FakeKeyVault(
        values={
            (AZURE_RANCHER_VAULT, "rancher-bootstrap-password"): admin_password,
            (AZURE_LAB_VAULT, "rancher-entra-client-secret"): client_secret,
        }
    )
    return LabAzure(
        vault, admin_password, client_secret, FakeResourceManager(new_connection_string())
    )


@pytest.fixture
def azure_rancher(lab_azure: LabAzure) -> FakeRancher:
    """A fresh Rancher on the Azure host, with its Entra provider off, as Rancher 2.15 ships it."""
    fake = FakeRancher(admin_password=lab_azure.admin_password)
    fake.authconfig = {
        "id": "azuread",
        "type": "azureADConfig",
        "name": "azuread",
        "enabled": False,
        "links": {"self": f"{AZURE_RANCHER_URL}/v3/azureADConfigs/azuread"},
    }
    return fake
