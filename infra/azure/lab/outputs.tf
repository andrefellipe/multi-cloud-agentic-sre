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
