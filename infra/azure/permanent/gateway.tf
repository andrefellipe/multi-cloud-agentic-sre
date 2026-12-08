# The tool gateway (plan Step 33; LC7, contract C9; ADR-0014, ADR-0022). API
# Management on the Consumption tier: the first million calls a month are free
# and nothing bills by the hour, so it is permanent, and its address, which
# every hosted-agent version carries, never changes.
#
# One API, k8s-tools, at /tools, with one operation, POST /mcp. Its policy
# (policies/tool-gateway.xml) is the catalogue: the kill switch first, then only
# the MCP methods the gateway spike proved, tools/call only for k8s_read, then
# the agent identity's Entra token, then the call to the read server (LC19) with
# the gateway's own managed identity and the Rancher token (SD-4). The policy is a
# guardrail: a change to it, or to a named value it reads, goes in a pull
# request labelled guardrail-change.
#
# The read server lives in the lab layer, so its address changes with each
# rebuild. This layer owns the named value read-server-url with a placeholder;
# the lab layer writes the address into it on every apply
# (infra/azure/lab/read_server.tf). A teardown leaves the last address there:
# calls then fail as unreachable until the next rebuild writes the new one.

locals {
  # The catalogue (C9, REQ-111.1): the one tool the agent may call.
  tool_catalogue = ["k8s_read"]

  # Until the hosted agent's identity is known, no token passes: the zero GUID
  # is nobody's object ID.
  agent_oid_or_nobody = local.hosted_agent_ready ? var.hosted_agent_principal_id : "00000000-0000-0000-0000-000000000000"

  # The secret the Rancher configuration script writes on each rebuild
  # (tools/lab/configure_rancher_azure.py). The name is written out, so the
  # role's scope below refers to the vault alone (tools/ci/check_plan.py).
  rancher_token_secret_name = "rancher-agent-token"
}

resource "azurerm_api_management" "gateway" {
  name                = "apim-sre-lab-${local.name_suffix}"
  resource_group_name = azurerm_resource_group.permanent.name
  location            = local.location
  publisher_name      = "sre-lab"
  publisher_email     = var.operator_email
  sku_name            = "Consumption_0"

  identity {
    type = "SystemAssigned"
  }

  tags = local.tags
}

# --- Named values ---------------------------------------------------------------------
# None is a secret except the Rancher token, which API Management reads from
# Key Vault with its own identity and Terraform never sees.

# C9 kill_switch: anything but "off" refuses every call. You turn it on and
# off with `az apim nv update` (docs/runbooks/phase-1-skeleton.md), so
# Terraform does not set it back.
resource "azurerm_api_management_named_value" "kill_switch" {
  name                = "kill-switch"
  display_name        = "kill-switch"
  resource_group_name = azurerm_resource_group.permanent.name
  api_management_name = azurerm_api_management.gateway.name
  value               = "off"

  lifecycle {
    ignore_changes = [value]
  }
}

resource "azurerm_api_management_named_value" "tool_catalogue" {
  name                = "tool-catalogue"
  display_name        = "tool-catalogue"
  resource_group_name = azurerm_resource_group.permanent.name
  api_management_name = azurerm_api_management.gateway.name
  value               = join(",", local.tool_catalogue)
}

resource "azurerm_api_management_named_value" "tenant_id" {
  name                = "tenant-id"
  display_name        = "tenant-id"
  resource_group_name = azurerm_resource_group.permanent.name
  api_management_name = azurerm_api_management.gateway.name
  value               = data.azurerm_client_config.current.tenant_id
  secret              = true
}

# The only caller admitted: the hosted agent's identity (BR9.2).
resource "azurerm_api_management_named_value" "agent_oid" {
  name                = "agent-oid"
  display_name        = "agent-oid"
  resource_group_name = azurerm_resource_group.permanent.name
  api_management_name = azurerm_api_management.gateway.name
  value               = local.agent_oid_or_nobody
  secret              = true
}

# The audience of the agent's token: a version 1 token carries the
# application ID URI, a version 2 token the client ID.
resource "azurerm_api_management_named_value" "gateway_audience" {
  name                = "gateway-audience"
  display_name        = "gateway-audience"
  resource_group_name = azurerm_resource_group.permanent.name
  api_management_name = azurerm_api_management.gateway.name
  value               = azuread_application_identifier_uri.tool_audience["tool_gateway"].identifier_uri
}

resource "azurerm_api_management_named_value" "gateway_client_id" {
  name                = "gateway-client-id"
  display_name        = "gateway-client-id"
  resource_group_name = azurerm_resource_group.permanent.name
  api_management_name = azurerm_api_management.gateway.name
  value               = azuread_application.tool_audience["tool_gateway"].client_id
}

# The audience the gateway asks a token for when it calls the read server.
resource "azurerm_api_management_named_value" "read_server_audience" {
  name                = "read-server-audience"
  display_name        = "read-server-audience"
  resource_group_name = azurerm_resource_group.permanent.name
  api_management_name = azurerm_api_management.gateway.name
  value               = azuread_application_identifier_uri.tool_audience["read_server"].identifier_uri
}

# The read server's address: a placeholder that resolves nowhere, until the
# lab layer writes the address of the read server it creates.
resource "azurerm_api_management_named_value" "read_server_url" {
  name                = "read-server-url"
  display_name        = "read-server-url"
  resource_group_name = azurerm_resource_group.permanent.name
  api_management_name = azurerm_api_management.gateway.name
  value               = "https://read-server.invalid"

  lifecycle {
    ignore_changes = [value]
  }
}

# SD-4: the Rancher token, read from Key Vault by the gateway's identity. The
# reference has no version, so API Management takes the newest within four
# hours; after a rebuild, which rotates the token, the runbook refreshes it at
# once. The secret must exist when this is first created: the Rancher
# configuration script writes it.
resource "azurerm_api_management_named_value" "rancher_token" {
  name                = "rancher-token"
  display_name        = "rancher-token"
  resource_group_name = azurerm_resource_group.permanent.name
  api_management_name = azurerm_api_management.gateway.name
  secret              = true

  value_from_key_vault {
    secret_id = "${azurerm_key_vault.lab.vault_uri}secrets/${local.rancher_token_secret_name}"
  }

  depends_on = [azurerm_role_assignment.gateway_reads_rancher_token]
}

# --- The API --------------------------------------------------------------------------

resource "azurerm_api_management_api" "k8s_tools" {
  name                  = "k8s-tools"
  display_name          = "k8s tools"
  resource_group_name   = azurerm_resource_group.permanent.name
  api_management_name   = azurerm_api_management.gateway.name
  revision              = "1"
  path                  = "tools"
  protocols             = ["https"]
  api_type              = "http"
  subscription_required = false
}

# MCP's Streamable HTTP over JSON: one POST per request. No GET (no event
# stream) and no DELETE (the read server keeps no session).
resource "azurerm_api_management_api_operation" "mcp" {
  operation_id        = "mcp-post"
  api_name            = azurerm_api_management_api.k8s_tools.name
  api_management_name = azurerm_api_management.gateway.name
  resource_group_name = azurerm_resource_group.permanent.name
  display_name        = "MCP POST"
  method              = "POST"
  url_template        = "/mcp"
}

resource "azurerm_api_management_api_policy" "k8s_tools" {
  api_name            = azurerm_api_management_api.k8s_tools.name
  api_management_name = azurerm_api_management.gateway.name
  resource_group_name = azurerm_resource_group.permanent.name
  xml_content         = file("${path.module}/policies/tool-gateway.xml")

  # API Management refuses a policy that names a named value that does not exist.
  depends_on = [
    azurerm_api_management_named_value.kill_switch,
    azurerm_api_management_named_value.tool_catalogue,
    azurerm_api_management_named_value.tenant_id,
    azurerm_api_management_named_value.agent_oid,
    azurerm_api_management_named_value.gateway_audience,
    azurerm_api_management_named_value.gateway_client_id,
    azurerm_api_management_named_value.read_server_audience,
    azurerm_api_management_named_value.read_server_url,
    azurerm_api_management_named_value.rancher_token,
  ]
}

# --- Decision records (REQ-110) --------------------------------------------------------
# The policy's traces and one request record per call go to appi-sre-lab,
# which takes Entra-signed telemetry only: the gateway signs in with its own
# identity. Every call is kept (100 %); of each request only the incident ID
# header is recorded, never another header and never a body, so the Rancher
# token and the agent's token are never logged.

resource "azurerm_api_management_logger" "lab" {
  name                = "appi-sre-lab"
  api_management_name = azurerm_api_management.gateway.name
  resource_group_name = azurerm_resource_group.permanent.name
  resource_id         = azurerm_application_insights.lab.id

  application_insights {
    connection_string  = azurerm_application_insights.lab.connection_string
    identity_client_id = "SystemAssigned"
  }

  depends_on = [azurerm_role_assignment.gateway_publishes_telemetry]
}

resource "azurerm_api_management_api_diagnostic" "k8s_tools" {
  identifier               = "applicationinsights"
  resource_group_name      = azurerm_resource_group.permanent.name
  api_management_name      = azurerm_api_management.gateway.name
  api_name                 = azurerm_api_management_api.k8s_tools.name
  api_management_logger_id = azurerm_api_management_logger.lab.id

  sampling_percentage       = 100
  always_log_errors         = true
  log_client_ip             = false
  verbosity                 = "information"
  http_correlation_protocol = "W3C"

  frontend_request {
    body_bytes     = 0
    headers_to_log = ["X-Sre-Incident-Id"]
  }

  frontend_response {
    body_bytes = 0
  }

  backend_request {
    body_bytes = 0
  }

  backend_response {
    body_bytes = 0
  }
}

# --- Roles (SD-1, REQ-102.1) -------------------------------------------------------------

# SD-4: the one secret the gateway reads. The secret need not exist for the
# assignment to be made.
resource "azurerm_role_assignment" "gateway_reads_rancher_token" {
  scope                = "${azurerm_key_vault.lab.id}/secrets/rancher-agent-token"
  role_definition_name = "Key Vault Secrets User"
  principal_id         = azurerm_api_management.gateway.identity[0].principal_id
  principal_type       = "ServicePrincipal"
}

resource "azurerm_role_assignment" "gateway_publishes_telemetry" {
  scope                = azurerm_application_insights.lab.id
  role_definition_name = "Monitoring Metrics Publisher"
  principal_id         = azurerm_api_management.gateway.identity[0].principal_id
  principal_type       = "ServicePrincipal"
}
