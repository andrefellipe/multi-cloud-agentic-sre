# Azure Managed Grafana (infrastructure design Q3; monitoring-design.md,
# "Dashboard"). Standard bills by the hour, so the workspace lives in the lab
# layer and its dashboard is loaded from Git after each rebuild.
#
# Sign-in is Entra ID, with no secret. API keys and service accounts stay off:
# the dashboard is loaded by you, signed in as yourself.
#
# PR 3 adds what does not exist yet: the Azure Monitor workspace integration,
# and the workspace identity's Monitoring Reader role on each data source.

resource "azurerm_dashboard_grafana" "lab" {
  name                  = "amg-sre-lab"
  resource_group_name   = azurerm_resource_group.lab.name
  location              = local.location
  grafana_major_version = var.grafana_major_version

  sku      = "Standard"
  sku_size = "X1"

  api_key_enabled               = false
  public_network_access_enabled = true
  zone_redundancy_enabled       = false

  identity {
    type = "SystemAssigned"
  }

  tags = local.tags
}

resource "azurerm_role_assignment" "operator_grafana_admin" {
  scope                = azurerm_dashboard_grafana.lab.id
  role_definition_name = "Grafana Admin"
  principal_id         = var.operator_object_id
  principal_type       = "User"
}
