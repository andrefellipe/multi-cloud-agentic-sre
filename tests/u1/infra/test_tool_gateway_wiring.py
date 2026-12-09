"""The tool gateway, Foundry, the hosted agent and the images: Terraform and code pinned together.

(Plan Steps 33 and 34; ADR-0014, ADR-0022.) The gateway's policy, the Foundry
deployments, the hosted agent's roles and the two images each name things the
code also names: the catalogue, the JSON-RPC methods, the deny reasons, the
headers, the ports, the setting names, the deployments and the agent's name.
Nothing but these tests would notice one side changing alone, before a deployed
gateway refused the agent or a container failed to start.

They also pin the safety values a guardrail-change pull request must touch on
purpose: the kill switch's default, the token check after the refusals, the
Rancher token held by the gateway alone and Foundry's keys turned off. The read
server's container app belongs to the lab layer, whose tests pin its own.

The Terraform and the policy are read as text: the few values compared here are
written out literally in them. ``terraform validate`` and the plan check in CI
judge the rest.
"""

import itertools
import re

import pytest
from azure.ai.agentserver.core._config import resolve_port

from agents.contracts.incident import DenyReason
from agents.contracts.k8s_read import TOOL_NAME
from agents.investigator import tool_gateway
from agents.read_server import server
from agents.session.settings import (
    DECLARED_DEPLOYMENTS,
    KEY_SETTINGS,
    RESERVED_NAMES,
    RESERVED_PREFIXES,
    SETTING_NAMES,
    TELEMETRY_SETTING,
)
from agents.starter import hosted_agent as starter_agent
from tests.u1.infra.terraform_text import (
    PERMANENT,
    REPO_ROOT,
    assigned,
    block,
    quoted,
    text,
    without_comments,
)
from tools.build import package as package_script
from tools.skeleton import verify

POLICY = PERMANENT / "policies" / "tool-gateway.xml"
PROVEN_METHODS = {
    "initialize",
    "notifications/initialized",
    "notifications/cancelled",
    "ping",
    "tools/list",
    "tools/call",
}
"""The JSON-RPC methods the gateway spike proved a hosted agent's MCP client sends."""


def policy() -> str:
    """The policy without its XML comment."""
    return re.sub(r"<!--.*?-->", "", text(POLICY), flags=re.DOTALL)


def test_req_109_gateway_admits_the_proven_methods_and_the_catalogue_alone() -> None:
    """REQ-109, REQ-102, BR9.1: the policy's methods and catalogue are the code's.

    The policy accepts the methods the spike proved, and tools/call only for a
    tool in the catalogue named value, which holds ``k8s_read`` alone: the read
    server's one tool and the catalogue verify.py expects, without the tool it
    probes with. Its outbound step cuts tools/list down to the same catalogue.
    Each refusal answers C9's deny body with a reason the session and the
    ledger know, the read server's own refusal has the same shape, and every
    named value the policy reads is declared in gateway.tf.
    """
    rules = policy()
    gateway = without_comments(text(PERMANENT / "gateway.tf"))
    methods = re.search(r"new \[\] \{([^}]*)\}", rules)
    assert methods is not None
    assert set(re.findall(r'"([^"]+)"', methods.group(1))) == PROVEN_METHODS
    assert '"method": "tools/call"' in text(REPO_ROOT / "agents/investigator/tool_gateway.py")

    catalogue = re.findall(r'"([^"]+)"', assigned(block(gateway, "locals"), "tool_catalogue"))
    assert catalogue == [TOOL_NAME] == list(verify.CATALOGUE)
    assert verify.UNLISTED_TOOL not in catalogue
    tool_catalogue = block(
        gateway, 'resource "azurerm_api_management_named_value" "tool_catalogue"'
    )
    assert assigned(tool_catalogue, "value") == 'join(",", local.tool_catalogue)'
    assert rules.count("\"{{tool-catalogue}}\".Split(',')") == 2

    for reason in (DenyReason.KILL_SWITCH, DenyReason.POLICY, DenyReason.NOT_IN_CATALOGUE):
        body = f'<set-body>{{"decision":"denied","reason":"{reason.value}"}}</set-body>'
        assert rules.count(body) == 1, reason
        assert rules.count(f'<metadata name="reason" value="{reason.value}" />') == 1
    assert server.DENIED_BODY == b'{"decision":"denied","reason":"policy"}'

    used = set(re.findall(r"\{\{([a-z-]+)\}\}", rules))
    declared = set(re.findall(r'^\s*name\s*=\s*"([a-z-]+)"', gateway, re.MULTILINE))
    assert used <= declared
    assert used == {
        "kill-switch",
        "tool-catalogue",
        "tenant-id",
        "agent-oid",
        "gateway-audience",
        "gateway-client-id",
        "read-server-url",
        "read-server-audience",
        "rancher-token",
    }


def test_req_110_gateway_refuses_before_the_token_check_and_keeps_its_switches() -> None:
    """REQ-110, REQ-110.2, REQ-109, ADR-0022: the policy's order, its switches and its log.

    The kill switch comes first, then the method and catalogue refusals, then
    the token check for the agent's identity, then the backend call; so a
    refusal is the same for any caller. The kill switch starts ``off`` and
    Terraform never sets it back, nor the read server's address, which the lab
    layer writes. Until the agent is deployed, the gateway admits the zero
    object ID, which no token carries. Every decision record holds the incident
    ID, and the diagnostic logs that header alone, no body, no client address.
    The log goes, with the gateway's own identity, to appi-sre-lab, kept 30 days
    in the permanent layer's Log Analytics workspace, which teardown never
    deletes.
    """
    rules = policy()
    order = [
        '"{{kill-switch}}" != "off"',
        "new [] {",
        "{{tool-catalogue}}",
        "<validate-azure-ad-token",
        '<claim name="oid"',
        "<set-backend-service",
        "<authentication-managed-identity",
    ]
    positions = [rules.index(marker) for marker in order]
    assert positions == sorted(positions)
    assert 'failed-validation-httpcode="401"' in rules
    assert "<value>{{agent-oid}}</value>" in rules

    gateway = without_comments(text(PERMANENT / "gateway.tf"))
    for name in ("kill_switch", "read_server_url"):
        named = block(gateway, f'resource "azurerm_api_management_named_value" "{name}"')
        assert "ignore_changes = [value]" in named, name
    kill_switch = block(gateway, 'resource "azurerm_api_management_named_value" "kill_switch"')
    assert quoted(kill_switch, "value") == "off"
    nobody = assigned(block(gateway, "locals"), "agent_oid_or_nobody")
    assert nobody.endswith('"00000000-0000-0000-0000-000000000000"')
    assert nobody.startswith("local.hosted_agent_ready ? var.hosted_agent_principal_id")
    for name in ("tenant_id", "agent_oid", "rancher_token"):
        named = block(gateway, f'resource "azurerm_api_management_named_value" "{name}"')
        assert assigned(named, "secret") == "true", name

    header = tool_gateway.INCIDENT_HEADER
    assert header.lower() == server.INCIDENT_HEADER
    assert f'GetValueOrDefault("{header}", "")' in rules
    assert rules.count('<metadata name="incident_id"') == 4
    diagnostic = block(gateway, 'resource "azurerm_api_management_api_diagnostic" "k8s_tools"')
    assert assigned(diagnostic, "headers_to_log") == f'["{header}"]'
    assert assigned(diagnostic, "sampling_percentage") == "100"
    assert assigned(diagnostic, "log_client_ip") == "false"
    assert re.findall(r"body_bytes\s*=\s*(\d+)", diagnostic) == ["0", "0", "0", "0"]
    api = block(gateway, 'resource "azurerm_api_management_api" "k8s_tools"')
    assert assigned(api, "protocols") == '["https"]'

    logger = block(gateway, 'resource "azurerm_api_management_logger" "lab"')
    assert assigned(logger, "resource_id") == "azurerm_application_insights.lab.id"
    assert quoted(logger, "identity_client_id") == "SystemAssigned"
    monitoring = without_comments(text(PERMANENT / "monitoring.tf"))
    insights = block(monitoring, 'resource "azurerm_application_insights" "lab"')
    workspace = block(monitoring, 'resource "azurerm_log_analytics_workspace" "lab"')
    assert assigned(insights, "workspace_id") == "azurerm_log_analytics_workspace.lab.id"
    assert assigned(insights, "local_authentication_enabled") == "false"
    assert assigned(insights, "retention_in_days") == assigned(workspace, "retention_in_days")
    assert assigned(workspace, "retention_in_days") == "30"


def test_req_100_gateway_never_writes_an_empty_trace_value() -> None:
    """REQ-100, REQ-110: every refusal is the gateway's own answer, never a 500.

    API Management answers 500 instead of the refusal when a trace value is
    empty, which is what tools/list, a method with no tool, met under the kill
    switch on 2026-12-09. So every value a decision record holds is a literal,
    or a variable whose last word is "none" when the call has nothing for it.
    """
    rules = policy()
    metadata = re.findall(r'<metadata name="(\w+)" value="(.*?)" />', rules)
    assert len(metadata) == 4 * 5
    variables = set()
    for name, value in metadata:
        variable = re.fullmatch(r'@\(\(string\)context\.Variables\["([a-z-]+)"\]\)', value)
        if variable is None:
            assert value, name
            assert not value.startswith("@"), name
        else:
            variables.add(variable.group(1))
    assert variables == {"incident-id", "logged-method", "logged-tool"}
    for variable in sorted(variables):
        found = re.search(rf'<set-variable name="{variable}" value="@\{{(.*?)\}}" />', rules, re.S)
        assert found is not None, variable
        last = re.findall(r"return [^;]*;", found.group(1))[-1]
        assert '"none"' in last, variable


def test_req_103_gateway_alone_reads_the_rancher_token_from_key_vault() -> None:
    """REQ-103, SD-4: the Rancher token travels from Key Vault to the read server, nowhere else.

    The named value points at the secret verify.py and the runbook name, the
    gateway's role covers that one secret, and the policy puts it in the header
    the read server reads. The lab layer is told the gateway's identity, the
    one caller the read server admits.
    """
    gateway = without_comments(text(PERMANENT / "gateway.tf"))
    name = quoted(block(gateway, "locals"), "rancher_token_secret_name")
    assert name == "rancher-agent-token"
    token = block(gateway, 'resource "azurerm_api_management_named_value" "rancher_token"')
    assert "secrets/${local.rancher_token_secret_name}" in token
    role = block(gateway, 'resource "azurerm_role_assignment" "gateway_reads_rancher_token"')
    assert quoted(role, "scope") == f"${{azurerm_key_vault.lab.id}}/secrets/{name}"
    assert quoted(role, "role_definition_name") == "Key Vault Secrets User"
    outputs = without_comments(text(PERMANENT / "outputs.tf"))
    assert re.search(r"rancher_token_secret_name\s*=\s*local\.rancher_token_secret_name", outputs)

    rules = policy()
    assert re.search(
        rf'<set-header name="{server.RANCHER_HEADER}" exists-action="override">\s*'
        r"<value>\{\{rancher-token\}\}</value>",
        rules,
        flags=re.IGNORECASE,
    )

    configuration = block(outputs, 'output "read_server_configuration"')
    assert assigned(configuration, "gateway_principal_id") == (
        "azurerm_api_management.gateway.identity[0].principal_id"
    )


def test_req_109_images_serve_the_ports_their_programs_listen_on(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """REQ-109, LC6, LC19: each image's port is the one its program listens on.

    The read server's image serves 8080, the server's own port. The hosted
    agent's image serves 8088, the port the Responses host takes when no PORT
    is set, as in the hosted agent's container.
    """
    images = {kind.name: kind for kind in package_script.IMAGES}
    assert images["read-server"].port == server.PORT == 8080
    monkeypatch.delenv("PORT", raising=False)
    assert images["session"].port == resolve_port(None) == 8088


def test_req_107_foundry_takes_no_key_and_declares_the_three_claude_deployments() -> None:
    """REQ-107, REQ-108, BR10.1, BR10.2: keys off, the three deployments the session knows.

    The Foundry resource turns local authentication off. Its deployments are
    the session's declared ones, in order, each Anthropic version 2 on Data
    Zone Standard, never upgraded by Azure. The resource takes one operation at
    a time, so the project and the deployments are made one after another, the
    project first. The hosted agent is told the Haiku deployment, every setting
    the session requires and no key or reserved name, and sends its telemetry
    with its Entra identity.
    """
    foundry = without_comments(text(PERMANENT / "foundry.tf"))
    account = block(foundry, 'resource "azapi_resource" "foundry"')
    assert assigned(account, "disableLocalAuth") == "true"
    assert quoted(block(foundry, "claude_sku = {"), "name") == "DataZoneStandard"

    deployments = re.findall(
        r'resource "azapi_resource" "(claude_[a-z]+)" \{\s*'
        r'type\s*=\s*"Microsoft\.CognitiveServices/accounts/deployments@[^"]+"\s*'
        r'name\s*=\s*"([^"]+)"',
        foundry,
    )
    assert [name for _, name in deployments] == list(DECLARED_DEPLOYMENTS)
    for resource, name in deployments:
        body = block(foundry, f'resource "azapi_resource" "{resource}"')
        model = block(body, "model = {")
        assert (quoted(model, "format"), quoted(model, "name"), quoted(model, "version")) == (
            "Anthropic",
            name,
            "2",
        )
        assert quoted(body, "versionUpgradeOption") == "NoAutoUpgrade"
        assert assigned(body, "sku") == "local.claude_sku"

    chain = ["foundry_project", *(resource for resource, _ in deployments)]
    for before, after in itertools.pairwise(chain):
        body = block(foundry, f'resource "azapi_resource" "{after}"')
        assert assigned(body, "depends_on") == f"[azapi_resource.{before}]", after
    assert "depends_on" not in block(foundry, 'resource "azapi_resource" "foundry_project"')

    outputs = without_comments(text(PERMANENT / "outputs.tf"))
    configuration = block(outputs, 'output "hosted_agent_configuration"')
    environment = block(configuration, "environment = {")
    names = set(re.findall(r"^\s*([A-Z][A-Z_]+)\s*=", environment, re.MULTILINE))
    assert names >= set(SETTING_NAMES)
    assert not names & set(KEY_SETTINGS)
    assert not [name for name in names if name.startswith(RESERVED_PREFIXES)]
    assert not names & set(RESERVED_NAMES)
    assert assigned(environment, "SKELETON_MODEL_ID") == "azapi_resource.claude_haiku.name"
    assert deployments[0] == ("claude_haiku", DECLARED_DEPLOYMENTS[0])
    assert (
        assigned(environment, TELEMETRY_SETTING)
        == "azurerm_application_insights.lab.connection_string"
    )


def test_req_034_starter_invokes_the_agent_the_deploy_script_names() -> None:
    """REQ-034, REQ-107: one agent name, and the agent's roles only once it exists.

    The agent's name in Terraform is the one the starter is told and the one
    its invoke role is scoped to. The starter gets the two settings its
    adapter reads. The agent identity's four roles wait for its object ID, and
    none of them is a key or a role on the Key Vault.
    """
    foundry = without_comments(text(PERMANENT / "foundry.tf"))
    name = quoted(block(foundry, "locals"), "hosted_agent_name")
    assert name == "sre-skeleton"

    roles = without_comments(text(PERMANENT / "hosted_agent.tf"))
    invoke = block(roles, 'resource "azurerm_role_assignment" "starter_invokes_agent"')
    assert quoted(invoke, "scope") == f"${{azapi_resource.foundry_project.id}}/agents/{name}"
    assert assigned(invoke, "principal_id") == 'module.function_app["starter"].principal_id'
    resources = re.findall(r'^resource "([a-z_]+)" "([a-z_]+)"', roles, re.MULTILINE)
    assert len(resources) == 4
    for kind, resource in resources:
        body = block(roles, f'resource "{kind}" "{resource}"')
        assert assigned(body, "count") == "local.hosted_agent_ready ? 1 : 0", resource
    assert "key_vault" not in roles

    functions = without_comments(text(PERMANENT / "functions.tf"))
    for setting in (starter_agent.ENDPOINT_SETTING, starter_agent.NAME_SETTING):
        assert re.search(rf"^\s*{setting}\s*=\s*local\.hosted_agent_ready \?", functions, re.M)
