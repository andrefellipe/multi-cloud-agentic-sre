"""The lab stop job's permanent resources, pinned to the code and the plan check (plan Step 27).

u3's ``infrastructure-specification.md`` and ``monitoring-design.md``: the permanent
root gains the job's function app and settings, its two containers, its four
control-plane roles and four data roles, the outputs the lab root reads, the alert
rules AR-1 to AR-4, and the notifier's second rule prefix (PR 7).

These tests read the Terraform as text, the way u1's wiring tests do
(``tests/u1/infra/terraform_text.py``), and compare it with what the code and
``tools/ci/check_plan.py`` hold: the settings the job reads, the containers and
partition keys it addresses, the event its alert reads, and the role lists CI
enforces. The notifier's part runs a log search alert through u1's own gate and
notifier. ``terraform validate`` and CI's plan run judge the rest.
"""

from __future__ import annotations

import json
import logging
import re
import textwrap
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import azure.functions as func
import httpx
import pytest
from opentelemetry.instrumentation.logging.handler import LoggingHandler
from opentelemetry.sdk._logs import LoggerProvider
from opentelemetry.sdk._logs.export import InMemoryLogRecordExporter, SimpleLogRecordProcessor

from agents.contracts.lab_operations import (
    APP_SETTING,
    JOB_SECTIONS,
    SCHEDULE_APP_SETTING,
    SETTINGS_FILE,
    JobSettings,
    LabOperations,
)
from agents.contracts.settings import ENV_PREFIX, SkeletonSettings
from agents.functions.labstop import function_app as labstop_app
from agents.functions.notifier import function_app as notifier_app
from agents.functions.runtime import Lazy
from agents.labstop import client as labstop_client
from agents.labstop.model import LAB_STATES, LEASE_ID, RunRecord
from agents.notifier.notifier import IGNORED, Notifier, NotifierSettings
from agents.secure_webhook import GateSettings, SecureWebhookGate
from agents.telemetry import LAB_STOP_RUN_MESSAGE, LOGGER_NAME, Telemetry
from tests.u1.fakes import tokens
from tests.u1.fakes.key_vault import TEST_WEBHOOK_URL, FakeKeyVault
from tests.u1.infra.terraform_text import (
    PERMANENT,
    REPO_ROOT,
    assigned,
    block,
    text,
    without_comments,
)
from tools.ci import check_plan

APP = 'module.function_app["labstop"]'
APP_NAME = f"${{{APP}.name}}"
"""How each query names the job's app: the module's site name, which is the app's
role name in its telemetry (``agents/functions/runtime.py``)."""

DEFINITION = "azurerm_role_definition"
DATA_DEFINITION = "azurerm_cosmosdb_sql_role_definition"
DATA_ASSIGNMENT = "azurerm_cosmosdb_sql_role_assignment"
CONTAINER = "azurerm_cosmosdb_sql_container"
RULE = "azurerm_monitor_scheduled_query_rules_alert_v2"
SUBSCRIPTION = "data.azurerm_subscription.current.id"
OPERATOR = check_plan.OPERATOR_PRINCIPAL

# The control-plane definitions' Azure names (infrastructure-specification.md).
DEFINITION_NAMES = {
    check_plan.GROUP_LIST_DEFINITION: "sre-lab-stop-group-list",
    check_plan.READER_DEFINITION: "sre-lab-stop-reader",
    check_plan.CLUSTER_DEFINITION: "sre-lab-stop-cluster",
    check_plan.HOST_DEFINITION: "sre-lab-stop-host",
}

# Each data role's Terraform name, by its Azure name.
DATA_DEFINITIONS = {
    "lab-lease-reader": "lab_lease_reader",
    "lab-run-writer": "lab_run_writer",
    "lab-lease-writer": "lab_lease_writer",
    "lab-run-reader": "lab_run_reader",
}

# u3's five data assignments: the Terraform name, and its principal.
DATA_ASSIGNMENTS = {
    "lab_stop_reads_lease": check_plan.JOB_PRINCIPAL,
    "lab_stop_writes_runs": check_plan.JOB_PRINCIPAL,
    "lab_stop_reads_ledger": check_plan.JOB_PRINCIPAL,
    "operator_writes_lease": OPERATOR,
    "operator_reads_runs": OPERATOR,
}

# What azurerm 5.15.0 accepts for a log search alert rule
# (internal/services/monitor/resources/monitor_scheduled_query_rules_alert_v2/r_schema.go).
HOURS = {f"PT{hours}H" for hours in range(1, 7)}
FREQUENCIES = {"PT1M", "PT5M", "PT10M", "PT15M", "PT30M", "PT45M"} | HOURS | {"P1D"}
WINDOWS = FREQUENCIES | {"P2D"}
MUTES = {"PT5M", "PT10M", "PT15M", "PT30M", "PT45M"} | HOURS | {"P1D", "P2D"}
NOT_IN_A_RULE_NAME = set("*<>%{}&:\\?/#|")
"""What Azure refuses in a ``scheduledQueryRules`` name (Microsoft's resource name rules)."""


@dataclass(frozen=True)
class Rule:
    """One of the four rules, as ``monitoring-design.md`` gives it."""

    alert: str
    name: str
    severity: int
    window: str
    frequency: str
    resolves_itself: bool
    mute: str | None
    """The mute's expression in Terraform, or None for a rule that resolves itself."""


RULES = {
    "lab_stop_failed": Rule("AR-1", "Lab stop job failed", 2, "PT1H", "PT15M", True, None),
    "lab_stop_not_running": Rule("AR-2", "Lab stop job not running", 1, "P1D", "PT30M", True, None),
    # The design's name has a colon, which Azure refuses in this resource's name.
    "lab_notices_held_back": Rule(
        "AR-3", "Lab notices held back - daily cap reached", 2, "PT30M", "PT15M", False, '"P1D"'
    ),
    "lab_left_stopped": Rule(
        "AR-4", "Lab left stopped", 3, "PT2H", "PT1H", False, "local.lab_reminder_mute"
    ),
}

# The queries of monitoring-design.md, with the app's name as Terraform writes it in.
AR_1_QUERY = f"""\
AppRequests
| where AppRoleName =~ "{APP_NAME}"
| where Success == false
"""
AR_2_QUERY = f"""\
let capEvents = toscalar(_LogOperation
    | where TimeGenerated > ago(24h)
    | where Category =~ "Ingestion" and Detail contains "OverQuota"
    | count);
AppRequests
| where TimeGenerated > ago(2h)
| where AppRoleName =~ "{APP_NAME}"
| summarize runs = count()
| where runs == 0 and capEvents == 0
"""
AR_3_QUERY = """\
_LogOperation
| where Category =~ "Ingestion"
| where Detail contains "OverQuota"
"""

NOW = datetime(2026, 12, 28, 12, 5, tzinfo=UTC)
SUBSCRIPTION_ID = "00000000-0000-0000-0000-000000000000"
GROUP_ID = f"/subscriptions/{SUBSCRIPTION_ID}/resourceGroups/rg-sre-lab"
WORKSPACE_ID = f"{GROUP_ID}/providers/Microsoft.OperationalInsights/workspaces/log-sre-lab"
HEREDOC = re.compile(r"^\s*query\s*=\s*<<-KQL\n(.*?)^\s*KQL$", re.MULTILINE | re.DOTALL)
GUID = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")


# --- Reading the root -----------------------------------------------------------------


def root_source() -> str:
    """Every ``.tf`` file of the permanent root, its modules left out, without comment lines."""
    return "\n".join(without_comments(text(path)) for path in sorted(PERMANENT.glob("*.tf")))


def source(name: str) -> str:
    return without_comments(text(PERMANENT / name))


def resource(kind: str, name: str) -> str:
    return block(root_source(), f'resource "{kind}" "{name}"')


def resource_names(kind: str) -> set[str]:
    return set(re.findall(rf'^resource "{kind}" "(\w+)"', root_source(), re.MULTILINE))


def listed(body: str, name: str) -> list[str]:
    """The string literals of the list assigned to ``name`` in a block's body."""
    found = re.search(rf"^\s*{name}\s*=\s*\[(.*?)\]", body, re.MULTILINE | re.DOTALL)
    assert found is not None, f"{name} is not assigned a list"
    return re.findall(r'"([^"]*)"', found.group(1))


def data_actions(definition: str) -> list[str]:
    """A data role's actions, u1's ``concat`` with ``local.ledger_read_actions`` included."""
    permissions = block(definition, "permissions {")
    if "local.ledger_read_actions" not in permissions:
        return listed(permissions, "data_actions")
    shared = listed(block(source("cosmos.tf"), "locals {"), "ledger_read_actions")
    return shared + re.findall(r'"([^"]*)"', permissions)


def name_of(body: str) -> str:
    found = re.fullmatch(r'"([^"]*)"', assigned(body, "name"))
    assert found is not None, "the name is not a quoted literal"
    return found.group(1)


CONTAINER_SCOPE = re.compile(
    r'"\$\{azurerm_cosmosdb_account\.ledger\.id\}/dbs/\$\{azurerm_cosmosdb_sql_database\.sre\.name\}'
    r'/colls/\$\{azurerm_cosmosdb_sql_container\.(\w+)\.name\}"'
)
"""A data role's scope of one container, as u1's ledger roles write it."""


def container_of(scope: str) -> str:
    """The Azure name of the one container a scope names, through the container's resource."""
    found = CONTAINER_SCOPE.fullmatch(scope)
    assert found is not None, f"{scope} is not one container's scope"
    name = assigned(resource(CONTAINER, found.group(1)), "name")
    if name.startswith("local."):
        name = assigned(block(source("cosmos.tf"), "locals {"), name.removeprefix("local."))
    literal = re.fullmatch(r'"([^"]*)"', name)
    assert literal is not None, f"the container of {scope} has no literal name"
    return literal.group(1)


def resources() -> Iterator[tuple[str, str, str]]:
    """Each resource of the root: its type, its name and its body."""
    root = root_source()
    for kind, name in re.findall(r'^resource "(\w+)" "(\w+)"', root, re.MULTILINE):
        yield kind, name, block(root, f'resource "{kind}" "{name}"')


def query(rule: str) -> str:
    """A rule's query, as the ``<<-KQL`` heredoc gives it to Azure."""
    found = HEREDOC.search(resource(RULE, rule))
    assert found is not None, f"{rule} has no KQL heredoc"
    return textwrap.dedent(found.group(1))


def labstop_entry() -> str:
    return block(block(source("functions.tf"), "function_apps = {"), "labstop = {")


def labstop_settings() -> dict[str, str]:
    """The job's own app settings: each name and its expression."""
    body = block(labstop_entry(), "settings = {")
    return dict(re.findall(r"^\s*([A-Z][A-Z0-9_]*)\s*=\s*(.+?)\s*$", body, re.MULTILINE))


def module_settings() -> set[str]:
    module = without_comments(text(PERMANENT / "modules" / "function_app" / "main.tf"))
    return set(re.findall(r"^\s*([A-Za-z_]\w*)\s*=", block(module, "base_settings = {"), re.M))


def settings_data() -> dict[str, Any]:
    data: dict[str, Any] = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
    return data


# --- The control-plane roles ----------------------------------------------------------


@pytest.mark.parametrize("address", sorted(check_plan.JOB_DEFINITIONS))
def test_req_152_each_control_plane_role_grants_exactly_its_list(address: str) -> None:
    """REQ-152.3: each of the job's four definitions holds the actions CI's rule holds.

    One permissions block of plain actions, no ``not_actions`` and no data action,
    assignable at the subscription alone, with the specification's Azure name.
    """
    kind, name = address.split(".")
    definition = resource(kind, name)
    permissions = block(definition, "permissions {")

    assert kind == DEFINITION
    assert name_of(definition) == DEFINITION_NAMES[address]
    assert set(listed(permissions, "actions")) == set(check_plan.JOB_DEFINITIONS[address])
    assert len(listed(permissions, "actions")) == len(check_plan.JOB_DEFINITIONS[address])
    assert re.findall(r"^\s*(\w+)\s*=", permissions, re.MULTILINE) == ["actions"]
    assert definition.count("permissions {") == 1
    assert assigned(definition, "scope") == SUBSCRIPTION
    assert assigned(definition, "assignable_scopes") == f"[{SUBSCRIPTION}]"
    assert "*" not in "".join(listed(permissions, "actions"))


def test_req_152_the_group_list_is_the_jobs_one_assignment_at_the_subscription() -> None:
    """REQ-152.3, REQ-102.1: the job's rights in this root are its listed ones, and no other.

    The group list is assigned at the subscription with the references role-scope's
    second exception names. Beyond it, the job's identity appears only in its three
    data assignments, the output the lab root reads, and the telemetry role every
    app gets; the module's host roles are its own storage's.
    """
    assignment = resource("azurerm_role_assignment", "lab_stop_lists_groups")
    right = check_plan.JOB_RIGHTS[check_plan.GROUP_LIST_ASSIGNMENT]
    root = root_source()

    assert (right.principal, right.scope) == ((check_plan.JOB_PRINCIPAL,), (SUBSCRIPTION,))
    assert assigned(assignment, "scope") == SUBSCRIPTION
    assert assigned(assignment, "role_definition_id") == right.role
    assert assigned(assignment, "principal_id") == check_plan.JOB_PRINCIPAL
    assert assigned(assignment, "principal_type") == f'"{check_plan.SERVICE_PRINCIPAL}"'
    assert set(check_plan.STOP_JOB_EXCEPTION) & {
        f"azurerm_role_assignment.{name}" for name in resource_names("azurerm_role_assignment")
    } == {check_plan.GROUP_LIST_ASSIGNMENT}
    holders = {(kind, name) for kind, name, body in resources() if check_plan.JOB_PRINCIPAL in body}
    assert holders == {
        ("azurerm_role_assignment", "lab_stop_lists_groups"),
        *(
            (DATA_ASSIGNMENT, name)
            for name, principal in DATA_ASSIGNMENTS.items()
            if principal == check_plan.JOB_PRINCIPAL
        ),
    }
    assert root.count(check_plan.JOB_PRINCIPAL) == len(holders) + 1, "and the output"
    every_app = {
        (kind, name)
        for kind, name, body in resources()
        if "module.function_app[each.key].principal_id" in body
    }
    assert every_app == {("azurerm_role_assignment", "function_publishes_telemetry")}
    telemetry = resource("azurerm_role_assignment", "function_publishes_telemetry")
    assert assigned(telemetry, "for_each") == "toset(keys(local.function_apps))"


# --- The data roles -------------------------------------------------------------------


@pytest.mark.parametrize("azure_name", sorted(DATA_DEFINITIONS))
def test_req_131_each_data_role_grants_its_list_on_its_one_container(azure_name: str) -> None:
    """REQ-152.3, REQ-131.8: each data role holds CI's list and is assignable on its container.

    ``lab-run-writer`` and ``lab-run-reader`` hold ``readChangeFeed`` beside
    ``executeQuery``, as CI's list does; no role grants upsert, delete or a wildcard.
    """
    container, actions = check_plan.DATA_DEFINITIONS[azure_name]
    definition = resource(DATA_DEFINITION, DATA_DEFINITIONS[azure_name])
    granted = data_actions(definition)
    scopes = re.fullmatch(r"\[(.+)\]", assigned(definition, "assignable_scopes"))

    assert name_of(definition) == azure_name
    assert assigned(definition, "type") == '"CustomRole"'
    assert set(granted) == set(actions)
    assert len(granted) == len(actions)
    assert not [action for action in granted if re.search(r"\*|upsert|delete", action)]
    assert scopes is not None
    assert container_of(scopes.group(1)) == container


def test_req_131_only_you_hold_a_data_role_that_writes_the_lease() -> None:
    """REQ-131.8, REQ-152.3, REQ-152.4: the five data assignments are the specification's.

    The job holds the lease reader, the run writer and u1's ledger reader, each on its
    own container, which are CI's three; you hold the lease writer and the run reader.
    Each scope is its role's one container. No other identity, and so not the coding
    agent's, holds a role that may write the lease.
    """
    job_roles: set[tuple[str, str]] = set()
    writers_on_lease: list[str] = []
    for name, principal in DATA_ASSIGNMENTS.items():
        assignment = resource(DATA_ASSIGNMENT, name)
        role = re.fullmatch(
            rf"{DATA_DEFINITION}\.(\w+)\.id", assigned(assignment, "role_definition_id")
        )
        assert role is not None, name
        definition = resource(DATA_DEFINITION, role.group(1))
        container = container_of(assigned(assignment, "scope"))
        assert assigned(assignment, "principal_id") == principal
        assert assigned(definition, "assignable_scopes") == f"[{assigned(assignment, 'scope')}]"
        actions = {action.lower() for action in data_actions(definition)}
        if container == check_plan.LEASE_CONTAINER and not actions <= check_plan.READ_DATA_ACTIONS:
            writers_on_lease.append(principal)
        if principal == check_plan.JOB_PRINCIPAL:
            job_roles.add((name_of(definition), container))

    assert job_roles == check_plan.JOB_DATA_ROLES
    assert writers_on_lease == [OPERATOR]
    for name in resource_names(DATA_ASSIGNMENT):
        assert "coding_agent" not in resource(DATA_ASSIGNMENT, name)
    others = {
        container_of(assigned(resource(DATA_ASSIGNMENT, name), "scope"))
        for name in resource_names(DATA_ASSIGNMENT) - set(DATA_ASSIGNMENTS)
    }
    assert others == {check_plan.LEDGER_CONTAINER}, "u1's assignments stay on the ledger"


def test_req_131_the_containers_are_the_ones_the_job_addresses() -> None:
    """REQ-131.17, REQ-131.8: names, partition keys and expiry match the job and the settings.

    The lease is read by its ID as its own partition key, so its key is ``/id``, and it
    never expires. A run record's partition is its ``day``, and its expiry is the
    settings file's ``records.expiry_days``, 90 days.
    """
    lease = resource(CONTAINER, "lab_lease")
    runs = resource(CONTAINER, "lab_stop_runs")
    client = text(REPO_ROOT / "agents" / "labstop" / "client.py")
    day = RunRecord.model_fields["day"].alias or "day"
    operations = LabOperations.from_file(SETTINGS_FILE)

    assert name_of(lease) == labstop_client.DEFAULT_LEASE == check_plan.LEASE_CONTAINER
    assert name_of(runs) == labstop_client.DEFAULT_RUNS == check_plan.RUNS_CONTAINER
    assert assigned(lease, "partition_key_paths") == '["/id"]'
    assert "read_item(LEASE_ID, partition_key=LEASE_ID)" in client
    assert LEASE_ID == "lab"
    assert assigned(runs, "partition_key_paths") == f'["/{day}"]'
    assert RunRecord.names(NOW)["day"] == "2026-12-28"
    for container in (lease, runs):
        assert assigned(container, "partition_key_kind") == '"Hash"'
        assert assigned(container, "database_name") == "azurerm_cosmosdb_sql_database.sre.name"
        assert "throughput" not in container
    assert "default_ttl" not in lease
    assert assigned(runs, "default_ttl") == "local.lab_operations.records.expiry_days * 86400"
    assert settings_data()["records"]["expiry_days"] * 86400 == operations.records.ttl_seconds
    assert operations.records.ttl_seconds == 7_776_000


# --- The app and its settings ---------------------------------------------------------


def test_req_131_the_job_gets_every_setting_its_code_reads() -> None:
    """REQ-131.6, REQ-152.2, REQ-131.4: each setting the job reads, from one source, no key.

    The schedule and ``LAB_SETTINGS`` come from the settings file; the subscription
    from the client configuration, so it is never in Git; the ledger's settings are
    the pipeline's own; the containers are the new resources. The stale-session
    limit is set for no app, so the job and u1's apps share u1's default.
    """
    settings = labstop_settings()
    names = set(settings) | module_settings()
    code = text(REPO_ROOT / "agents" / "labstop" / "client.py")
    read = set(re.findall(r'require_setting\(environ, "([A-Z_]+)"\)', code))
    read |= set(re.findall(r'container\("([A-Z_]+)",', code))
    read |= set(re.findall(r'environ\.get\("([A-Z_]+)"', code))
    pipeline = block(block(source("functions.tf"), "function_apps = {"), "pipeline = {")
    stale = f"{ENV_PREFIX}{'stale_session_minutes'.upper()}"

    assert read == {
        "AZURE_SUBSCRIPTION_ID",
        "COSMOS_ENDPOINT",
        "COSMOS_DATABASE",
        "COSMOS_CONTAINER",
        "LAB_LEASE_CONTAINER",
        "LAB_RUNS_CONTAINER",
    }
    assert read | {APP_SETTING, SCHEDULE_APP_SETTING, "AZURE_CLIENT_ID"} <= names
    assert labstop_app.SCHEDULE.removeprefix("%").removesuffix("%") == SCHEDULE_APP_SETTING
    assert settings[SCHEDULE_APP_SETTING] == "local.lab_operations.job.schedule"
    assert settings["AZURE_SUBSCRIPTION_ID"] == "data.azurerm_client_config.current.subscription_id"
    for name in ("COSMOS_ENDPOINT", "COSMOS_DATABASE", "COSMOS_CONTAINER"):
        assert settings[name] == assigned(pipeline, name)
    assert settings["LAB_LEASE_CONTAINER"] == f"{CONTAINER}.lab_lease.name"
    assert settings["LAB_RUNS_CONTAINER"] == f"{CONTAINER}.lab_stop_runs.name"
    keys = re.compile(r"KEY$|SECRET|PASSWORD|SAS|CONNECTIONSTRING")
    assert not [name for name in names if keys.search(name)]
    assert stale not in root_source()
    assert stale not in text(PERMANENT / "modules" / "function_app" / "main.tf")
    assert SkeletonSettings.from_environ({}).stale_session_minutes == 15


def test_req_131_lab_settings_is_the_value_the_job_reads() -> None:
    """REQ-131.6, REQ-131.3: ``LAB_SETTINGS`` is the file's lab, mark and job, as the job reads.

    Terraform's ``jsonencode`` writes compact JSON with sorted keys and escapes only
    ``<``, ``>``, ``&``, U+2028 and U+2029, none of which the sections hold, so its
    value is the model's ``to_app_setting``, which ``JobSettings.from_environ`` takes.
    """
    expression = labstop_settings()[APP_SETTING]
    encoded = re.fullmatch(r"jsonencode\(\{ (.+) \}\)", expression)
    main = source("main.tf")
    data = settings_data()

    assert encoded is not None, expression
    pairs = dict(re.findall(r"(\w+) = local\.lab_operations\.(\w+)", encoded.group(1)))
    assert encoded.group(1).count("=") == len(pairs)
    assert pairs == {section: section for section in JOB_SECTIONS}
    assert (
        assigned(block(main, "locals {"), "lab_operations")
        == 'jsondecode(file("${path.module}/../lab-operations.json"))'
    )
    assert (PERMANENT / ".." / "lab-operations.json").resolve() == SETTINGS_FILE.resolve()
    sections = {section: data[section] for section in JOB_SECTIONS}
    raw = json.dumps(sections, ensure_ascii=False)
    assert not re.search("[<>&\u2028\u2029]", raw)
    assert raw.isascii()

    def numbers(value: Any) -> Iterator[Any]:
        if isinstance(value, dict | list):
            for item in value.values() if isinstance(value, dict) else value:
                yield from numbers(item)
        elif isinstance(value, int | float) and not isinstance(value, bool):
            yield value

    floats = [number for number in numbers(sections) if not isinstance(number, int)]
    assert floats == [], "jsonencode writes 1.0 as 1, json.dumps as 1.0"
    value = json.dumps(sections, separators=(",", ":"), sort_keys=True)
    expected = LabOperations.from_file(SETTINGS_FILE).job_settings()
    assert value == expected.to_app_setting()
    assert JobSettings.from_environ({APP_SETTING: value}) == expected


def test_req_131_the_job_runs_on_one_instance_with_its_own_tags() -> None:
    """REQ-131.7: one instance at most, no HTTP cap, no queue trigger, and the u3 tag.

    The module caps every app at one instance with none kept ready, which Flex
    Consumption accepts (its lowest maximum is 1), so two runs never overlap. The
    module call merges an entry's tags over u1's map; only the job's entry has any.
    """
    entry = labstop_entry()
    module = without_comments(text(PERMANENT / "modules" / "function_app" / "main.tf"))
    scale = block(module, "scale = {")
    call = block(source("functions.tf"), 'module "function_app"')
    apps = block(source("functions.tf"), "function_apps = {")

    assert assigned(scale, "maximumInstanceCount") == "1"
    assert assigned(scale, "alwaysReady") == "[]"
    assert assigned(entry, "http_concurrency") == "null"
    assert assigned(entry, "service_bus_trigger") == "false"
    assert assigned(entry, "tags") == '{ unit = "u3" }'
    assert assigned(call, "tags") == "merge(local.tags, try(each.value.tags, {}))"
    assert len(re.findall(r"^\s*tags\s*=", apps, re.MULTILINE)) == 1
    assert '"teardown-policy" = "keep"' in source("providers.tf")


# --- The outputs ----------------------------------------------------------------------


@pytest.mark.parametrize("output", sorted(check_plan.JOB_OUTPUTS))
def test_req_152_each_output_is_the_expression_the_lab_root_reads(output: str) -> None:
    """REQ-152.3, REQ-103.5: each ``lab_stop_*`` output is CI's expression, and sensitive.

    An object ID and role definition IDs that hold the subscription's ID: an apply
    does not print them.
    """
    body = block(source("outputs.tf"), f'output "{output}"')

    assert assigned(body, "value") == check_plan.JOB_OUTPUTS[output]
    assert assigned(body, "sensitive") == "true"


# --- The alert rules ------------------------------------------------------------------


@pytest.mark.parametrize("rule", sorted(RULES))
def test_req_131_each_rule_is_the_designs_and_notifies_ag_ops(rule: str) -> None:
    """REQ-131.15, REQ-131.16, REQ-130.5: window, cadence, severity and mute, as designed.

    Each rule reads ``log-sre-lab``, fires when its query returns a row, notifies
    ``ag-ops`` and carries u1's tags with ``unit = u3``. A mute sits only on a rule
    that does not resolve itself, in a form the provider takes (``P1D`` for the
    design's ``PT24H``). The name is one Azure takes and is not the dead-letter rule's,
    which the notifier would send to Slack. No rule has an identity or dimensions.
    """
    expected = RULES[rule]
    body = resource(RULE, rule)
    criteria = block(body, "criteria {")
    periods = block(criteria, "failing_periods {")
    dead_letters = assigned(block(source("monitoring.tf"), "locals {"), "dead_letter_alert_name")

    assert name_of(body) == expected.name
    assert not set(expected.name) & NOT_IN_A_RULE_NAME
    assert not expected.name.endswith((" ", "."))
    assert len(expected.name) <= 260
    assert f'"{expected.name}"' != dead_letters == '"Dead letters waiting"'
    assert assigned(body, "resource_group_name") == "azurerm_resource_group.permanent.name"
    assert assigned(body, "location") == "local.location"
    assert assigned(body, "scopes") == "[azurerm_log_analytics_workspace.lab.id]"
    assert assigned(body, "severity") == str(expected.severity)
    assert assigned(body, "enabled") == "true"
    assert assigned(body, "window_duration") == f'"{expected.window}"'
    assert assigned(body, "evaluation_frequency") == f'"{expected.frequency}"'
    assert expected.window in WINDOWS
    assert expected.frequency in FREQUENCIES
    assert assigned(body, "auto_mitigation_enabled") == str(expected.resolves_itself).lower()
    if expected.mute is None:
        assert "mute_actions_after_alert_duration" not in body
    else:
        assert assigned(body, "mute_actions_after_alert_duration") == expected.mute
    assert assigned(criteria, "time_aggregation_method") == '"Count"'
    assert assigned(criteria, "operator") == '"GreaterThan"'
    assert assigned(criteria, "threshold") == "0"
    assert assigned(periods, "minimum_failing_periods_to_trigger_alert") == "1"
    assert assigned(periods, "number_of_evaluation_periods") == "1"
    assert assigned(block(body, "action {"), "action_groups") == (
        "[azurerm_monitor_action_group.ops.id]"
    )
    assert assigned(body, "tags") == 'merge(local.tags, { unit = "u3" })'
    for absent in ("identity", "dimension", "display_name"):
        assert not re.search(rf"^\s*{absent}\b", body, re.MULTILINE)
    assert not GUID.search(body)
    assert "@" not in body
    assert "/subscriptions/" not in body


def test_req_131_the_rules_are_the_four_of_the_design() -> None:
    """REQ-131.15, REQ-131.16, REQ-130.5: the root holds these four log search rules, no other."""
    assert resource_names(RULE) == set(RULES)
    assert {rule.alert for rule in RULES.values()} == {"AR-1", "AR-2", "AR-3", "AR-4"}


def test_req_131_ar1_to_ar3_read_the_invocations_and_the_cap() -> None:
    """REQ-131.15, REQ-131.16: AR-1 to AR-3 run the design's queries on the job's own app.

    The app's name is the module's site name, which the app gives its telemetry as
    its role name, so ``AppRoleName`` matches the Functions host's invocation records.
    """
    outputs = without_comments(text(PERMANENT / "modules" / "function_app" / "outputs.tf"))
    runtime = text(REPO_ROOT / "agents" / "functions" / "runtime.py")

    assert query("lab_stop_failed") == AR_1_QUERY
    assert query("lab_stop_not_running") == AR_2_QUERY
    assert query("lab_notices_held_back") == AR_3_QUERY
    assert assigned(block(outputs, 'output "name"'), "value") == "azapi_resource.site.name"
    assert "configure_export(environ, service_name=site_name or None)" in runtime


@pytest.fixture
def exported_logs() -> Iterator[InMemoryLogRecordExporter]:
    """A real logger provider on the ``sre`` logger, exporting in memory, removed afterwards."""
    exporter = InMemoryLogRecordExporter()  # type: ignore[no-untyped-call]  # SDK leaves it bare
    provider = LoggerProvider()
    provider.add_log_record_processor(SimpleLogRecordProcessor(exporter))
    handler = LoggingHandler(logger_provider=provider)
    logging.getLogger(LOGGER_NAME).addHandler(handler)
    yield exporter
    logging.getLogger(LOGGER_NAME).removeHandler(handler)


def test_req_130_ar4_reads_the_jobs_own_event(
    exported_logs: InMemoryLogRecordExporter,
) -> None:
    """REQ-130.5, REQ-131.14: AR-4's message and attributes are those the job's event carries.

    A stopped run's event, as ``Telemetry.lab_stop_run`` exports it, carries the
    message AR-4 filters on and both attributes it reads; ``stopped`` is one of the
    lab's states, and the threshold is the settings file's.
    """
    Telemetry(labstop_app.COMPONENT).lab_stop_run(
        decision="already-stopped",
        trigger="hourly",
        duration_seconds=4.5,
        stopped_count=0,
        still_billing_count=3,
        nightly_due=False,
        stale_in_progress_mark=False,
        lab_state="stopped",
        hours_stopped=49.25,
    )
    (exported,) = exported_logs.get_finished_logs()
    event = exported.log_record
    attributes = dict(event.attributes or {})
    ar4 = query("lab_left_stopped")
    message = re.search(r'and Message == "([^"]*)"', ar4)
    read = re.findall(r"Properties\.(\w+)", ar4)
    state = re.search(r'tostring\(Properties\.labState\) == "([^"]*)"', ar4)

    assert message is not None
    assert message.group(1) == LAB_STOP_RUN_MESSAGE == event.body
    assert read == ["labState", "hoursStopped"]
    assert set(read) <= set(attributes)
    assert state is not None
    assert state.group(1) == attributes["labState"] == "stopped"
    assert state.group(1) in LAB_STATES
    assert ar4 == (
        "AppTraces\n"
        "| where TimeGenerated > ago(2h)\n"
        f'| where AppRoleName =~ "{APP_NAME}" and Message == "{LAB_STOP_RUN_MESSAGE}"\n'
        "| top 1 by TimeGenerated desc\n"
        '| where tostring(Properties.labState) == "stopped"\n'
        "| where todouble(Properties.hoursStopped) >= "
        "${local.lab_operations.notices.stopped_after_hours}\n"
    )


def test_req_130_ar4_names_the_daily_cost_and_the_teardown_command() -> None:
    """REQ-130.5: the reminder's fixed text: 48 hours, the stopped lab's cost, the teardown.

    The cost is the settings file's range, written as an estimate in US dollars, and
    the threshold and repeat are the file's ``notices``.
    """
    body = resource(RULE, "lab_left_stopped")
    alerts = source("lab_stop_alerts.tf")
    description = assigned(body, "description")
    cost = block(alerts, "locals {")
    costs = settings_data()["costs"]["stopped_lab_daily_usd"]

    assert "${local.lab_operations.notices.stopped_after_hours} hours or more" in description
    assert "about ${local.lab_stopped_daily_cost} a day" in description
    assert "an estimate in US dollars" in description
    assert "python3 tools/lab/labctl.py teardown" in description
    assert "every ${local.lab_operations.notices.repeat_every_hours} hours" in description
    assert '"US$%.2f to US$%.2f"' in cost
    assert "local.lab_operations.costs.stopped_lab_daily_usd.low," in cost
    assert "local.lab_operations.costs.stopped_lab_daily_usd.high," in cost
    # Terraform's %.2f, as Python's format spec writes it.
    assert f"US${costs['low']:.2f} to US${costs['high']:.2f}" == "US$4.00 to US$5.50"


def reminder_mute(hours: int) -> str:
    """What ``local.lab_reminder_mute`` gives for ``notices.repeat_every_hours``."""
    return f"P{hours // 24}D" if hours % 24 == 0 else f"PT{hours}H"


@pytest.mark.parametrize(("hours", "mute"), [(24, "P1D"), (48, "P2D"), (6, "PT6H"), (1, "PT1H")])
def test_req_130_the_reminder_repeats_every_24_hours_in_a_form_azure_takes(
    hours: int, mute: str
) -> None:
    """REQ-130.5: AR-4's mute is the file's repeat, in the provider's form.

    The settings file's 24 hours is ``P1D``; the precondition lets through exactly the
    repeats whose mute the provider takes, so 12 or 72 hours fail at plan with a line
    that names the file.
    """
    alerts = source("lab_stop_alerts.tf")
    hours_allowed = re.search(r"contains\(\[([0-9, ]+)\], local\.lab_operations\.notices", alerts)

    assert (
        "local.lab_operations.notices.repeat_every_hours % 24 == 0\n"
        '    ? "P${local.lab_operations.notices.repeat_every_hours / 24}D"\n'
        '    : "PT${local.lab_operations.notices.repeat_every_hours}H"'
    ) in alerts
    assert reminder_mute(hours) == mute
    assert reminder_mute(settings_data()["notices"]["repeat_every_hours"]) == "P1D"
    assert hours_allowed is not None
    allowed = {int(value) for value in hours_allowed.group(1).split(",")}
    assert allowed == {value for value in range(1, 24 * 3) if reminder_mute(value) in MUTES}
    assert {12, 72}.isdisjoint(allowed)


# --- The notifier ---------------------------------------------------------------------


def notifier_prefixes() -> str:
    """The notifier's ``ALERT_RULE_ID_PREFIXES``, with a made-up group ID for the group's."""
    functions = source("functions.tf")
    notifier = block(block(functions, "function_apps = {"), "notifier = {")
    joined = re.fullmatch(r'join\(",", \[(.+)\]\)', assigned(notifier, "ALERT_RULE_ID_PREFIXES"))
    assert joined is not None
    prefixes = []
    for local in joined.group(1).split(", "):
        value = assigned(block(functions, "locals {"), local.removeprefix("local."))
        group = "${azurerm_resource_group.permanent.id}"
        prefixes.append(value.strip('"').replace(group, GROUP_ID))
    return ",".join(prefixes)


def test_req_131_the_notifier_takes_metric_and_log_search_rules_of_the_group() -> None:
    """REQ-131.15: the notifier's prefixes are the group's metric alerts and log search rules.

    The four rules are log search rules of that group, so the second prefix covers
    them; the intake's prefix is unchanged.
    """
    functions = source("functions.tf")
    group = "${azurerm_resource_group.permanent.id}/providers/"

    assert notifier_prefixes() == (
        f"{GROUP_ID}/providers/Microsoft.Insights/metricAlerts/,"
        f"{GROUP_ID}/providers/Microsoft.Insights/scheduledQueryRules/"
    )
    assert assigned(block(functions, "locals {"), "intake_rule_id_prefix") == (
        f'"{group}Microsoft.AlertsManagement/prometheusRuleGroups/"'
    )
    for rule in RULES:
        assert assigned(resource(RULE, rule), "resource_group_name") == (
            "azurerm_resource_group.permanent.name"
        )


def log_alert(rule: str, rule_id: str | None, condition: str = "Fired") -> bytes:
    """A log search alert's notification in the common alert schema (Log Alerts V2)."""
    alerts = f"/subscriptions/{SUBSCRIPTION_ID}/providers/Microsoft.AlertsManagement/alerts"
    essentials: dict[str, Any] = {
        "alertId": f"{alerts}/a1",
        "alertRule": rule,
        "severity": "Sev2",
        "signalType": "Log",
        "monitorCondition": condition,
        "monitoringService": "Log Alerts V2",
        "alertTargetIDs": [WORKSPACE_ID.lower()],
        "configurationItems": [WORKSPACE_ID.lower()],
        "originAlertId": "o1",
        "firedDateTime": "2026-12-28T12:05:00.000Z",
        "description": "Fixed text.",
        "essentialsVersion": "1.0",
        "alertContextVersion": "1.0",
    }
    if rule_id is not None:
        essentials["alertRuleID"] = rule_id
    context = {
        "properties": {},
        "conditionType": "LogQueryCriteria",
        "condition": {
            "windowSize": "PT1H",
            "allOf": [
                {
                    "searchQuery": "AppRequests",
                    "metricMeasureColumn": None,
                    "targetResourceTypes": "['Microsoft.OperationalInsights/workspaces']",
                    "operator": "GreaterThan",
                    "threshold": "0",
                    "timeAggregation": "Count",
                    "dimensions": [],
                    "metricValue": 1.0,
                    "failingPeriods": {
                        "numberOfEvaluationPeriods": 1,
                        "minFailingPeriodsToAlert": 1,
                    },
                }
            ],
            "windowStartTime": "2026-12-28T11:05:00Z",
            "windowEndTime": "2026-12-28T12:05:00Z",
        },
    }
    document = {
        "schemaId": "azureMonitorCommonAlertSchema",
        "data": {"essentials": essentials, "alertContext": context, "customProperties": None},
    }
    return json.dumps(document).encode()


def notify(body: bytes) -> tuple[int, str]:
    request = func.HttpRequest(
        "POST",
        "https://app.invalid/api/notify",
        headers={"Authorization": tokens.bearer(NOW)},
        body=body,
    )
    response = notifier_app.notify(request)
    return response.status_code, json.loads(response.get_body())["outcome"]


def test_req_131_the_notifier_admits_a_lab_stop_notice_and_drops_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """REQ-131.15, REQ-131.16, REQ-130.5: u1's notifier, as it stands, admits and drops them.

    With the two prefixes Terraform gives it, a fired or resolved notice of each rule,
    with its ID in Azure's casing or in lower case, or with no ID, is admitted and
    answered 200 ``ignored``: no secret is read, nothing goes to Slack, and the
    email still comes from the action group. A rule of another group is refused 403.
    """
    posts: list[httpx.Request] = []

    def slack(request: httpx.Request) -> httpx.Response:
        posts.append(request)
        return httpx.Response(200)

    vault = FakeKeyVault({"slack-webhook-url": TEST_WEBHOOK_URL})
    settings = GateSettings.from_environ(
        {
            "ENTRA_TENANT_ID": tokens.TENANT_ID,
            "WEBHOOK_AUDIENCE": tokens.AUDIENCE,
            "ALERT_RULE_ID_PREFIXES": notifier_prefixes(),
        }
    )
    gate = SecureWebhookGate(
        settings, tokens.StaticKeys(), telemetry=Telemetry("notifier"), clock=lambda: NOW
    )
    notifier = Notifier(
        NotifierSettings(dead_letter_alert_rule="Dead letters waiting"),
        secrets=vault,
        http=httpx.Client(transport=httpx.MockTransport(slack)),
        clock=lambda: NOW,
        sleep=lambda seconds: None,
    )
    built = notifier_app.NotifierEndpoint(gate, notifier)
    monkeypatch.setattr(notifier_app, "endpoint", Lazy(lambda: built, "notifier"))
    rules = f"{GROUP_ID}/providers/Microsoft.Insights/scheduledQueryRules"

    answers = []
    for rule in RULES.values():
        rule_id = f"{rules}/{rule.name}"
        answers += [
            notify(log_alert(rule.name, rule_id)),
            notify(log_alert(rule.name, rule_id.lower())),
            notify(log_alert(rule.name, rule_id, condition="Resolved")),
            notify(log_alert(rule.name, None)),
        ]
    other_group = rules.replace("rg-sre-lab", "rg-other")
    refused = notify(log_alert("Lab stop job failed", f"{other_group}/Lab stop job failed"))

    assert answers == [(200, IGNORED)] * 16
    assert refused == (403, "foreign_alert_rule")
    assert (vault.reads, posts) == ([], [])
