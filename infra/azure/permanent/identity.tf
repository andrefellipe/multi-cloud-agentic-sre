# The Rancher host's identity (LC17). It lives here, not in the lab layer, so
# that it and its roles survive every rebuild. Every role assignment is scoped
# to one resource, written as a direct reference (SD-1, REQ-102.1;
# tools/ci/check_plan.py).

resource "azurerm_user_assigned_identity" "rancher_host" {
  name                = "id-rancher-host"
  resource_group_name = azurerm_resource_group.permanent.name
  location            = local.location
  tags                = local.tags
}

# Import the certificate rancher-tls after an issue or a renewal.
resource "azurerm_role_assignment" "rancher_host_certificates_officer" {
  scope                = azurerm_key_vault.rancher.id
  role_definition_name = "Key Vault Certificates Officer"
  principal_id         = azurerm_user_assigned_identity.rancher_host.principal_id
  principal_type       = "ServicePrincipal"
}

# Read the certificate's private key through its secret, read the break-glass
# password, write the ACME account key.
resource "azurerm_role_assignment" "rancher_host_secrets_officer" {
  scope                = azurerm_key_vault.rancher.id
  role_definition_name = "Key Vault Secrets Officer"
  principal_id         = azurerm_user_assigned_identity.rancher_host.principal_id
  principal_type       = "ServicePrincipal"
}

# Answer the DNS-01 challenge in the child zone, with TXT records only. On the
# zone, not on one record set: dns.tf says why.
resource "azurerm_role_assignment" "rancher_host_dns_txt_writer" {
  scope              = azurerm_dns_zone.lab.id
  role_definition_id = azurerm_role_definition.dns_txt_writer.role_definition_resource_id
  principal_id       = azurerm_user_assigned_identity.rancher_host.principal_id
  principal_type     = "ServicePrincipal"
}
