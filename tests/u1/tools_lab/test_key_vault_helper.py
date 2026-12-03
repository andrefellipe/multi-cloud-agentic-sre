"""Tests of tools/lab/rancher_host/key_vault.py (plan Step 14).

The helper runs on the Rancher host and calls two HTTP services: the instance
metadata service for a token and Key Vault. Both are replaced by a sender that
answers from memory, so no test reaches a network. Every value is synthetic.
"""

import io
import json
import secrets
from dataclasses import dataclass, field
from types import ModuleType
from typing import Any

import pytest

VAULT = "https://kv-sre-rancher-000000.vault.azure.net"
CLIENT_ID = "00000000-0000-0000-0000-000000000004"
PEM_BUNDLE = (
    "-----BEGIN PRIVATE KEY-----\nAAAA\n-----END PRIVATE KEY-----\n"
    "-----BEGIN CERTIFICATE-----\nBBBB\n-----END CERTIFICATE-----\n"
)


@dataclass
class FakeServices:
    """The metadata service and one vault, answering the helper's calls from memory."""

    helper: ModuleType
    bearer: str = field(default_factory=lambda: secrets.token_urlsafe(40))
    secrets_held: dict[str, str] = field(default_factory=dict)
    certificates: dict[str, Any] = field(default_factory=dict)
    token_status: int = 200
    vault_status: int | None = None
    calls: list[Any] = field(default_factory=list)

    def reply(self, status: int, payload: Any) -> Any:
        return self.helper.Reply(status, json.dumps(payload).encode())

    def send(self, call: Any) -> Any:
        self.calls.append(call)
        if call.url.startswith("http://169.254.169.254/"):
            assert call.headers == {"Metadata": "true"}
            assert f"client_id={CLIENT_ID}" in call.url
            return self.reply(self.token_status, {"access_token": self.bearer})
        assert call.url.startswith(f"{VAULT}/")
        assert call.headers["Authorization"] == f"Bearer {self.bearer}"
        if self.vault_status is not None:
            error = {"code": "Forbidden", "message": f"denied for {self.bearer}"}
            return self.reply(self.vault_status, {"error": error})
        path = call.url.removeprefix(VAULT).split("?", 1)[0]
        _, kind, name, *rest = path.split("/")
        if kind == "secrets" and call.method == "GET":
            if name not in self.secrets_held:
                return self.reply(404, {"error": {"code": "SecretNotFound"}})
            return self.reply(200, {"value": self.secrets_held[name]})
        if kind == "secrets" and call.method == "PUT":
            self.secrets_held[name] = json.loads(call.body)["value"]
            return self.reply(200, {"id": f"{VAULT}/secrets/{name}/1"})
        assert (kind, call.method, rest) == ("certificates", "POST", ["import"])
        self.certificates[name] = json.loads(call.body)
        return self.reply(200, {"id": f"{VAULT}/certificates/{name}/1"})


@pytest.fixture
def services(key_vault_helper: ModuleType) -> FakeServices:
    return FakeServices(key_vault_helper)


def run(
    helper: ModuleType, services: FakeServices, *command: str, stdin: bytes = b""
) -> tuple[int, bytes]:
    """Run the helper's main() and return its exit status and standard output."""
    out = io.BytesIO()
    status = helper.main(
        ["--vault-url", VAULT, "--client-id", CLIENT_ID, *command],
        sender=services.send,
        stdin=io.BytesIO(stdin),
        stdout=out,
    )
    return int(status), out.getvalue()


def test_req_103_1_secret_round_trip_uses_the_managed_identity(
    key_vault_helper: ModuleType, services: FakeServices, capsys: pytest.CaptureFixture[str]
) -> None:
    """REQ-103.1: a secret is stored and read back with the VM's identity, and never logged.

    The value travels on standard input and standard output only; the token is
    fetched once per run from the metadata service, for the named identity.
    """
    value = secrets.token_urlsafe(24)
    assert run(
        key_vault_helper, services, "set-secret", "rancher-bootstrap-password", stdin=value.encode()
    ) == (0, b"")
    assert services.secrets_held == {"rancher-bootstrap-password": value}

    status, out = run(key_vault_helper, services, "get-secret", "rancher-bootstrap-password")
    assert (status, out) == (0, value.encode())
    captured = capsys.readouterr()
    assert value not in captured.out + captured.err
    assert services.bearer not in captured.out + captured.err
    assert all("api-version=" in call.url for call in services.calls)


def test_req_021_absent_secret_is_told_apart_from_a_failure(
    key_vault_helper: ModuleType, services: FakeServices, capsys: pytest.CaptureFixture[str]
) -> None:
    """REQ-021, REQ-103.1: exit 3 means the vault has no such secret; exit 1 means the call failed.

    The first boot generates a password only on exit 3, so a refused or broken
    call must never look like an empty vault. Error text carries the code Key
    Vault gave, never its message or the token.
    """
    assert run(key_vault_helper, services, "get-secret", "acme-account-key") == (3, b"")
    assert "not found" in capsys.readouterr().err

    services.vault_status = 403
    assert run(key_vault_helper, services, "get-secret", "acme-account-key") == (1, b"")
    error = capsys.readouterr().err
    assert "HTTP 403 Forbidden" in error
    assert services.bearer not in error

    services.token_status = 400
    assert run(key_vault_helper, services, "get-secret", "acme-account-key")[0] == 1
    assert "metadata service gave no token" in capsys.readouterr().err


def test_req_021_certificate_import_sends_an_exportable_pem_policy(
    key_vault_helper: ModuleType, services: FakeServices
) -> None:
    """REQ-021: the Rancher certificate is imported as exportable PEM, so a rebuild reuses it."""
    status, _ = run(
        key_vault_helper, services, "import-certificate", "rancher-tls", stdin=PEM_BUNDLE.encode()
    )
    assert status == 0
    sent = services.certificates["rancher-tls"]
    assert sent["value"] == PEM_BUNDLE
    assert sent["policy"]["key_props"]["exportable"] is True
    assert sent["policy"]["secret_props"]["contentType"] == "application/x-pem-file"


@pytest.mark.parametrize(
    ("command", "stdin"),
    [
        (("set-secret", "rancher-bootstrap-password"), b""),
        (("set-secret", "bad/name"), b"value"),
        (("import-certificate", "rancher-tls"), b"not a bundle"),
        (("set-secret", "rancher-bootstrap-password"), b"\xff\xfe"),
    ],
)
def test_req_103_1_bad_input_is_refused_before_any_call(
    key_vault_helper: ModuleType,
    services: FakeServices,
    command: tuple[str, ...],
    stdin: bytes,
) -> None:
    """REQ-103.1: an empty value, a bad name, a non-PEM bundle or bad bytes reach no service."""
    assert run(key_vault_helper, services, *command, stdin=stdin)[0] == 1
    assert services.calls == []


def test_req_103_1_only_a_key_vault_url_and_a_guid_identity_are_accepted(
    key_vault_helper: ModuleType, services: FakeServices
) -> None:
    """REQ-103.1: the token is sent only to a Key Vault host over HTTPS.

    A URL of another host or scheme, or a client ID that is not a GUID, is
    refused, and replies that are not JSON objects are reported as failures.
    """
    for vault_url in ("http://kv-sre-rancher-000000.vault.azure.net", "https://example.invalid"):
        with pytest.raises(key_vault_helper.KeyVaultError):
            key_vault_helper.KeyVault(vault_url, CLIENT_ID, services.send)
    with pytest.raises(key_vault_helper.KeyVaultError):
        key_vault_helper.KeyVault(VAULT, "not-a-guid", services.send)
    with pytest.raises(key_vault_helper.KeyVaultError, match="refusing a file URL"):
        key_vault_helper.send(key_vault_helper.Call("GET", "file:///etc/hostname", {}))

    def not_json(call: Any) -> Any:
        return key_vault_helper.Reply(200, b"<html>")

    def a_list(call: Any) -> Any:
        return key_vault_helper.Reply(200, b"[]")

    def no_token(call: Any) -> Any:
        return key_vault_helper.Reply(200, b"{}")

    for sender in (not_json, a_list, no_token):
        with pytest.raises(key_vault_helper.KeyVaultError):
            key_vault_helper.KeyVault(VAULT, CLIENT_ID, sender).get_secret("rancher-tls")
    assert services.calls == []
