"""The read itself: the pods of one namespace, through Rancher's Kubernetes proxy (LC19, BR5.5).

One read is at most two calls to Rancher, each with the agent's read-only
``sre-agent`` token as its bearer token and the server's time limit:

1. ``GET /v3/clusters?name=<cluster name>``: the lab cluster's Rancher ID, once
   per process (or ``RANCHER_CLUSTER_ID``). The ID changes on every rebuild;
   a 404 from the proxy forgets it, so the next read looks it up again;
2. ``GET /k8s/clusters/<ID>/api/v1/namespaces/<namespace>/pods``: Kubernetes'
   pod list, page by page.

Rancher's token allows get, list and watch only, never on Secrets
(REQ-050.1), so whatever this code asked, Rancher would refuse a write.

TLS. Every call checks Rancher's certificate against the system's trusted
certificate authorities and its host name against ``RANCHER_URL``. There is no
insecure mode (ADR-0002, ADR-0007). A certificate that fails the check is a
failed connection: the read fails ``unreachable`` and the token is never sent
over it. With an ``address`` (``RANCHER_ADDRESS``), the connection goes to that
IP address instead of the one DNS gives, and still names ``RANCHER_URL``'s host
in TLS (SNI) and in ``Host``; the certificate is checked against that host
name, so the address changes where the packets go, never what is trusted
(ADR-0022).

What can go wrong is sorted into the ReadCheck's error kinds (BR5.6):
401 and 403 are ``denied``; 408, 504 and the time limit are ``timeout``; no
connection, a failed certificate check, 404, 429 and 5xx are ``unreachable``;
a body that is not a pod list is ``invalid_response``.

The answer is a :class:`~agents.contracts.k8s_read.PodListing`: the count and
the first 50 names in name order. The names are data; nothing here logs them,
and nothing here logs the token.
"""

from __future__ import annotations

import asyncio
import ipaddress
import ssl
from dataclasses import dataclass
from typing import Any, Final
from urllib.parse import quote, urlsplit

import httpx
from pydantic import ValidationError

from agents.contracts.incident import ReadErrorKind
from agents.contracts.k8s_read import PodListing

PAGE_SIZE: Final = 500
MAX_PAGES: Final = 5
"""The demo namespace holds about 20 pods; 2,500 is far past anything this lab runs."""

_TIMEOUT_STATUSES: Final = frozenset({408, 504})


class ReadFailedError(Exception):
    """A read that returned no pod list, by its kind. The message names a status or a class."""

    def __init__(self, kind: ReadErrorKind, detail: str) -> None:
        super().__init__(f"{kind}: {detail}")
        self.kind = kind
        self.detail = detail


def tls_context() -> ssl.SSLContext:
    """The system's trusted authorities, with the certificate and host name both checked."""
    context = ssl.create_default_context(ssl.Purpose.SERVER_AUTH)
    context.check_hostname = True
    context.verify_mode = ssl.CERT_REQUIRED
    return context


def _from_status(status: int) -> ReadFailedError:
    if status in (401, 403):
        return ReadFailedError(ReadErrorKind.DENIED, f"HTTP {status}")
    if status in _TIMEOUT_STATUSES:
        return ReadFailedError(ReadErrorKind.TIMEOUT, f"HTTP {status}")
    if status in (404, 429) or status >= 500:
        return ReadFailedError(ReadErrorKind.UNREACHABLE, f"HTTP {status}")
    return ReadFailedError(ReadErrorKind.INVALID_RESPONSE, f"HTTP {status}")


def _names(page: Any) -> tuple[list[str], str | None]:
    """The pod names on one page of a pod list, and the token of the next page."""
    items = page.get("items") if isinstance(page, dict) else None
    if not isinstance(items, list) or page.get("kind") != "PodList":
        raise ReadFailedError(ReadErrorKind.INVALID_RESPONSE, "not a pod list")
    names: list[str] = []
    for item in items:
        metadata = item.get("metadata") if isinstance(item, dict) else None
        name = metadata.get("name") if isinstance(metadata, dict) else None
        if not isinstance(name, str) or not name:
            raise ReadFailedError(ReadErrorKind.INVALID_RESPONSE, "a pod without a name")
        names.append(name)
    listing = page.get("metadata")
    following = listing.get("continue") if isinstance(listing, dict) else None
    return names, following if isinstance(following, str) and following else None


@dataclass
class RancherReader:
    """Lists the pods of one namespace of the lab cluster through Rancher."""

    base_url: str
    cluster_name: str
    cluster_id: str | None = None
    timeout_seconds: float = 10.0
    transport: httpx.AsyncBaseTransport | None = None
    verify: ssl.SSLContext | None = None
    address: str | None = None
    """An IP address to connect to in place of DNS's answer for the URL's host."""

    def __post_init__(self) -> None:
        if not self.base_url.startswith("https://"):
            raise ValueError("Rancher's address must be an https URL")
        self._known_id = self.cluster_id
        self._tls = self.verify or tls_context()
        self._connect_url = self.base_url
        self._extensions: dict[str, Any] = {}
        self._host_header: dict[str, str] = {}
        if self.address:
            parts = urlsplit(self.base_url)
            ip = ipaddress.ip_address(self.address)
            host = f"[{ip}]" if ip.version == 6 else str(ip)
            port = f":{parts.port}" if parts.port else ""
            self._connect_url = f"https://{host}{port}"
            self._extensions = {"sni_hostname": parts.hostname}
            self._host_header = {"Host": parts.netloc}

    async def list_pods(self, namespace: str, token: str) -> PodListing:
        """The namespace's pods, or the kind of failure. Never raises for a failed read."""
        try:
            async with asyncio.timeout(self.timeout_seconds * 2):
                async with httpx.AsyncClient(
                    base_url=self._connect_url,
                    transport=self.transport,
                    verify=self._tls,
                    timeout=httpx.Timeout(self.timeout_seconds),
                    follow_redirects=False,
                    headers={
                        "Authorization": f"Bearer {token}",
                        "Accept": "application/json",
                        **self._host_header,
                    },
                ) as client:
                    cluster = await self._cluster(client)
                    names = await self._pods(client, cluster, namespace)
        except ReadFailedError as error:
            return PodListing.failed(namespace, error.kind)
        except TimeoutError:
            return PodListing.failed(namespace, ReadErrorKind.TIMEOUT)
        try:
            return PodListing.listed(namespace, names)
        except ValidationError:  # a name that is not a Kubernetes name is not data we keep
            return PodListing.failed(namespace, ReadErrorKind.INVALID_RESPONSE)

    async def _get(self, client: httpx.AsyncClient, path: str, params: dict[str, Any]) -> Any:
        try:
            response = await client.get(path, params=params, extensions=self._extensions)
        except httpx.TimeoutException as error:
            raise ReadFailedError(ReadErrorKind.TIMEOUT, type(error).__name__) from error
        except httpx.TransportError as error:  # no connection, or the certificate failed its check
            raise ReadFailedError(ReadErrorKind.UNREACHABLE, type(error).__name__) from error
        if response.status_code != 200:
            raise _from_status(response.status_code)
        try:
            return response.json()
        except ValueError as error:
            raise ReadFailedError(ReadErrorKind.INVALID_RESPONSE, "not JSON") from error

    async def _cluster(self, client: httpx.AsyncClient) -> str:
        """The lab cluster's Rancher ID: the setting, the one found before, or a lookup by name."""
        if self._known_id:
            return self._known_id
        found = await self._get(client, "/v3/clusters", {"name": self.cluster_name})
        data = found.get("data") if isinstance(found, dict) else None
        ids = [
            item.get("id")
            for item in data or []
            if isinstance(item, dict) and item.get("name") == self.cluster_name
        ]
        if len(ids) != 1 or not isinstance(ids[0], str) or not ids[0]:
            raise ReadFailedError(ReadErrorKind.UNREACHABLE, "the cluster is not in Rancher")
        self._known_id = ids[0]
        return ids[0]

    async def _pods(self, client: httpx.AsyncClient, cluster: str, namespace: str) -> list[str]:
        path = (
            f"/k8s/clusters/{quote(cluster, safe='')}/api/v1/namespaces/"
            f"{quote(namespace, safe='')}/pods"
        )
        names: list[str] = []
        following: str | None = None
        for _ in range(MAX_PAGES):
            params: dict[str, Any] = {"limit": PAGE_SIZE}
            if following:
                params["continue"] = following
            try:
                page = await self._get(client, path, params)
            except ReadFailedError as error:
                if error.detail == "HTTP 404" and self.cluster_id is None:
                    self._known_id = None  # the cluster was rebuilt: look it up again next time
                raise
            found, following = _names(page)
            names.extend(found)
            if following is None:
                return names
        raise ReadFailedError(ReadErrorKind.INVALID_RESPONSE, "more pods than a read lists")
