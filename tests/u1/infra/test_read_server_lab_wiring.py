"""The read server's container app in the lab layer: Terraform and code pinned together.

(Plan Step 33; ADR-0022.) The lab layer's read_server.tf names things the read
server's code also names: its settings, its port, its image and the one caller
it admits. Nothing but these tests would notice one side changing alone, before
a container failed to start or refused the gateway.

They also pin the safety values a guardrail-change pull request must touch on
purpose: the read server's subnet and its one NSG rule, no NAT gateway,
Return401 and the one admitted identity.

The Terraform is read as text: the few values compared here are written out
literally in it. ``terraform validate`` and the plan check in CI judge the rest.
"""

import ipaddress
import re

from agents import telemetry
from agents.read_server import server
from agents.read_server.settings import ReadServerSettings
from tests.u1.infra.terraform_text import (
    AZURE,
    LAB,
    REPO_ROOT,
    assigned,
    block,
    quoted,
    text,
    without_comments,
)
from tools.build import package as package_script


def test_req_103_read_server_admits_the_gateway_alone() -> None:
    """REQ-103, SD-4: Container Apps and the read server admit one caller, the gateway.

    The authentication settings answer 401 to anyone unauthenticated and admit
    the gateway's identity alone, the one the read server's own check is given
    as its allowed caller. Only the gateway holds the Rancher token
    (test_tool_gateway_wiring.py).
    """
    lab = without_comments(text(LAB / "read_server.tf"))
    auth = block(lab, 'resource "azapi_resource" "read_server_auth"')
    admitted = re.search(r"identities\s*=\s*\[([^\]]*)\]", auth)
    assert admitted is not None
    assert admitted.group(1).strip() == "local.read_server.gateway_principal_id"
    assert quoted(auth, "unauthenticatedClientAction") == "Return401"
    assert '{ name = "ALLOWED_CALLER_OID", value = local.read_server.gateway_principal_id }' in lab


def test_req_109_read_server_starts_from_its_container_and_serves_its_image_port() -> None:
    """REQ-109, REQ-050, LC19: the container app gives the read server settings it accepts.

    Every name in the container's environment is one the read server or its
    telemetry reads; with placeholders for the references and the literals as
    written, its settings start, for the demo namespace and a 10-second Rancher
    timeout. Its ingress,
    probes and image all use port 8080, the server's own and the image's, over
    HTTPS only. The probes and the transport are written as Azure answers them,
    so a plan of the applied lab shows no change. The image is pulled by digest
    with the read server's identity.
    """
    lab = without_comments(text(LAB / "read_server.tf"))
    app = block(lab, 'resource "azapi_resource" "read_server"')
    pairs = re.findall(r'\{ name = "([A-Z_]+)", value = ([^}]+?) \}', app)
    environment = dict(pairs)
    placeholders = {
        "RANCHER_URL": "https://rancher.lab.example.test",
        "RANCHER_ADDRESS": "10.40.1.4",
        "RANCHER_CLUSTER_NAME": "aks-sre-lab",
        "ALLOWED_CALLER_OID": "11111111-2222-3333-4444-555555555555",
        "ALLOWED_NAMESPACES": "otel-demo",
        telemetry.CONNECTION_STRING_SETTING: "InstrumentationKey=placeholder",
        telemetry.CLIENT_ID_SETTING: "66666666-7777-8888-9999-000000000000",
    }
    values = {
        name: value.strip('"') if value.startswith('"') else placeholders[name]
        for name, value in environment.items()
    }
    assert environment["ALLOWED_NAMESPACES"] == "local.read_server_namespace"
    assert quoted(block(lab, "locals"), "read_server_namespace") == "otel-demo"
    settings = ReadServerSettings.from_environ(values)
    assert settings.allowed_namespaces == ("otel-demo",)
    assert settings.timeout_seconds == 10
    assert settings.rancher_address == "10.40.1.4"
    reader = text(REPO_ROOT / "agents/read_server/settings.py")
    exporter = {telemetry.CONNECTION_STRING_SETTING, telemetry.CLIENT_ID_SETTING}
    for name in environment:
        assert f'"{name}"' in reader or name in exporter, name

    port = int(assigned(block(lab, "locals"), "read_server_port"))
    images = {kind.name: kind for kind in package_script.IMAGES}
    assert port == server.PORT == images["read-server"].port == 8080
    assert assigned(app, "targetPort") == "local.read_server_port"
    assert app.count("tcpSocket     = { port = local.read_server_port }") == 3
    assert assigned(app, "allowInsecure") == "false"

    # Written as Azure answers them, so that a plan of the applied lab is clean:
    # the probes sorted by type, and the transport's case ignored ("Http").
    probes = re.findall(r'type\s*=\s*"(Liveness|Readiness|Startup)"', app)
    assert probes == sorted(probes) == ["Liveness", "Readiness", "Startup"]
    assert assigned(app, "ignore_casing") == "true"

    image = quoted(block(lab, "locals"), "read_server_image")
    assert image == (
        "${local.read_server.registry_login_server}/read-server@${var.read_server_image_digest}"
    )
    assert 'regex("^sha256:[0-9a-f]{64}$", var.read_server_image_digest)' in lab
    registries = block(app, "registries = [")
    assert assigned(registries, "identity") == "local.read_server.identity_id"


def test_req_109_read_server_reaches_rancher_privately_from_its_own_subnet() -> None:
    """REQ-109, ADR-0022 option (a): one /27, one NSG rule to Rancher's private address, no NAT.

    The Container Apps environment sits on its own /27, delegated to
    Microsoft.App/environments and overlapping no other subnet of the lab's
    network. Rancher's NSG lets that /27 alone reach its private address on
    443. No NAT gateway is declared anywhere in infra/azure.
    """
    lab = without_comments(text(LAB / "read_server.tf"))
    subnet = block(lab, 'resource "azurerm_subnet" "read_server"')
    prefix = re.search(r'address_prefixes\s*=\s*\["([^"]+)"\]', subnet)
    assert prefix is not None
    read_server_net = ipaddress.ip_network(prefix.group(1))
    assert read_server_net.prefixlen == 27
    assert quoted(subnet, "name") == "snet-read-server"
    assert '"Microsoft.App/environments"' in subnet
    assert assigned(subnet, "default_outbound_access_enabled") == "false"

    network = without_comments(text(LAB / "network.tf"))
    vnet = re.search(r'address_space\s*=\s*\["([^"]+)"\]', network)
    assert vnet is not None
    assert read_server_net.subnet_of(ipaddress.ip_network(vnet.group(1)))
    others = [
        ipaddress.ip_network(found)
        for found in re.findall(r'address_prefixes\s*=\s*\["([^"]+)"\]', network)
    ]
    assert others
    assert not any(read_server_net.overlaps(other) for other in others)

    rule = block(lab, 'resource "azurerm_network_security_rule" "rancher_https_read_server"')
    assert assigned(rule, "source_address_prefix") == (
        "azurerm_subnet.read_server.address_prefixes[0]"
    )
    assert assigned(rule, "destination_address_prefix") == (
        "azurerm_network_interface.rancher.private_ip_address"
    )
    assert (quoted(rule, "direction"), quoted(rule, "access"), quoted(rule, "protocol")) == (
        "Inbound",
        "Allow",
        "Tcp",
    )
    assert quoted(rule, "destination_port_range") == "443"
    environment = block(lab, 'resource "azapi_resource" "read_server_environment"')
    assert assigned(environment, "infrastructureSubnetId") == "azurerm_subnet.read_server.id"

    for path in AZURE.rglob("*.tf"):
        assert "azurerm_nat_gateway" not in without_comments(text(path)), path


def test_req_140_read_server_may_send_its_telemetry_as_its_own_identity() -> None:
    """REQ-140.4, ADR-0024: the permanent layer readies the read server's telemetry.

    It gives the read server's identity Monitoring Metrics Publisher on
    appi-sre-lab, the role each function app's identity holds there, and hands
    the lab layer the connection string and that identity's client ID.
    """
    permanent = AZURE / "permanent"
    outputs = without_comments(text(permanent / "outputs.tf"))
    configuration = block(outputs, 'output "read_server_configuration"')
    assert assigned(configuration, "telemetry_connection") == (
        "azurerm_application_insights.lab.connection_string"
    )
    assert assigned(configuration, "identity_client_id") == (
        "azurerm_user_assigned_identity.read_server.client_id"
    )
    role = block(
        without_comments(text(permanent / "registry.tf")),
        'resource "azurerm_role_assignment" "read_server_publishes_telemetry"',
    )
    assert assigned(role, "scope") == "azurerm_application_insights.lab.id"
    assert quoted(role, "role_definition_name") == "Monitoring Metrics Publisher"
    assert assigned(role, "principal_id") == (
        "azurerm_user_assigned_identity.read_server.principal_id"
    )


def test_req_140_read_server_is_told_where_to_send_its_telemetry() -> None:
    """REQ-140.4, ADR-0024: the lab hands the read server the permanent layer's two values.

    The connection string of appi-sre-lab and the client ID of the identity
    that may publish there, under the names agents/telemetry.py reads.
    """
    lab = without_comments(text(LAB / "read_server.tf"))
    app = block(lab, 'resource "azapi_resource" "read_server"')
    environment = dict(re.findall(r'\{ name = "([A-Z_]+)", value = ([^}]+?) \}', app))
    assert environment[telemetry.CONNECTION_STRING_SETTING] == (
        "local.read_server.telemetry_connection"
    )
    assert environment[telemetry.CLIENT_ID_SETTING] == "local.read_server.identity_client_id"
