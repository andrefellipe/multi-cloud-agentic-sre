"""Tests of the four function apps' entry points and limits (plan Steps 26 and 27).

Each function is taken from its app as the Functions worker takes it, and called
with the trigger's input. The components behind it run on the in-memory fakes;
:meth:`FakeQueue.run` settles Service Bus messages as the host does.
"""

import ast
import json
import os
from datetime import timedelta
from pathlib import Path
from typing import Any

import azure.functions as func
import httpx
import pytest
from azure.cosmos.exceptions import CosmosHttpResponseError

from agents.contracts.settings import SettingsError
from agents.functions import runtime
from agents.functions.intake import function_app as intake_app
from agents.functions.notifier import function_app as notifier_app
from agents.functions.pipeline import function_app as pipeline_app
from agents.functions.runtime import Lazy
from agents.functions.starter import function_app as starter_app
from agents.intake.consumer import MessageNotProcessedError
from agents.intake.webhook import AlertWebhook
from agents.ledger.errors import StoreUnavailable
from agents.notifier.notifier import Notifier, NotifierSettings
from agents.secure_webhook import SecureWebhookGate
from agents.starter.starter import (
    SessionRuntimeError,
    SessionStarter,
    SessionStartNotDoneError,
    StartAnswer,
    StarterSettings,
)
from agents.telemetry import Telemetry
from tests.u1.fakes import notifications, tokens
from tests.u1.fakes.key_vault import TEST_WEBHOOK_URL, FakeKeyVault
from tests.u1.fakes.service_bus import FakeMessage, FakeQueue

APPS = Path(intake_app.__file__).resolve().parents[1]
SETTINGS = (
    "AZURE_CLIENT_ID",
    "COSMOS_ENDPOINT",
    "SERVICE_BUS_NAMESPACE",
    "KEY_VAULT_URL",
    "ENTRA_TENANT_ID",
    "WEBHOOK_AUDIENCE",
    "ALERT_RULE_ID_PREFIXES",
    "DEAD_LETTER_ALERT_RULE",
)


_INDEXED: dict[str, dict[str, Any]] = {}


def functions(module: Any) -> dict[str, Any]:
    """The app's functions by name, as the worker indexes them (once per app, as it does)."""
    if module.__name__ not in _INDEXED:
        _INDEXED[module.__name__] = {f.get_function_name(): f for f in module.app.get_functions()}
    return _INDEXED[module.__name__]


def call(module: Any, name: str, *args: Any) -> Any:
    return functions(module)[name].get_user_function()(*args)


def post(route: str, body: bytes, authorization: str | None = None) -> func.HttpRequest:
    headers = {} if authorization is None else {"Authorization": authorization}
    return func.HttpRequest("POST", f"https://app.invalid/api/{route}", headers=headers, body=body)


def answered(response: func.HttpResponse) -> tuple[int, str]:
    return response.status_code, json.loads(response.get_body())["outcome"]


def gate(clock: Any, component: str) -> SecureWebhookGate:
    return SecureWebhookGate(
        tokens.SETTINGS, tokens.StaticKeys(), telemetry=Telemetry(component), clock=clock.now
    )


def test_req_030_intake_app_answers_the_action_group_over_http(
    monkeypatch: pytest.MonkeyPatch, fake_clock: Any, telemetry: Any
) -> None:
    """REQ-030.1, REQ-140.1: ``POST /api/alerts`` maps the webhook's answer to HTTP (C1, SD-2).

    A valid call is answered 202 with the notification on the queue; a call with
    no token 401; and a call the queue refuses 503, so the action group retries.
    """
    queue = FakeQueue("alerts", fake_clock.now)
    webhook = AlertWebhook(gate(fake_clock, "webhook"), queue)
    monkeypatch.setattr(intake_app, "webhook", Lazy(lambda: webhook, "webhook"))
    body = json.dumps(notifications.notification()).encode()
    token = tokens.bearer(fake_clock.now())

    accepted = call(intake_app, "alerts", post("alerts", body, token))
    refused = call(intake_app, "alerts", post("alerts", body))
    queue.send_failures.append("ServiceBusConnectionError")
    failed = call(intake_app, "alerts", post("alerts", body, token))

    assert answered(accepted) == (202, "enqueued")
    assert accepted.mimetype == "application/json"
    assert answered(refused) == (401, "missing_token")
    assert answered(failed) == (503, "enqueue_failed")
    assert queue.bodies() == [body.decode()]


def test_req_140_app_that_cannot_start_fails_loudly_and_loses_nothing(
    monkeypatch: pytest.MonkeyPatch, fake_clock: Any, telemetry: Any
) -> None:
    """REQ-140.1, REQ-103.2: a missing setting is named in the log, and no alert is lost.

    The HTTP apps answer 503, so the action group calls again. The Service Bus
    functions raise, so the host abandons the message and the queue keeps it,
    dead-lettering it after its deliveries.
    """
    for name in SETTINGS:
        monkeypatch.delenv(name, raising=False)
    queue = FakeQueue("alerts", fake_clock.now)
    queue.send(json.dumps(notifications.notification()))

    over_http = [
        call(intake_app, "alerts", post("alerts", b"{}", tokens.bearer(fake_clock.now()))),
        call(notifier_app, "notify", post("notify", b"{}", tokens.bearer(fake_clock.now()))),
    ]
    results = queue.run(lambda message: call(pipeline_app, "consume_alert", message))
    with pytest.raises(SettingsError, match="AZURE_CLIENT_ID"):
        call(starter_app, "start_session", FakeMessage("{}", "m-1", delivery_count=1))

    assert [answered(response) for response in over_http] == [(503, "unavailable")] * 2
    assert [type(result) for result in results] == [SettingsError] * 3
    assert len(queue.dead_letters) == 1
    failures = [line for line in telemetry.logs() if line.get("reason") == "startup_failed"]
    assert len(failures) == 6
    assert {line["error_class"] for line in failures} == {"SettingsError"}
    named = {line["message"].split()[3] for line in failures}
    assert named == {"ENTRA_TENANT_ID", "AZURE_CLIENT_ID"}
    assert len(telemetry.metrics("StartupErrors", component="webhook")) == 1


def test_req_140_every_function_exports_its_telemetry_when_it_ends(
    monkeypatch: pytest.MonkeyPatch, fake_clock: Any, telemetry: Any
) -> None:
    """REQ-140.4, ADR-0024: each invocation ends with one flush, also when it fails.

    Metrics wait in memory for the next export, and an idle instance can be
    removed first. Here every app fails to start: the HTTP functions answer 503,
    the queue and timer functions raise, and each has flushed once.
    """
    for name in SETTINGS:
        monkeypatch.delenv(name, raising=False)
    flushes: list[str] = []
    monkeypatch.setattr(runtime, "flush", lambda: flushes.append("flushed"))
    token = tokens.bearer(fake_clock.now())

    call(intake_app, "alerts", post("alerts", b"{}", token))
    call(notifier_app, "notify", post("notify", b"{}", token))
    for module, name, argument in (
        (pipeline_app, "consume_alert", FakeMessage("{}", "m-1", delivery_count=1)),
        (pipeline_app, "recovery_sweep", object()),
        (starter_app, "start_session", FakeMessage("{}", "m-2", delivery_count=1)),
    ):
        with pytest.raises(SettingsError):
            call(module, name, argument)

    assert flushes == ["flushed"] * 5


@pytest.mark.parametrize("module", [intake_app, notifier_app, pipeline_app, starter_app])
def test_req_140_every_app_starts_its_telemetry_export_when_it_is_loaded(module: Any) -> None:
    """REQ-140.4, ADR-0024: each app calls ``start_telemetry()`` at the top of its module.

    That is when the host loads it, once per instance; the call never raises,
    so a missing setting cannot stop the host from indexing the functions.
    """
    tree = ast.parse(Path(module.__file__).read_text(encoding="utf-8"))
    calls = [
        statement.value.func.id
        for statement in tree.body
        if isinstance(statement, ast.Expr)
        and isinstance(statement.value, ast.Call)
        and isinstance(statement.value.func, ast.Name)
    ]

    assert calls == ["start_telemetry"]


@pytest.mark.parametrize(
    ("site_name", "role"),
    [("func-sre-intake-x1y2z3", "func-sre-intake-x1y2z3"), ("  ", None), (None, None)],
)
def test_req_140_start_telemetry_names_the_role_after_the_app(
    monkeypatch: pytest.MonkeyPatch, site_name: str | None, role: str | None
) -> None:
    """REQ-140.4, ADR-0024: the app's export reads the settings the Functions host is given.

    Its role is the app's site name, the one the host reports its requests
    under; on Functions the distro's resource detectors name none, so without
    it every app would be ``unknown_service:python``.
    """
    settings = {"APPLICATIONINSIGHTS_CONNECTION_STRING": "InstrumentationKey=placeholder"}
    if site_name is not None:
        settings[runtime.SITE_NAME_SETTING] = site_name
    setups: list[tuple[object, str | None]] = []

    def configure_export(environ: object, *, service_name: str | None) -> bool:
        setups.append((environ, service_name))
        return True

    monkeypatch.setattr(runtime, "configure_export", configure_export)

    assert runtime.start_telemetry(settings) is True
    assert setups == [(settings, role)]


def test_req_140_start_telemetry_reads_the_process_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """REQ-140.4: in the app, the settings are the process environment."""
    monkeypatch.setenv(runtime.SITE_NAME_SETTING, "func-sre-notifier-x1y2z3")
    setups: list[tuple[object, str | None]] = []
    monkeypatch.setattr(
        runtime,
        "configure_export",
        lambda environ, *, service_name: setups.append((environ, service_name)) or True,
    )

    assert runtime.start_telemetry() is True
    assert setups == [(os.environ, "func-sre-notifier-x1y2z3")]


def test_req_141_pipeline_app_applies_a_redelivered_message_once(
    monkeypatch: pytest.MonkeyPatch, azure_pipeline: Any, fake_clock: Any, telemetry: Any
) -> None:
    """REQ-141.1, REQ-140.1, REQ-033: ``consume_alert`` under redelivery (SC-3, BR2.2).

    The first delivery fails on the store and raises, so the host abandons the
    message; the second applies it. The same notification delivered again, and
    once more with no delivery count from the host, is a duplicate. A message
    that can never be read is dead-lettered after three deliveries.
    """
    built = pipeline_app.Pipeline(azure_pipeline.consumer, azure_pipeline.sweep, "alerts")
    monkeypatch.setattr(pipeline_app, "pipeline", Lazy(lambda: built, "intake"))
    consume = functions(pipeline_app)["consume_alert"].get_user_function()
    body = json.dumps(notifications.notification(fired_at=fake_clock.now()))
    azure_pipeline.container.failures.extend(
        CosmosHttpResponseError(status_code=503, message="unavailable") for _ in range(3)
    )
    azure_pipeline.alerts.send(body)

    first = azure_pipeline.alerts.run(consume)
    azure_pipeline.alerts.send(body)
    azure_pipeline.alerts.send("not json {")
    second = azure_pipeline.alerts.run(consume)
    consume(FakeMessage(body, "no-count", delivery_count=0))

    assert [type(result) for result in first] == [MessageNotProcessedError, type(None)]
    assert [m.delivery_count for m in azure_pipeline.alerts.completed] == [2, 1]
    assert [type(result) for result in second] == [type(None)] + [MessageNotProcessedError] * 3
    assert [m.body for m, _ in azure_pipeline.alerts.dead_letters] == ["not json {"]
    (incident,) = azure_pipeline.incidents()
    assert incident.alert_count == 1
    assert len(azure_pipeline.requests()) == 1
    assert telemetry.metrics("AlertsDuplicate", component="intake") == [1.0, 1.0]


def test_req_140_pipeline_app_runs_the_recovery_sweep_on_its_timer(
    monkeypatch: pytest.MonkeyPatch, azure_pipeline: Any, fake_clock: Any, telemetry: Any
) -> None:
    """REQ-140, REQ-034: ``recovery_sweep`` asks again for a session that never started (BR2.5).

    A sweep that cannot read the store raises, so the failed run shows in the
    host's own records too.
    """
    built = pipeline_app.Pipeline(azure_pipeline.consumer, azure_pipeline.sweep, "alerts")
    monkeypatch.setattr(pipeline_app, "pipeline", Lazy(lambda: built, "intake"))
    azure_pipeline.session_starts.send_failures.append("ServiceBusConnectionError")
    azure_pipeline.deliver(notifications.notification(fired_at=fake_clock.now()))
    assert azure_pipeline.requests() == []
    timer = object()

    call(pipeline_app, "recovery_sweep", timer)
    fake_clock.advance(minutes=5)
    call(pipeline_app, "recovery_sweep", timer)

    (request,) = azure_pipeline.requests()
    assert request["service"] == "payment"
    assert [line["outcome"] for line in telemetry.logs() if line["message"] == "sweep done"] == [
        "done",
        "done",
    ]
    azure_pipeline.container.failures.append(
        CosmosHttpResponseError(status_code=503, message="unavailable")
    )
    with pytest.raises(StoreUnavailable):
        call(pipeline_app, "recovery_sweep", timer)


def test_req_034_starter_app_retries_a_refused_start_on_redelivery(
    monkeypatch: pytest.MonkeyPatch, azure_pipeline: Any, fake_clock: Any, telemetry: Any
) -> None:
    """REQ-034, REQ-140, REQ-141: ``start_session`` under redelivery (BR4.5, SC-3).

    The first delivery is refused by the hosted agent: the starter waits, then
    raises, and the host abandons the message. The second delivery starts the
    session, as attempt 2, and the message completes.
    """
    calls: list[tuple[str, int, str]] = []
    answers: list[Any] = [SessionRuntimeError("HTTP503"), StartAnswer("accepted")]

    class Runtime:
        def start_session(self, request: Any, session_id: str) -> StartAnswer:
            calls.append((request.incident_id, request.attempt, session_id))
            answer = answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer

    sleeps: list[float] = []
    starter = SessionStarter(
        StarterSettings(), azure_pipeline.ledger, Runtime(), sleep=sleeps.append
    )
    monkeypatch.setattr(starter_app, "starter", Lazy(lambda: starter, "starter"))
    azure_pipeline.deliver(
        notifications.notification(fired_at=fake_clock.now() - timedelta(seconds=5))
    )
    (incident,) = azure_pipeline.incidents()

    results = azure_pipeline.session_starts.run(
        functions(starter_app)["start_session"].get_user_function()
    )

    assert [type(result) for result in results] == [SessionStartNotDoneError, type(None)]
    assert sleeps == [30.0]
    session_id = f"sre-lab-incident-{incident.incident_id}"
    assert calls == [(incident.incident_id, 1, session_id), (incident.incident_id, 2, session_id)]
    assert azure_pipeline.session_starts.messages == []
    assert azure_pipeline.session_starts.dead_letters == []


def test_req_140_notifier_app_checks_the_caller_before_it_posts(
    monkeypatch: pytest.MonkeyPatch, fake_clock: Any, telemetry: Any
) -> None:
    """REQ-140.2, REQ-030.1, REQ-103.2: ``POST /api/notify`` is a secure webhook too (SD-2).

    Without a valid token, or for another subscription's rule, nothing is read
    from the vault and nothing is posted. An admitted call is answered 200 even
    when Slack is down, since the notifier has made its own three posts (BR6.5).
    """
    posts: list[str] = []
    statuses = [200, 500, 500, 500]

    def slack(request: httpx.Request) -> httpx.Response:
        posts.append(json.loads(request.content)["text"])
        return httpx.Response(statuses.pop(0))

    vault = FakeKeyVault({"slack-webhook-url": TEST_WEBHOOK_URL})
    notifier = Notifier(
        NotifierSettings(dead_letter_alert_rule="Dead letters waiting"),
        secrets=vault,
        http=httpx.Client(transport=httpx.MockTransport(slack)),
        clock=fake_clock.now,
        sleep=lambda seconds: None,
    )
    built = notifier_app.NotifierEndpoint(gate(fake_clock, "notifier"), notifier)
    monkeypatch.setattr(notifier_app, "endpoint", Lazy(lambda: built, "notifier"))
    alert = notifications.load("ops-dead-letters-fired.json")
    body = json.dumps(alert).encode()
    alert["data"]["essentials"]["alertRuleID"] = "/subscriptions/99999999/rules/Dead letters"
    foreign = json.dumps(alert).encode()
    token = tokens.bearer(fake_clock.now())
    other_app = tokens.bearer(fake_clock.now(), aud="api://sre-intake-other")

    refused = [
        call(notifier_app, "notify", post("notify", body)),
        call(notifier_app, "notify", post("notify", body, other_app)),
        call(notifier_app, "notify", post("notify", foreign, token)),
    ]

    assert [answered(response) for response in refused] == [
        (401, "missing_token"),
        (401, "wrong_audience"),
        (403, "foreign_alert_rule"),
    ]
    assert (vault.reads, posts) == ([], [])

    sent = call(notifier_app, "notify", post("notify", body, token))
    failed = call(notifier_app, "notify", post("notify", body, token))

    assert [answered(sent), answered(failed)] == [(200, "sent"), (200, "failed")]
    assert len(posts) == 4
    assert posts[0].startswith(":warning: Dead letters are waiting in alerts: 3 items.")
    assert TEST_WEBHOOK_URL not in telemetry.raw


def test_req_130_host_files_and_triggers_carry_the_caps_of_the_design() -> None:
    """REQ-130.3, REQ-120.5, REQ-030.1: each app's limits and triggers are the design's (SC-1).

    Service Bus concurrency is 10 for the consumer and 5 for the starter, with
    the lock renewed for up to 5 minutes; HTTP concurrency is 10 for the webhook
    and 2 for the notifier. The HTTP functions take POST only and have no
    function key; the queue triggers name their queue by app setting and connect
    with the identity-based connection.
    """
    hosts = {
        name: json.loads((APPS / name / "host.json").read_text(encoding="utf-8"))
        for name in ("intake", "pipeline", "starter", "notifier")
    }
    bundle = {"id": "Microsoft.Azure.Functions.ExtensionBundle", "version": "[4.0.0, 5.0.0)"}
    service_bus = {
        "prefetchCount": 0,
        "autoCompleteMessages": True,
        "maxAutoLockRenewalDuration": "00:05:00",
    }

    assert {name: host["extensionBundle"] for name, host in hosts.items()} == dict.fromkeys(
        hosts, bundle
    )
    assert {name: host["functionTimeout"] for name, host in hosts.items()} == {
        "intake": "00:00:10",
        "pipeline": "00:01:00",
        "starter": "00:01:00",
        "notifier": "00:00:30",
    }
    assert hosts["pipeline"]["extensions"] == {
        "serviceBus": {"maxConcurrentCalls": 10, **service_bus}
    }
    assert hosts["starter"]["extensions"] == {
        "serviceBus": {"maxConcurrentCalls": 5, **service_bus}
    }
    assert hosts["intake"]["extensions"] == {
        "http": {"routePrefix": "api", "maxConcurrentRequests": 10}
    }
    assert hosts["notifier"]["extensions"] == {
        "http": {"routePrefix": "api", "maxConcurrentRequests": 2}
    }

    def bindings(module: Any) -> dict[str, dict[str, Any]]:
        return {
            name: function.get_bindings_dict()["bindings"][0]
            for name, function in functions(module).items()
        }

    for module, route in ((intake_app, "alerts"), (notifier_app, "notify")):
        (http,) = bindings(module).values()
        assert (http["type"], http["route"]) == ("httpTrigger", route)
        assert [method.value for method in http["methods"]] == ["POST"]
        assert http["authLevel"] is func.AuthLevel.ANONYMOUS
    pipeline = bindings(pipeline_app)
    assert set(pipeline) == {"consume_alert", "recovery_sweep"}
    assert (pipeline["consume_alert"]["queueName"], pipeline["consume_alert"]["connection"]) == (
        "%ALERTS_QUEUE%",
        "ServiceBusConnection",
    )
    assert pipeline["recovery_sweep"]["type"] == "timerTrigger"
    assert pipeline["recovery_sweep"]["schedule"] == "0 */5 * * * *"
    assert pipeline["recovery_sweep"]["runOnStartup"] is False
    (start,) = bindings(starter_app).values()
    assert (start["type"], start["queueName"], start["connection"]) == (
        "serviceBusTrigger",
        "%SESSION_STARTS_QUEUE%",
        "ServiceBusConnection",
    )
