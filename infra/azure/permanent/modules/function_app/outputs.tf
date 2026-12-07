output "name" {
  description = "The function app's name: what a deployment is sent to."
  value       = azapi_resource.site.name
}

output "id" {
  description = "The function app's resource ID."
  value       = azapi_resource.site.id
}

output "host_name" {
  description = "The host name the app answers on."
  value       = azapi_resource.site.output.properties.defaultHostName
}

output "principal_id" {
  description = "The object ID of the app's identity: what a role is assigned to."
  value       = azurerm_user_assigned_identity.this.principal_id
}

output "client_id" {
  description = "The client ID of the app's identity: what an identity-based connection names."
  value       = azurerm_user_assigned_identity.this.client_id
}

output "storage_account_name" {
  description = "The app's host storage account."
  value       = azurerm_storage_account.host.name
}
