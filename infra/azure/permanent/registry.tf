# The container registry (plan Step 33): the hosted agent's image (LC6) and the
# read server's (LC19), each built by tools/build/package.py and `az acr build`
# and always pulled by digest. Basic tier, about US$0.17 a day, which is why it
# sits here although it is not free: it keeps the images across lab rebuilds.
#
# The admin user is off and anonymous pull is not offered on Basic, so every
# pull and push is an Entra identity with a role on this registry alone.
# Tokens for Azure Resource Manager's audience are accepted, which Foundry needs
# to pull the hosted agent's image ("Hosted agent permissions"). The registry
# keeps the standard role mode, in which AcrPull and AcrPush are the data
# roles; the repository-scoped roles of the ABAC mode would add nothing while
# it holds two repositories.

resource "azurerm_container_registry" "lab" {
  name                = "acrsrelab${local.name_suffix}"
  resource_group_name = azurerm_resource_group.permanent.name
  location            = local.location
  sku                 = "Basic"
  admin_enabled       = false

  azuread_authentication_as_arm_policy_enabled = true
  role_assignment_mode                         = "LegacyRegistryPermissions"

  tags = local.tags
}

# The read server's identity (LC19). It lives here, with its two roles, so the
# roles are in place before each rebuild creates the app that runs as it.
resource "azurerm_user_assigned_identity" "read_server" {
  name                = "id-read-server"
  resource_group_name = azurerm_resource_group.permanent.name
  location            = local.location
  tags                = local.tags
}

# --- Roles (SD-1, REQ-102.1) -------------------------------------------------------

# Foundry pulls the hosted agent's image as the project.
resource "azurerm_role_assignment" "project_pulls_images" {
  scope                = azurerm_container_registry.lab.id
  role_definition_name = "AcrPull"
  principal_id         = azapi_resource.foundry_project.identity[0].principal_id
  principal_type       = "ServicePrincipal"
}

# Container Apps pulls the read server's image as the read server.
resource "azurerm_role_assignment" "read_server_pulls_images" {
  scope                = azurerm_container_registry.lab.id
  role_definition_name = "AcrPull"
  principal_id         = azurerm_user_assigned_identity.read_server.principal_id
  principal_type       = "ServicePrincipal"
}

# The read server sends its logs and metrics to appi-sre-lab as itself, which
# takes Entra sign-ins only (ADR-0024), as each function app's identity does.
resource "azurerm_role_assignment" "read_server_publishes_telemetry" {
  scope                = azurerm_application_insights.lab.id
  role_definition_name = "Monitoring Metrics Publisher"
  principal_id         = azurerm_user_assigned_identity.read_server.principal_id
  principal_type       = "ServicePrincipal"
}

# You push images. `az acr build`, which the runbook uses, runs as the
# registry's own task and needs the task permissions your Owner role holds.
resource "azurerm_role_assignment" "operator_pushes_images" {
  scope                = azurerm_container_registry.lab.id
  role_definition_name = "AcrPush"
  principal_id         = var.operator_object_id
  principal_type       = "User"
}
