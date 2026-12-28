"""What infra/azure/permanent says and what the code reads, pinned together (plan Step 28).

Terraform names the queues, the ledger's container, the app settings and the
webhook routes; the code has the same names as defaults, constants and trigger
declarations. Nothing but these tests would notice one side changing alone,
before a deployed app failed to start or a queue dead-lettered early.

The Terraform files are read as text: the few values compared here are written
out literally in them. ``terraform validate`` and the plan check in CI judge the
rest.
"""

import json
import os
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from agents import azure as clients
from agents.contracts.lab_operations import SETTINGS_FILE, LabOperations
from agents.functions import runtime
from agents.functions.intake import function_app as intake_app
from agents.functions.labstop import function_app as labstop_app
from agents.functions.notifier import function_app as notifier_app
from agents.functions.pipeline import function_app as pipeline_app
from agents.functions.starter import function_app as starter_app
from agents.intake import consumer
from agents.ledger import cosmos
from agents.notifier import notifier
from tests.u1.fakes import tokens
from tests.u1.fakes.service_bus import FakeQueue

REPO_ROOT = Path(__file__).resolve().parents[3]
PERMANENT = REPO_ROOT / "infra" / "azure" / "permanent"
APPS = REPO_ROOT / "agents" / "functions"
# u3 adds the fifth, the lab stop job; tests/u3/test_permanent_lab_stop_wiring.py
# checks the rest of its wiring.
FUNCTION_APPS = ("intake", "pipeline", "starter", "notifier", "labstop")
ALERTS_QUEUE = consumer.DEFAULT_LAB_TOPIC

# A value for each setting whose content the code checks when it starts; any
# other setting gets a plain word.
VALUES = {
    "AZURE_CLIENT_ID": "44444444-4444-4444-4444-444444444444",
    "COSMOS_ENDPOINT": "https://cosmos-example.documents.invalid:443/",
    "SERVICE_BUS_NAMESPACE": "sbns-example.servicebus.invalid",
    "KEY_VAULT_URL": "https://kv-example.vault.invalid",
    "ENTRA_TENANT_ID": tokens.TENANT_ID,
    "WEBHOOK_AUDIENCE": tokens.AUDIENCE,
    "ALERT_RULE_ID_PREFIXES": tokens.RULE_PREFIX,
    "ALERTS_MAX_DELIVERY_COUNT": "3",
    "HOSTED_AGENT_PROJECT_ENDPOINT": "https://aif-example.services.ai.invalid/api/projects/p",
    "HOSTED_AGENT_NAME": "sre-skeleton",
    # The lab stop job's: the value Terraform's jsonencode builds from the file.
    "LAB_SETTINGS": LabOperations.from_file(SETTINGS_FILE).job_settings().to_app_setting(),
    "AZURE_SUBSCRIPTION_ID": "00000000-0000-0000-0000-000000000000",
}


def terraform(name: str) -> str:
    return (PERMANENT / name).read_text(encoding="utf-8")


def block(text: str, opening: str) -> str:
    """The body between the braces that follow ``opening``, nested braces included."""
    after = text.index(opening) + len(opening)
    start = text.index("{", after - 1 if opening.endswith("{") else after)
    depth = 0
    for position in range(start, len(text)):
        if text[position] == "{":
            depth += 1
        elif text[position] == "}":
            depth -= 1
            if depth == 0:
                return text[start + 1 : position]
    raise AssertionError(f"no closing brace after {opening!r}")


def names(body: str) -> set[str]:
    """The argument names assigned at the start of a line in a block's body."""
    return set(re.findall(r"^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=", body, flags=re.MULTILINE))


def literal(body: str, name: str) -> str:
    """The quoted value or the number assigned to ``name`` in a block's body."""
    found = re.search(rf'^\s*{re.escape(name)}\s*=\s*(?:"([^"]*)"|(\d+))\s*$', body, re.MULTILINE)
    assert found is not None, f"{name} is not assigned a literal"
    return found.group(1) if found.group(1) is not None else found.group(2)


def app_settings(app: str) -> set[str]:
    """Every setting Terraform gives one function app: the module's and the app's own."""
    module = terraform("modules/function_app/main.tf")
    apps = block(terraform("functions.tf"), "function_apps = {")
    own = block(apps, f"{app} = {{")
    settings = names(block(module, "base_settings = {")) | names(block(own, "settings = {"))
    if literal_word(own, "service_bus_trigger") == "true":
        # The module gives these only when it is handed the namespace: `? {} : {`.
        trigger = names(block(module[module.index("trigger_settings =") :], ": {"))
        assert trigger, "the module's trigger settings were not found"
        settings |= trigger
    return settings


def build_lab_stop_run() -> object:
    """The lab stop job's run, built from the environment as each invocation builds it."""
    return labstop_app.build_run(os.environ)


def literal_word(body: str, name: str) -> str:
    found = re.search(rf"^\s*{re.escape(name)}\s*=\s*(\w+)\s*$", body, re.MULTILINE)
    assert found is not None, f"{name} is not assigned a word"
    return found.group(1)


def test_req_130_queues_are_the_ones_the_code_and_its_fakes_assume() -> None:
    """REQ-130.3, REQ-140.1: the queues' names, lock and delivery count match the code (ADR-0020).

    The consumer counts deliveries against the same number the queue
    dead-letters at, the pipeline is told that number from the queue itself,
    and the in-memory queue the tests run on behaves as the real one is set.
    """
    text = terraform("service_bus.tf")
    alerts = block(text, 'resource "azurerm_servicebus_queue" "alerts"')
    session_starts = block(text, 'resource "azurerm_servicebus_queue" "session_starts"')
    deliveries = int(literal(block(text, "locals"), "queue_max_delivery_count"))
    fake = FakeQueue(ALERTS_QUEUE, lambda: datetime(2026, 12, 7, tzinfo=UTC))

    assert deliveries == consumer.DEFAULT_MAX_DELIVERY_COUNT == fake.max_delivery_count
    assert literal(alerts, "name") == ALERTS_QUEUE
    assert literal(session_starts, "name") == clients.DEFAULT_SESSION_START_QUEUE
    for queue in (alerts, session_starts):
        assert "max_delivery_count                   = local.queue_max_delivery_count" in queue
        assert literal(queue, "lock_duration") == f"PT{fake.lock_seconds}S"
        assert literal(queue, "default_message_ttl") == "P1D"
        assert literal_word(queue, "dead_lettering_on_message_expiration") == "true"
    assert (
        "ALERTS_MAX_DELIVERY_COUNT = tostring(azurerm_servicebus_queue.alerts.max_delivery_count)"
        in terraform("functions.tf")
    )
    assert notifier.DEFAULT_QUEUE_LABELS == (ALERTS_QUEUE, clients.DEFAULT_SESSION_START_QUEUE)


def test_req_030_ledger_container_is_the_one_the_store_addresses() -> None:
    """REQ-030, REQ-033: the database, the container and its partition key match the store.

    A container partitioned by another path would refuse every write of the
    ledger; items never expire unless the ledger gives one a time to live.
    """
    text = terraform("cosmos.tf")
    container = block(text, 'resource "azurerm_cosmosdb_sql_container" "incidents"')

    assert literal(block(text, "locals"), "ledger_database") == clients.DEFAULT_DATABASE
    assert literal(block(text, "locals"), "ledger_container") == clients.DEFAULT_CONTAINER
    assert f'partition_key_paths = ["/{cosmos.PARTITION_KEY}"]' in container
    assert re.search(r"^\s*default_ttl\s*=\s*-1\s*$", container, re.MULTILINE)


@pytest.mark.parametrize("app", FUNCTION_APPS)
def test_req_102_each_app_starts_from_the_settings_terraform_gives_it(
    app: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """REQ-102.1, REQ-030, REQ-034, REQ-140.2: an app's settings are enough, and hold no key (SD-1).

    With only the settings Terraform gives it, each app builds its component:
    no setting the code requires is missing. Every setting a trigger names is
    among them, and none is a key or a connection string.
    """
    settings = app_settings(app)
    for name in set(VALUES).union(*(app_settings(other) for other in FUNCTION_APPS)):
        monkeypatch.delenv(name, raising=False)
    for name in settings:
        monkeypatch.setenv(name, VALUES.get(name, "alerts"))
    created: list[Any] = []

    class Recorder:
        def __init__(self, *args: Any, **options: Any) -> None:
            created.append(self)

        def get_database_client(self, name: str) -> "Recorder":
            return self

        def get_container_client(self, name: str) -> "Recorder":
            return self

    monkeypatch.setattr(clients, "CosmosClient", Recorder)
    build = {
        "intake": intake_app.build_webhook,
        "pipeline": pipeline_app.build_pipeline,
        "starter": starter_app.build_starter,
        "notifier": notifier_app.build_endpoint,
        "labstop": build_lab_stop_run,
    }[app]

    assert build() is not None

    source = (APPS / app / "function_app.py").read_text(encoding="utf-8")
    assert set(re.findall(r"%([A-Z_]+)%", source)) <= settings
    connection = f"{runtime.SERVICE_BUS_CONNECTION}__fullyQualifiedNamespace"
    assert ("service_bus_queue_trigger" in source) == (connection in settings)
    assert not [
        name for name in settings if re.search(r"KEY$|SECRET$|PASSWORD|SAS|CONNECTIONSTRING", name)
    ]
    assert "AzureWebJobsStorage" not in settings, "identity-based storage, never the plain name"


def test_req_130_http_caps_and_routes_match_the_apps() -> None:
    """REQ-130.3, REQ-030.1: Terraform's concurrency caps and webhook URLs are the apps' own.

    Each HTTP app's cap in Terraform equals ``maxConcurrentRequests`` in its
    ``host.json``, and the URL each action group calls ends in the route the
    function declares.
    """
    apps = block(terraform("functions.tf"), "function_apps = {")
    monitoring = terraform("monitoring.tf")
    routes = {"intake": "alerts", "notifier": "notify"}

    for app, route in routes.items():
        host = json.loads((APPS / app / "host.json").read_text(encoding="utf-8"))
        http = host["extensions"]["http"]
        assert (
            int(literal(block(apps, f"{app} = {{"), "http_concurrency"))
            == (http["maxConcurrentRequests"])
        )
        assert f'route="{route}"' in (APPS / app / "function_app.py").read_text(encoding="utf-8")
        url = f'"https://${{module.function_app["{app}"].host_name}}/{http["routePrefix"]}/{route}"'
        assert url in monitoring
    for app in ("pipeline", "starter", "labstop"):
        assert literal_word(block(apps, f"{app} = {{"), "http_concurrency") == "null"


def test_req_140_dead_letter_alert_is_the_one_the_notifier_reads() -> None:
    """REQ-140.2: the alert the notifier takes queue counts from is the rule Terraform makes.

    The rule's name reaches the notifier as ``DEAD_LETTER_ALERT_RULE``, it
    watches the namespace's dead-letter count split by the dimension the
    notifier reads the queue's name from, and its notice names the replay tool
    that exists.
    """
    monitoring = terraform("monitoring.tf")
    rule = block(monitoring, 'resource "azurerm_monitor_metric_alert" "dead_letters_waiting"')

    assert "name                = local.dead_letter_alert_name" in rule
    assert "DEAD_LETTER_ALERT_RULE    = local.dead_letter_alert_name" in terraform("functions.tf")
    assert literal(rule, "metric_name") == "DeadletteredMessages"
    assert literal(block(rule, "dimension"), "name") == notifier.QUEUE_DIMENSION
    assert (REPO_ROOT / notifier.REPLAY_TOOL).is_file()


def test_req_030_secure_webhook_registrations_are_owned_by_the_one_who_applies() -> None:
    """REQ-030.1: each action group's secure webhook names a registration its creator owns.

    Azure Monitor refuses a secure webhook whose registration the caller does
    not own (``AadWebhookResourceNotOwnedByCaller``), so the first apply of the
    two action groups failed. Both receive their registration from
    ``azuread_application.webhook``, and that resource names you as its owner.
    """
    registration = block(terraform("entra.tf"), 'resource "azuread_application" "webhook"')
    monitoring = terraform("monitoring.tf")

    assert "owners = [var.operator_object_id]" in registration
    for group, receiver in (("lab_alerts", "webhook_receiver.key"), ("ops", '"notifier"')):
        webhook = block(monitoring, f'resource "azurerm_monitor_action_group" "{group}"')
        assert f"object_id      = azuread_application.webhook[{receiver}].object_id" in webhook


def test_function_apps_compare_azure_ids_without_letter_case() -> None:
    """A plan after an apply leaves the function apps and their action groups alone.

    Azure returns each app's serverFarmId with ``serverfarms`` in lower case,
    while the plan's ID, which the module sends, has ``serverFarms``. Without
    ``ignore_casing`` every plan updated all four apps and, through their host
    names, both action groups: 6 to change on 2026-12-08, the day after the
    first apply.
    """
    site = block(terraform("modules/function_app/main.tf"), 'resource "azapi_resource" "site"')

    assert "serverFarmId        = azurerm_service_plan.this.id" in site
    assert literal_word(site, "ignore_casing") == "true"
