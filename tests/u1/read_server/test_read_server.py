"""Tests of the read server (LC19): agents/read_server/.

The server is the real app (the caller check in front of FastMCP's Streamable
HTTP endpoint) run in-process behind httpx's ASGI transport. Rancher is a
scripted httpx mock transport answering with the synthetic recordings in
``tests/u1/fixtures/azure/rancher/``, except in the TLS test, which runs a real
TLS server on the loopback address with a throwaway self-signed certificate.
Nothing reaches a network or an account; no address, identity or token in here
is real. Each test names the requirements it verifies.
"""

import asyncio
import json
import ssl
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from starlette.types import Receive, Scope, Send

from agents.contracts.incident import ReadErrorKind
from agents.contracts.k8s_read import PodListing
from agents.contracts.settings import SettingsError
from agents.investigator.k8s_read import K8sRead
from agents.investigator.tool_gateway import GatewayClient
from agents.read_server.rancher import RancherReader, tls_context
from agents.read_server.server import CallerCheck, create_app
from agents.read_server.settings import ReadServerSettings
from agents.telemetry import Telemetry

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "azure" / "rancher"
RANCHER_URL = "https://rancher.example.test"
GATEWAY_OID = "00000000-0000-4000-8000-00000000a7e1"
AGENT_OID = "00000000-0000-4000-8000-00000000a9e2"
RANCHER_BEARER = "synthetic-rancher-bearer-for-tests"
INCIDENT_ID = "01JCXSYNTHETIC0000000000AB"
LISTED = ["checkout-7d9f8b6c5d-x2kqp", "flagd-5b8c7d9e6f-m4ntv", "payment-6f7a8b9c0d-q7rws"]
SETTINGS = ReadServerSettings.from_environ(
    {"RANCHER_URL": RANCHER_URL, "ALLOWED_CALLER_OID": GATEWAY_OID.upper()}
)

Answer = tuple[int, str | dict[str, Any]] | Exception
"""A status and a fixture's name or a body; or an error to raise."""


def body_of(answer: str | dict[str, Any]) -> str:
    if isinstance(answer, dict):
        return json.dumps(answer)
    return (FIXTURES / answer).read_text(encoding="utf-8")


@dataclass
class Rancher:
    """Rancher, scripted: the cluster lookup's answer, and each pod list's in turn."""

    pods: list[Answer] = field(default_factory=list)
    clusters: Answer = (200, "clusters-aks-sre-lab.json")
    requests: list[httpx.Request] = field(default_factory=list)

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.url.path == "/v3/clusters":
            answer = self.clusters
        else:
            answer = self.pods.pop(0) if self.pods else (200, "pods-otel-demo.json")
        if isinstance(answer, Exception):
            raise answer
        status, body = answer
        return httpx.Response(
            status, text=body_of(body), headers={"content-type": "application/json"}
        )

    def reader(self, **options: Any) -> RancherReader:
        return RancherReader(
            RANCHER_URL, "aks-sre-lab", transport=httpx.MockTransport(self.handle), **options
        )

    def paths(self) -> list[str]:
        return [request.url.path for request in self.requests]


@asynccontextmanager
async def read_server(rancher: Rancher) -> AsyncIterator[httpx.AsyncBaseTransport]:
    """The read server's app, running for the duration of the block."""
    app, server = create_app(SETTINGS, reader=rancher.reader(), telemetry=Telemetry("read_server"))
    async with server.session_manager.run():
        yield httpx.ASGITransport(app=app)


async def mcp_call(
    transport: httpx.AsyncBaseTransport,
    method: str,
    params: dict[str, Any],
    *,
    principal: str | None = GATEWAY_OID,
    token: str | None = RANCHER_BEARER,
) -> httpx.Response:
    """One JSON-RPC request as it reaches the app: through the gateway and Container Apps."""
    headers = {
        "Accept": "application/json, text/event-stream",
        "MCP-Protocol-Version": "2025-06-18",
        "X-Sre-Incident-Id": INCIDENT_ID,
    }
    if principal is not None:
        headers["X-MS-CLIENT-PRINCIPAL-ID"] = principal
    if token is not None:
        headers["X-Rancher-Token"] = token
    async with httpx.AsyncClient(transport=transport, base_url="https://reader.test") as client:
        return await client.post(
            "/mcp",
            json={"jsonrpc": "2.0", "id": "r-1", "method": method, "params": params},
            headers=headers,
        )


class ThroughTheGateway(httpx.AsyncBaseTransport):
    """What the gateway adds on the way to the read server, and Container Apps passes on.

    The gateway sets the Rancher token from its Key Vault named value (SD-4) and
    calls with its own identity, which Container Apps authentication names in
    ``X-MS-CLIENT-PRINCIPAL-ID``. The agent's own token never reaches the server.
    """

    def __init__(self, inner: httpx.AsyncBaseTransport) -> None:
        self.inner = inner

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        del request.headers["Authorization"]
        request.headers["X-Rancher-Token"] = RANCHER_BEARER
        request.headers["X-MS-CLIENT-PRINCIPAL-ID"] = GATEWAY_OID
        return await self.inner.handle_async_request(request)


def test_req_050_the_sessions_read_lists_the_pods_through_rancher_as_json(
    fake_clock: Any, telemetry: Any
) -> None:
    """REQ-050, REQ-054.1, REQ-104, BR5.6, ADR-0014: one read, end to end, in one shape.

    The session's own k8s_read and gateway client call the read server as the
    gateway forwards them. The server looks the lab cluster up by name once,
    lists the namespace's pods through Rancher's proxy with the Rancher token as
    its bearer token, and answers in JSON, not an event stream, with a
    PodListing: the shape the session reads back into its ReadCheck. The server
    logs the outcome and the incident ID, never a pod name, never the token.
    """
    rancher = Rancher()

    async def scenario() -> tuple[str, str, K8sRead, httpx.Response]:
        async with read_server(rancher) as transport:
            client = GatewayClient(
                "https://gateway.example.test/mcp",
                lambda: "synthetic-agent-token",
                transport=ThroughTheGateway(transport),
            )
            read = K8sRead(client, "otel-demo", INCIDENT_ID, "s-1", clock=fake_clock.now)
            told = await read.read("otel-demo")
            again = await read.read("otel-demo")
            raw = await mcp_call(transport, "tools/call", _call("otel-demo"))
            return told, again, read, raw

    told, again, read, raw = asyncio.run(scenario())

    assert told == again == "k8s_read listed 3 pods in namespace otel-demo."
    assert read.evidence is not None
    assert (read.evidence.item_count, list(read.evidence.item_names)) == (3, LISTED)
    assert rancher.paths() == [
        "/v3/clusters",
        "/k8s/clusters/c-synth01/api/v1/namespaces/otel-demo/pods",
        "/k8s/clusters/c-synth01/api/v1/namespaces/otel-demo/pods",
        "/k8s/clusters/c-synth01/api/v1/namespaces/otel-demo/pods",
    ]
    assert rancher.requests[0].url.params["name"] == "aks-sre-lab"
    assert {request.headers["authorization"] for request in rancher.requests} == {
        f"Bearer {RANCHER_BEARER}"
    }
    assert raw.status_code == 200
    assert raw.headers["content-type"].startswith("application/json")
    result = raw.json()["result"]
    assert result["isError"] is False
    assert PodListing.model_validate_json(result["content"][0]["text"]) == PodListing.listed(
        "otel-demo", LISTED
    )
    logged = json.dumps(telemetry.logs()) + telemetry.raw
    assert [line["reason"] for line in telemetry.logs() if line.get("incident_id")] == [
        "listed"
    ] * 3
    assert RANCHER_BEARER not in logged
    assert not [name for name in LISTED if name in logged]


def _call(namespace: str) -> dict[str, Any]:
    return {"name": "k8s_read", "arguments": {"namespace": namespace}}


@pytest.mark.parametrize(
    ("pods", "clusters", "kind"),
    [
        ((401, "pods-forbidden.json"), None, ReadErrorKind.DENIED),
        ((403, "pods-forbidden.json"), None, ReadErrorKind.DENIED),
        ((503, {"message": "unavailable"}), None, ReadErrorKind.UNREACHABLE),
        ((504, {"message": "gateway timeout"}), None, ReadErrorKind.TIMEOUT),
        (httpx.ReadTimeout("slow"), None, ReadErrorKind.TIMEOUT),
        (httpx.ConnectError("certificate verify failed"), None, ReadErrorKind.UNREACHABLE),
        ((200, "clusters-aks-sre-lab.json"), None, ReadErrorKind.INVALID_RESPONSE),
        ((400, {"message": "bad request"}), None, ReadErrorKind.INVALID_RESPONSE),
        (
            (200, {"kind": "PodList", "items": [{"metadata": {"name": "Bad_Pod"}}]}),
            None,
            ReadErrorKind.INVALID_RESPONSE,
        ),
        ((200, "pods-otel-demo.json"), (200, {"data": []}), ReadErrorKind.UNREACHABLE),
        ((200, "pods-otel-demo.json"), (401, {"message": "unauthorized"}), ReadErrorKind.DENIED),
    ],
)
def test_req_050_rancher_failures_are_sorted_into_error_kinds(
    pods: Answer, clusters: Answer | None, kind: ReadErrorKind
) -> None:
    """REQ-050, REQ-050.1, BR5.5, BR5.6: Rancher refusing the token, and the rest, by kind.

    401 and 403 (Rancher refusing the read-only token) are ``denied``; 504 and
    the time limit are ``timeout``; 5xx, a failed connection or certificate
    check, and a cluster Rancher does not know are ``unreachable``; anything
    that is not a pod list, or names that are not Kubernetes names, are
    ``invalid_response``. A failed read never carries a count or a name.
    """
    rancher = Rancher([pods])
    if clusters is not None:
        rancher.clusters = clusters

    listing = asyncio.run(rancher.reader().list_pods("otel-demo", RANCHER_BEARER))

    assert listing == PodListing.failed("otel-demo", kind)


def test_req_050_a_rebuilt_cluster_is_looked_up_again_and_pages_are_followed() -> None:
    """REQ-050, BR5.5: the cluster's Rancher ID changes on each rebuild; long lists are paged.

    A 404 from the proxy forgets the ID found before, so the next read looks the
    cluster up again. A pod list with a ``continue`` token is read page by page,
    and the names of every page are counted, the first 50 kept in name order.
    """
    first_page = {
        "kind": "PodList",
        "metadata": {"continue": "next-page-token"},
        "items": [{"metadata": {"name": f"pod-{index:02d}"}} for index in range(60, 10, -1)],
    }
    second_page = {
        "kind": "PodList",
        "metadata": {},
        "items": [{"metadata": {"name": f"pod-{index:02d}"}} for index in range(10, 0, -1)],
    }
    rancher = Rancher([(404, {"message": "not found"}), (200, first_page), (200, second_page)])
    reader = rancher.reader()

    async def reads() -> tuple[PodListing, PodListing]:
        return (
            await reader.list_pods("otel-demo", RANCHER_BEARER),
            await reader.list_pods("otel-demo", RANCHER_BEARER),
        )

    gone, paged = asyncio.run(reads())

    assert gone.error_kind is ReadErrorKind.UNREACHABLE
    assert paged.item_count == 60
    assert paged.item_names == tuple(f"pod-{index:02d}" for index in range(1, 51))
    assert rancher.paths().count("/v3/clusters") == 2
    assert rancher.requests[-1].url.params["continue"] == "next-page-token"
    assert rancher.requests[-1].url.params["limit"] == "500"

    pinned = Rancher()
    asyncio.run(pinned.reader(cluster_id="c-pinned01").list_pods("otel-demo", RANCHER_BEARER))
    assert pinned.paths() == ["/k8s/clusters/c-pinned01/api/v1/namespaces/otel-demo/pods"]


def test_req_110_a_namespace_outside_the_list_or_a_call_without_a_token_is_refused(
    telemetry: Any,
) -> None:
    """REQ-110.1, REQ-111.1, REQ-102, BR7.2: one tool, one namespace, and no call to Rancher.

    The server lists exactly one tool, ``k8s_read``, and no write tool. A
    namespace outside ``ALLOWED_NAMESPACES``, or one that is not even a name, is
    refused ``denied`` without a call to Rancher, as is a call that carries no
    Rancher token. Each refusal is a tool error, logged with its reason.
    """
    rancher = Rancher()

    async def scenario() -> list[httpx.Response]:
        async with read_server(rancher) as transport:
            return [
                await mcp_call(transport, "tools/list", {}),
                await mcp_call(transport, "tools/call", _call("kube-system")),
                await mcp_call(transport, "tools/call", _call("Not A Name")),
                await mcp_call(transport, "tools/call", _call("otel-demo"), token=None),
            ]

    listed, other, unnamed, tokenless = asyncio.run(scenario())

    assert [tool["name"] for tool in listed.json()["result"]["tools"]] == ["k8s_read"]
    assert rancher.requests == []
    other_result = other.json()["result"]
    assert other_result["isError"] is True
    assert PodListing.model_validate_json(other_result["content"][0]["text"]) == (
        PodListing.failed("kube-system", ReadErrorKind.DENIED)
    )
    assert unnamed.json()["result"] == {
        "content": [{"type": "text", "text": "denied: namespace not allowed"}],
        "isError": True,
    }
    tokenless_result = tokenless.json()["result"]
    assert tokenless_result["isError"] is True
    assert PodListing.model_validate_json(tokenless_result["content"][0]["text"]) == (
        PodListing.failed("otel-demo", ReadErrorKind.DENIED)
    )
    reasons = [line.get("reason") for line in telemetry.logs() if line.get("outcome") == "failed"]
    assert reasons == ["namespace_not_allowed", "namespace_not_allowed", "no_rancher_token"]


def test_req_102_only_the_gateways_identity_may_call_the_read_server(telemetry: Any) -> None:
    """REQ-102, REQ-102.1, BR9.2, S16: the caller check behind Container Apps authentication.

    A request whose authenticated principal is not the gateway's identity, the
    agent's own included, or that names no principal at all, is refused with
    403 and C9's deny body before MCP sees it. The gateway's identity passes,
    whatever the case of its object ID. The check refuses to start without one.
    """
    rancher = Rancher()

    async def scenario() -> list[httpx.Response]:
        async with read_server(rancher) as transport:
            return [
                await mcp_call(transport, "tools/call", _call("otel-demo"), principal=AGENT_OID),
                await mcp_call(transport, "tools/call", _call("otel-demo"), principal=None),
                await mcp_call(transport, "tools/list", {}, principal=GATEWAY_OID.upper()),
            ]

    agent, anonymous, gateway = asyncio.run(scenario())

    for refused in (agent, anonymous):
        assert refused.status_code == 403
        assert refused.json() == {"decision": "denied", "reason": "policy"}
    assert gateway.status_code == 200
    assert rancher.requests == []
    denials = [line for line in telemetry.logs() if line.get("outcome") == "denied"]
    assert len(denials) == 2
    with pytest.raises(ValueError, match="ALLOWED_CALLER_OID"):
        CallerCheck(_nothing, "", Telemetry("read_server"))


async def _nothing(scope: Scope, receive: Receive, send: Send) -> None:
    """An ASGI app that is never reached."""


def _self_signed(folder: Path) -> tuple[Path, Path]:
    """A throwaway certificate for ``localhost``, signed by its own key, and that key."""
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    now = datetime.now(UTC)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(hours=1))
        .not_valid_after(now + timedelta(hours=1))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName("localhost")]), critical=False)
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(key.public_key()), critical=False
        )
        .sign(key, hashes.SHA256())
    )
    certificate_path, key_path = folder / "rancher.pem", folder / "rancher.key"
    certificate_path.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    return certificate_path, key_path


def test_req_050_a_certificate_rancher_cannot_prove_fails_and_the_token_stays_home(
    tmp_path: Path,
) -> None:
    """REQ-050, REQ-103, ADR-0002, ADR-0007: TLS to Rancher is checked, with no insecure mode.

    A real TLS server on the loopback address presents a self-signed
    certificate. With the system's trusted authorities, the read server refuses
    it: the read fails ``unreachable`` and no HTTP request, so no token, reaches
    the server. Trusting that certificate, the same read succeeds, which shows
    the refusal was the certificate's. A certificate for another host name is
    refused too. Given Rancher's private address (``RANCHER_ADDRESS``, ADR-0022),
    the read connects to that address and still names Rancher's host in TLS and
    in ``Host``, so the certificate is checked against the host name: the read
    succeeds where the bare address alone was refused.
    """
    certificate, key = _self_signed(tmp_path)
    serving = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    serving.load_cert_chain(certificate, key)
    trusted = tls_context()
    trusted.load_verify_locations(cafile=certificate)
    body = (FIXTURES / "pods-otel-demo.json").read_bytes()
    received: list[bytes] = []

    async def answer(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        received.append(await reader.readuntil(b"\r\n\r\n"))
        writer.write(
            b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
            + f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode()
            + body
        )
        await writer.drain()
        writer.close()

    async def reads() -> list[PodListing]:
        server = await asyncio.start_server(answer, "127.0.0.1", 0, ssl=serving)
        port = server.sockets[0].getsockname()[1]
        found = []
        async with server:
            for url, verify, address in (
                (f"https://localhost:{port}", None, None),
                (f"https://localhost:{port}", trusted, None),
                (f"https://127.0.0.1:{port}", trusted, None),
                (f"https://localhost:{port}", trusted, "127.0.0.1"),
            ):
                reader = RancherReader(
                    url,
                    "aks-sre-lab",
                    cluster_id="c-synth01",
                    timeout_seconds=5,
                    verify=verify,
                    address=address,
                )
                found.append(await reader.list_pods("otel-demo", RANCHER_BEARER))
        return found

    untrusted, accepted, wrong_host, by_address = asyncio.run(reads())

    assert untrusted == PodListing.failed("otel-demo", ReadErrorKind.UNREACHABLE)
    assert accepted == PodListing.listed("otel-demo", LISTED)
    assert wrong_host == PodListing.failed("otel-demo", ReadErrorKind.UNREACHABLE)
    assert by_address == PodListing.listed("otel-demo", LISTED)
    assert len(received) == 2
    for request in received:
        assert request.startswith(b"GET /k8s/clusters/c-synth01/api/v1/namespaces/otel-demo/pods?")
        assert f"bearer {RANCHER_BEARER}".encode() in request.lower()
        assert b"\r\nhost: localhost:" in request.lower()
    default = tls_context()
    assert (default.check_hostname, default.verify_mode) == (True, ssl.CERT_REQUIRED)


def test_req_050_settings_name_rancher_the_caller_and_the_namespaces() -> None:
    """REQ-050, REQ-102.1, BR9.2: the read server's settings, and what stops it starting.

    Rancher's address must be https with no path; the caller must be an object
    ID; the namespaces must be Kubernetes names; the time limit stays within
    the gateway's 30 seconds. Defaults: the lab cluster's name and the demo
    namespace only.
    """
    base = {"RANCHER_URL": f"{RANCHER_URL}/", "ALLOWED_CALLER_OID": GATEWAY_OID.upper()}

    defaults = ReadServerSettings.from_environ(base)
    custom = ReadServerSettings.from_environ(
        {
            **base,
            "ALLOWED_NAMESPACES": "otel-demo, checkout",
            "RANCHER_CLUSTER_ID": "c-synth01",
            "RANCHER_CLUSTER_NAME": "aks-other",
            "RANCHER_TIMEOUT_SECONDS": "5",
            "RANCHER_ADDRESS": " 10.40.8.4 ",
        }
    )

    assert (defaults.rancher_url, defaults.allowed_caller_oid) == (RANCHER_URL, GATEWAY_OID)
    assert (defaults.cluster_name, defaults.cluster_id) == ("aks-sre-lab", None)
    assert (defaults.allowed_namespaces, defaults.timeout_seconds) == (("otel-demo",), 10.0)
    assert (defaults.rancher_address, custom.rancher_address) == (None, "10.40.8.4")
    assert custom.allowed_namespaces == ("otel-demo", "checkout")
    assert (custom.cluster_id, custom.cluster_name, custom.timeout_seconds) == (
        "c-synth01",
        "aks-other",
        5.0,
    )
    for change, setting in (
        ({"RANCHER_URL": "http://rancher.example.test"}, "RANCHER_URL"),
        ({"RANCHER_URL": f"{RANCHER_URL}/v3"}, "RANCHER_URL"),
        ({"ALLOWED_CALLER_OID": "gateway"}, "ALLOWED_CALLER_OID"),
        ({"ALLOWED_NAMESPACES": "otel-demo,Kube System"}, "ALLOWED_NAMESPACES"),
        ({"RANCHER_CLUSTER_ID": "C_1"}, "RANCHER_CLUSTER_ID"),
        ({"RANCHER_TIMEOUT_SECONDS": "60"}, "RANCHER_TIMEOUT_SECONDS"),
        ({"RANCHER_ADDRESS": "rancher.internal"}, "RANCHER_ADDRESS"),
    ):
        with pytest.raises(SettingsError, match=setting):
            ReadServerSettings.from_environ({**base, **change})
    with pytest.raises(SettingsError, match="RANCHER_URL"):
        ReadServerSettings.from_environ({"ALLOWED_CALLER_OID": GATEWAY_OID})
    with pytest.raises(ValueError, match="https"):
        RancherReader("http://rancher.example.test", "aks-sre-lab")


def test_req_140_the_read_server_exports_its_telemetry_as_itself_and_flushes_on_exit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """REQ-140.4, ADR-0024: the export is set up before it serves, under the role ``read-server``.

    When the server stops, even on an error, what it holds is flushed.
    """
    import agents.read_server.server as server

    events: list[str] = []
    monkeypatch.setenv("RANCHER_URL", RANCHER_URL)
    monkeypatch.setenv("ALLOWED_CALLER_OID", GATEWAY_OID)
    monkeypatch.setattr(
        server, "configure_export", lambda *, service_name: events.append(f"export {service_name}")
    )
    monkeypatch.setattr(server, "flush", lambda: events.append("flush"))

    def serve(app: Any, **_: Any) -> None:
        events.append("serve")
        raise KeyboardInterrupt

    monkeypatch.setattr(server.uvicorn, "run", serve)

    with pytest.raises(KeyboardInterrupt):
        server.main()

    assert events == ["export read-server", "serve", "flush"]
