# What the lab layer reads through terraform_remote_state (SC-5), and what you
# need after an apply. Anything that holds your domain, tenant or object ID is
# marked sensitive, so `terraform apply` does not print it; read one with
# `tools/tf.sh permanent output -raw <name>`.

output "resource_group_name" {
  description = "The permanent layer's resource group."
  value       = azurerm_resource_group.permanent.name
}

output "name_suffix" {
  description = "The suffix of this subscription's globally named resources."
  value       = local.name_suffix
}

output "dns_zone_name" {
  description = "The child zone, lab.<your domain>."
  value       = azurerm_dns_zone.lab.name
  sensitive   = true
}

output "dns_zone_name_servers" {
  description = "The zone's four Azure DNS name servers, for the NS record in infra/aws/dns."
  value       = sort(tolist(azurerm_dns_zone.lab.name_servers))
}

output "rancher_hostname" {
  description = "The name Rancher answers on."
  value       = local.rancher_hostname
  sensitive   = true
}

output "rancher_host_identity" {
  description = "The Rancher host's user-assigned identity: the lab layer attaches it to the VM."
  sensitive   = true
  value = {
    id           = azurerm_user_assigned_identity.rancher_host.id
    client_id    = azurerm_user_assigned_identity.rancher_host.client_id
    principal_id = azurerm_user_assigned_identity.rancher_host.principal_id
  }
}

output "key_vault_uri" {
  description = "The workload vault's URI."
  value       = azurerm_key_vault.lab.vault_uri
}

output "rancher_key_vault_uri" {
  description = "The Rancher host's vault's URI."
  value       = azurerm_key_vault.rancher.vault_uri
}

output "webhook_applications" {
  description = "The secure webhooks' app registrations: the client ID and the application ID URI of each (SD-2)."
  sensitive   = true
  value = {
    for key, name in local.webhook_receivers : key => {
      client_id      = azuread_application.webhook[key].client_id
      identifier_uri = azuread_application_identifier_uri.webhook[key].identifier_uri
      role           = local.webhook_role_value
    }
  }
}

output "rancher_application_client_id" {
  description = "The Rancher sign-in's application (client) ID: you create its client secret with it."
  value       = azuread_application.rancher.client_id
  sensitive   = true
}

# Everything tools/lab/configure_rancher_azure.py needs, as one object:
#   tools/tf.sh permanent output -json rancher_configuration | uv run python tools/lab/configure_rancher_azure.py --settings -
output "rancher_configuration" {
  description = "Settings for the Rancher configuration script. No secret: names, URLs and IDs only."
  sensitive   = true
  value = {
    rancher_url           = "https://${local.rancher_hostname}"
    tenant_id             = data.azurerm_client_config.current.tenant_id
    application_id        = azuread_application.rancher.client_id
    operator_object_id    = var.operator_object_id
    key_vault_url         = azurerm_key_vault.lab.vault_uri
    rancher_key_vault_url = azurerm_key_vault.rancher.vault_uri
    # The resource ID of appi-sre-demo, not its connection string: the script
    # reads the string from Azure with your sign-in at run time (ADR-0016).
    demo_telemetry_component_id = azurerm_application_insights.demo.id
  }
}

# --- Telemetry (plan Step 17) ---------------------------------------------------
# Resource IDs hold the subscription ID, so they are sensitive too.

output "monitor_workspace_id" {
  description = "The Azure Monitor workspace (managed Prometheus): the lab layer gives Grafana its integration and reader roles on it."
  value       = azurerm_monitor_workspace.lab.id
  sensitive   = true
}

output "prometheus_data_collection_rule_id" {
  description = "The data collection rule the lab layer associates the AKS cluster with."
  value       = azurerm_monitor_data_collection_rule.prometheus.id
  sensitive   = true
}

output "log_analytics_workspace_id" {
  description = "The Log Analytics workspace's resource ID: the lab layer gives Grafana its reader role on it."
  value       = azurerm_log_analytics_workspace.lab.id
  sensitive   = true
}

# The connection string of appi-sre-demo is deliberately not an output: the lab
# layer and CI read this layer's outputs, and neither needs it. The Rancher
# configuration script reads it from Azure (rancher_configuration, above).
