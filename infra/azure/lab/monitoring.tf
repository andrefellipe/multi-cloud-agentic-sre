# What ties the lab to the permanent layer's telemetry stores (plan Step 17;
# monitoring-design.md). The stores, the alert rules and the action group are
# permanent; these links exist only while the cluster and Grafana do. Each ID
# comes from the permanent layer's outputs, so the permanent layer must be
# applied first (SC-5).

# The managed Prometheus add-on (aks.tf, monitor_metrics) sends what it scrapes
# to the Azure Monitor workspace once the cluster is associated with the
# permanent layer's data collection rule. It signs with the cluster's own
# identity, so no key exists (REQ-024).
resource "azurerm_monitor_data_collection_rule_association" "aks_prometheus" {
  name                    = "dcra-aks-sre-lab-prometheus"
  target_resource_id      = azurerm_kubernetes_cluster.lab.id
  data_collection_rule_id = local.permanent.prometheus_data_collection_rule_id
  description             = "Managed Prometheus metrics from aks-sre-lab to amw-sre-lab."
}

# Grafana's own identity reads the data sources of the dashboard, so no data
# source holds a key. Each role is on one resource (SD-1, REQ-102.1).
#
# Monitoring Data Reader lets it run Prometheus queries against the workspace;
# Monitoring Reader lets it read the workspace's own platform metrics (the
# active series count) and run log queries. Application Insights appi-sre-lab
# and the Service Bus namespace get theirs when they exist (plan Step 28).
resource "azurerm_role_assignment" "grafana_prometheus_data_reader" {
  scope                = local.permanent.monitor_workspace_id
  role_definition_name = "Monitoring Data Reader"
  principal_id         = azurerm_dashboard_grafana.lab.identity[0].principal_id
  principal_type       = "ServicePrincipal"
}

resource "azurerm_role_assignment" "grafana_prometheus_reader" {
  scope                = local.permanent.monitor_workspace_id
  role_definition_name = "Monitoring Reader"
  principal_id         = azurerm_dashboard_grafana.lab.identity[0].principal_id
  principal_type       = "ServicePrincipal"
}

resource "azurerm_role_assignment" "grafana_logs_reader" {
  scope                = local.permanent.log_analytics_workspace_id
  role_definition_name = "Monitoring Reader"
  principal_id         = azurerm_dashboard_grafana.lab.identity[0].principal_id
  principal_type       = "ServicePrincipal"
}
