#!/usr/bin/env python3
"""Read and write the Rancher host's Key Vault objects, as the host's identity.

Cloud-init on the Rancher host (LC17) runs this script at first boot; Terraform
embeds it in the VM's custom data (infra/azure/lab/rancher.tf). It signs in with
the VM's user-assigned managed identity through the instance metadata service,
so no credential is stored anywhere, and it needs nothing but the Python that
Ubuntu ships: standard library only.

Commands, each on one object of the vault ``kv-sre-rancher-<suffix>``:

- ``get-secret NAME`` writes the secret's value to standard output, and nothing
  else. Exit status 3 when the vault has no such secret.
- ``set-secret NAME`` stores standard input as the secret's new version.
- ``import-certificate NAME`` imports the PEM bundle on standard input (an
  unencrypted PKCS#8 private key followed by the certificate chain) as a new
  version of the certificate. Key Vault then serves the bundle as the secret of
  the same name.

A value is only ever read from standard input or written to standard output:
never an argument, a log line or an error message (REQ-103.1, REQ-021.1).

Usage:
    key_vault.py --vault-url URL --client-id ID get-secret NAME
    key_vault.py --vault-url URL --client-id ID set-secret NAME < value
    key_vault.py --vault-url URL --client-id ID import-certificate NAME < bundle.pem

Exit status: 0 on success, 1 when a call fails, 2 on a usage error, 3 when
``get-secret`` finds no such secret.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, BinaryIO, Final

# The instance metadata service: a fixed link-local address on every Azure VM.
IMDS_TOKEN_URL: Final = "http://169.254.169.254/metadata/identity/oauth2/token"  # noqa: S105
IMDS_API_VERSION: Final = "2018-02-01"
VAULT_RESOURCE: Final = "https://vault.azure.net"
VAULT_API_VERSION: Final = "7.4"
VAULT_HOST: Final = re.compile(r"^[a-z0-9-]{3,24}\.vault\.azure\.net$")
OBJECT_NAME: Final = re.compile(r"^[0-9A-Za-z-]{1,127}$")
PEM_CONTENT_TYPE: Final = "application/x-pem-file"
TIMEOUT_SECONDS: Final = 30.0

EXIT_OK: Final = 0
EXIT_FAILED: Final = 1
EXIT_NOT_FOUND: Final = 3


class KeyVaultError(Exception):
    """A call failed. The message is safe to print: it never holds a value."""


class NotFoundError(KeyVaultError):
    """The vault has no such object."""


@dataclass(frozen=True)
class Reply:
    status: int
    body: bytes


@dataclass(frozen=True)
class Call:
    method: str
    url: str
    headers: Mapping[str, str]
    body: bytes | None = None


Sender = Callable[[Call], Reply]
"""Sends one HTTP call. Replaced in tests, so that no test reaches a network."""


def send(call: Call) -> Reply:
    """Send ``call`` and return the reply, for any HTTP status."""
    scheme = urllib.parse.urlsplit(call.url).scheme
    if scheme not in ("http", "https"):
        raise KeyVaultError(f"refusing a {scheme or 'schemeless'} URL")
    request = urllib.request.Request(  # noqa: S310 - the scheme is checked above
        call.url, data=call.body, headers=dict(call.headers), method=call.method
    )
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:  # noqa: S310
            return Reply(response.status, response.read())
    except urllib.error.HTTPError as error:
        return Reply(error.code, error.read())
    except (urllib.error.URLError, TimeoutError, OSError) as error:
        host = urllib.parse.urlsplit(call.url).hostname
        raise KeyVaultError(f"cannot reach {host}: {type(error).__name__}") from error


def _json(reply: Reply, what: str) -> dict[str, Any]:
    try:
        payload = json.loads(reply.body)
    except ValueError as error:
        raise KeyVaultError(f"{what} did not answer with JSON") from error
    if not isinstance(payload, dict):
        raise KeyVaultError(f"{what} answered with something other than an object")
    return payload


def _error_code(reply: Reply) -> str:
    """Key Vault's error code, such as ``SecretNotFound``. Never the message."""
    try:
        error = json.loads(reply.body).get("error")
    except (ValueError, AttributeError):
        return ""
    code = error.get("code") if isinstance(error, dict) else None
    return code if isinstance(code, str) and re.fullmatch(r"[A-Za-z]{1,60}", code) else ""


class KeyVault:
    """One vault, called as one user-assigned managed identity."""

    def __init__(self, vault_url: str, client_id: str, sender: Sender = send) -> None:
        parts = urllib.parse.urlsplit(vault_url)
        if parts.scheme != "https" or not VAULT_HOST.fullmatch(parts.hostname or ""):
            raise KeyVaultError("the vault URL must be https://<name>.vault.azure.net")
        if not re.fullmatch(r"[0-9a-fA-F-]{36}", client_id):
            raise KeyVaultError("the identity's client ID must be a GUID")
        self._base = f"https://{parts.hostname}"
        self._client_id = client_id
        self._sender = sender
        self._bearer: str | None = None

    def _token(self) -> str:
        if self._bearer is None:
            query = urllib.parse.urlencode(
                {
                    "api-version": IMDS_API_VERSION,
                    "resource": VAULT_RESOURCE,
                    "client_id": self._client_id,
                }
            )
            reply = self._sender(Call("GET", f"{IMDS_TOKEN_URL}?{query}", {"Metadata": "true"}))
            if reply.status != 200:
                raise KeyVaultError(
                    f"the metadata service gave no token (HTTP {reply.status}); "
                    "is the identity attached to this VM?"
                )
            bearer = _json(reply, "the metadata service").get("access_token")
            if not isinstance(bearer, str) or not bearer:
                raise KeyVaultError("the metadata service's answer holds no access token")
            self._bearer = bearer
        return self._bearer

    def _call(self, method: str, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        headers = {"Authorization": f"Bearer {self._token()}", "Accept": "application/json"}
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        url = f"{self._base}{path}?api-version={VAULT_API_VERSION}"
        reply = self._sender(Call(method, url, headers, data))
        if reply.status == 404:
            raise NotFoundError(f"{method} {path}: not found")
        if reply.status >= 300:
            code = _error_code(reply)
            raise KeyVaultError(f"{method} {path} failed: HTTP {reply.status} {code}".rstrip())
        return _json(reply, f"{method} {path}")

    def get_secret(self, name: str) -> str:
        """Return the current value of the secret ``name``."""
        value = self._call("GET", f"/secrets/{_checked(name)}").get("value")
        if not isinstance(value, str) or not value:
            raise KeyVaultError(f"the secret {name} has no value")
        return value

    def set_secret(self, name: str, value: str) -> None:
        """Store ``value`` as the new version of the secret ``name``."""
        if not value:
            raise KeyVaultError(f"refusing to store an empty value in {name}")
        self._call("PUT", f"/secrets/{_checked(name)}", {"value": value})

    def import_certificate(self, name: str, pem_bundle: str) -> None:
        """Import a PEM private key and certificate chain as the certificate ``name``."""
        if "PRIVATE KEY-----" not in pem_bundle or "-----BEGIN CERTIFICATE-----" not in pem_bundle:
            raise KeyVaultError("the bundle must hold a PEM private key and a PEM certificate")
        self._call(
            "POST",
            f"/certificates/{_checked(name)}/import",
            {
                "value": pem_bundle,
                "policy": {
                    "key_props": {"exportable": True, "reuse_key": False},
                    "secret_props": {"contentType": PEM_CONTENT_TYPE},
                },
            },
        )


def _checked(name: str) -> str:
    if not OBJECT_NAME.fullmatch(name):
        raise KeyVaultError("an object name holds only letters, digits and hyphens")
    return name


def parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Read and write the Rancher host's Key Vault objects with its managed identity."
    )
    parser.add_argument("--vault-url", required=True, help="https://<name>.vault.azure.net")
    parser.add_argument("--client-id", required=True, help="the managed identity's client ID")
    commands = parser.add_subparsers(dest="command", required=True)
    for command, text in (
        ("get-secret", "write a secret's value to standard output"),
        ("set-secret", "store standard input as a secret"),
        ("import-certificate", "import the PEM bundle on standard input as a certificate"),
    ):
        commands.add_parser(command, help=text).add_argument("name")
    return parser.parse_args(argv)


def main(
    argv: Sequence[str] | None = None,
    *,
    sender: Sender = send,
    stdin: BinaryIO | None = None,
    stdout: BinaryIO | None = None,
) -> int:
    """Run one command and return the exit status."""
    args = parse_args(argv)
    source = stdin if stdin is not None else sys.stdin.buffer
    target = stdout if stdout is not None else sys.stdout.buffer
    try:
        vault = KeyVault(args.vault_url, args.client_id, sender)
        if args.command == "get-secret":
            target.write(vault.get_secret(args.name).encode())
            target.flush()
        elif args.command == "set-secret":
            vault.set_secret(args.name, source.read().decode())
        else:
            vault.import_certificate(args.name, source.read().decode())
    except NotFoundError as error:
        print(f"key_vault: {error}", file=sys.stderr)
        return EXIT_NOT_FOUND
    except (KeyVaultError, UnicodeDecodeError) as error:
        print(f"key_vault: {error}", file=sys.stderr)
        return EXIT_FAILED
    return EXIT_OK


if __name__ == "__main__":
    raise SystemExit(main())
