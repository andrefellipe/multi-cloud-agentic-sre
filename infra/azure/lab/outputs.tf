# What you need after an apply. Addresses and the OIDC issuer URL, which holds
# your tenant ID, are yours and are marked sensitive;
# read one with `tools/tf.sh lab output -raw <name>`.

output "resource_group_name" {
  description = "The lab layer's resource group."
  value       = azurerm_resource_group.lab.name
}

output "aks_cluster_name" {
  description = "The AKS cluster, for `az aks get-credentials`."
  value       = azurerm_kubernetes_cluster.lab.name
}

output "aks_kubernetes_version" {
  description = "The Kubernetes version AKS runs (REQ-020)."
  value       = azurerm_kubernetes_cluster.lab.current_kubernetes_version
}

output "aks_oidc_issuer_url" {
  description = "The cluster's OIDC issuer, for workload identity federation in later PRs."
  value       = azurerm_kubernetes_cluster.lab.oidc_issuer_url
  sensitive   = true
}

output "aks_outbound_ip" {
  description = "The one address AKS reaches out from."
  value       = azurerm_public_ip.aks_outbound.ip_address
  sensitive   = true
}

output "rancher_public_ip" {
  description = "The Rancher host's address."
  value       = azurerm_public_ip.rancher.ip_address
  sensitive   = true
}

output "rancher_vm_name" {
  description = "The Rancher host, for `az vm run-command`."
  value       = azurerm_linux_virtual_machine.rancher.name
}

output "grafana_name" {
  description = "The Azure Managed Grafana workspace."
  value       = azurerm_dashboard_grafana.lab.name
}

output "grafana_endpoint" {
  description = "The Grafana workspace's URL."
  value       = azurerm_dashboard_grafana.lab.endpoint
}

output "read_server_fqdn" {
  description = "The read server's address (LC19). It answers 401 to anything but the tool gateway."
  value       = azapi_resource.read_server.output.properties.configuration.ingress.fqdn
}

# The lab half of what tools/skeleton/verify.py reads; the permanent layer's
# output of the same name has the other half.
output "verify_configuration" {
  description = "Settings for the skeleton verification: the read server's address and resource ID, and the cluster Rancher knows the lab cluster by. Names and IDs, never a secret."
  sensitive   = true
  value = {
    read_server_url         = "https://${azapi_resource.read_server.output.properties.configuration.ingress.fqdn}/mcp"
    read_server_resource_id = azapi_resource.read_server.id
    rancher_cluster_name    = azurerm_kubernetes_cluster.lab.name
  }
}
