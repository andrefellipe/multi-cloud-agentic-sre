"""Tests of the waits in tools/lab/configure_rancher_azure.py (REQ-021, REQ-022).

In a wait, a connection error, a timeout or a 5xx answer means "not ready yet"
until the deadline, and a 4xx answer stops the run at once. A body that is not
JSON stops the run with a message that names the request, never its token.
Rancher here is a scripted httpx.MockTransport, and the clock is fake, so no
test reaches a network or waits for real.
"""

import io
import secrets
from collections.abc import Callable
from types import ModuleType
from typing import Any

import httpx
import pytest

RANCHER_URL = "https://rancher.example.com"
CLUSTER_ID = "c-abcde"
CLUSTER_PATH = f"/v3/clusters/{CLUSTER_ID}"
TOKENS_PATH = "/v3/clusterregistrationtokens"
NAMESPACE_PATH = f"/k8s/clusters/{CLUSTER_ID}/api/v1/namespaces/observability"

Answer = httpx.Response | Exception


def _cluster(ready: bool) -> httpx.Response:
    status = "True" if ready else "False"
    return httpx.Response(
        200, json={"id": CLUSTER_ID, "conditions": [{"type": "Ready", "status": status}]}
    )


def _tokens(command: str | None) -> httpx.Response:
    items = [{"id": "crt-1", "command": command}] if command is not None else []
    return httpx.Response(200, json={"type": "collection", "data": items})


class ScriptedRancher:
    """Answers each path with the next answer of its script; the last answer repeats."""

    def __init__(self, scripts: dict[tuple[str, str], list[Answer]]) -> None:
        self.scripts = scripts
        self.calls: list[tuple[str, str]] = []

    def handle(self, request: httpx.Request) -> httpx.Response:
        key = (request.method, request.url.path)
        self.calls.append(key)
        script = self.scripts[key]
        answer = script.pop(0) if len(script) > 1 else script[0]
        if isinstance(answer, Exception):
            raise answer
        return answer


def _api(script: ModuleType, rancher: ScriptedRancher, bearer: str) -> tuple[Any, Any, io.StringIO]:
    out = io.StringIO()
    console = script.Console(out=out, err=io.StringIO())
    console.secret(bearer)
    api = script.RancherAPI(
        RANCHER_URL, bearer, console, transport=httpx.MockTransport(rancher.handle)
    )
    return api, console, out


@pytest.fixture
def settings(configure_rancher_azure: ModuleType, lab_azure: Any) -> Any:
    return configure_rancher_azure.load_settings(lab_azure.settings_json())


@pytest.fixture
def bearer() -> str:
    return f"token-abcde:{secrets.token_urlsafe(32)}"


def test_req_022_cluster_wait_rides_out_a_connection_error_and_a_503(
    configure_rancher_azure: ModuleType,
    settings: Any,
    azure_clock: tuple[Any, Any],
    bearer: str,
) -> None:
    request = httpx.Request("GET", RANCHER_URL + CLUSTER_PATH)
    rancher = ScriptedRancher(
        {
            ("GET", CLUSTER_PATH): [
                _cluster(ready=False),
                httpx.ConnectError("refused", request=request),
                httpx.Response(503, json={"code": "ServiceUnavailable", "message": "starting"}),
                _cluster(ready=True),
            ],
            ("GET", TOKENS_PATH): [_tokens("kubectl apply -f https://rancher.example.com/x.yaml")],
        }
    )
    api, console, out = _api(configure_rancher_azure, rancher, bearer)

    configure_rancher_azure.ensure_cluster_active(
        api, CLUSTER_ID, settings, azure_clock[1], console
    )

    assert rancher.calls.count(("GET", CLUSTER_PATH)) == 4
    assert azure_clock[0].sleeps == [settings.poll_seconds, settings.poll_seconds]
    assert f"Cluster {settings.cluster_name}: ready" in out.getvalue()


def test_req_022_registration_wait_stops_at_its_deadline_and_names_the_last_error(
    configure_rancher_azure: ModuleType,
    settings: Any,
    azure_clock: tuple[Any, Any],
    bearer: str,
) -> None:
    request = httpx.Request("GET", RANCHER_URL + TOKENS_PATH)
    rancher = ScriptedRancher(
        {
            ("GET", TOKENS_PATH): [_tokens(None), httpx.ConnectTimeout("slow", request=request)],
            ("POST", TOKENS_PATH): [httpx.Response(201, json={"id": "crt-1"})],
        }
    )
    api, _, _ = _api(configure_rancher_azure, rancher, bearer)

    with pytest.raises(configure_rancher_azure.ConfigureError) as raised:
        configure_rancher_azure.registration_command(api, CLUSTER_ID, settings, azure_clock[1])

    message = str(raised.value)
    assert "has not produced a registration command" in message
    assert f"last error: GET {TOKENS_PATH} failed: ConnectTimeout" in message
    assert sum(azure_clock[0].sleeps) >= settings.wait_seconds
    assert sum(azure_clock[0].sleeps) < settings.wait_seconds + 2 * settings.poll_seconds
    assert bearer not in message


def test_req_022_a_4xx_in_the_namespace_wait_stops_at_once(
    configure_rancher_azure: ModuleType,
    settings: Any,
    azure_clock: tuple[Any, Any],
    bearer: str,
) -> None:
    rancher = ScriptedRancher(
        {
            ("GET", NAMESPACE_PATH): [
                httpx.Response(403, json={"code": "Forbidden", "message": "no"})
            ]
        }
    )
    api, console, _ = _api(configure_rancher_azure, rancher, bearer)

    with pytest.raises(configure_rancher_azure.RancherError) as raised:
        configure_rancher_azure.ensure_collector_secret(
            api, CLUSTER_ID, "InstrumentationKey=x", settings, azure_clock[1], console
        )

    assert not isinstance(raised.value, configure_rancher_azure.RancherNotReadyError)
    assert "HTTP 403" in str(raised.value)
    assert rancher.calls == [("GET", NAMESPACE_PATH)]
    assert azure_clock[0].sleeps == []


@pytest.mark.parametrize(
    ("path", "call"),
    [
        (
            NAMESPACE_PATH,
            lambda script, api, settings, clock, console: script.ensure_collector_secret(
                api, CLUSTER_ID, "InstrumentationKey=x", settings, clock, console
            ),
        ),
        (CLUSTER_PATH, lambda script, api, settings, clock, console: api.get(CLUSTER_PATH)),
    ],
    ids=["in-a-wait", "outside-a-wait"],
)
def test_req_021_a_body_that_is_not_json_names_the_path_and_never_the_token(
    configure_rancher_azure: ModuleType,
    settings: Any,
    azure_clock: tuple[Any, Any],
    bearer: str,
    path: str,
    call: Callable[..., Any],
) -> None:
    rancher = ScriptedRancher({("GET", path): [httpx.Response(200, text=f"<html>{bearer}</html>")]})
    api, console, _ = _api(configure_rancher_azure, rancher, bearer)

    with pytest.raises(configure_rancher_azure.RancherError) as raised:
        call(configure_rancher_azure, api, settings, azure_clock[1], console)

    message = str(raised.value)
    assert message == f"GET {path} returned a body that is not JSON (HTTP 200)"
    assert bearer not in message
    assert rancher.calls == [("GET", path)]
    assert azure_clock[0].sleeps == []


def test_req_021_a_sign_in_answer_that_is_not_json_names_the_path_and_never_the_password(
    configure_rancher_azure: ModuleType,
) -> None:
    password = secrets.token_urlsafe(24)
    transport = httpx.MockTransport(lambda request: httpx.Response(200, text="<html>login</html>"))

    with pytest.raises(configure_rancher_azure.ConfigureError) as raised:
        configure_rancher_azure.login(RANCHER_URL, "admin", password, transport)

    message = str(raised.value)
    assert message == "POST /v1-public/login returned a body that is not JSON (HTTP 200)"
    assert password not in message
