# The two Key Vaults (infrastructure-specification.md, "Secrets in Key Vault";
# REQ-103.1, SD-5). Terraform creates the vaults and the role assignments, and
# no secret, key or certificate in them, so no secret value ever reaches
# Terraform state, which the CI plan identity can read.
#
# Access is by Azure RBAC only. The public endpoint stays on: the control is
# identity, not network (PD-3). The coding agent's read-only identity holds no
# data-plane role on either vault (REQ-013.1).

# Workload secrets: slack-webhook-url, rancher-agent-token,
# rancher-entra-client-secret and, if the repository is private, fleet-deploy-key.
# Each workload's read role is scoped to its one secret, in the PR that adds
# the workload.
resource "azurerm_key_vault" "lab" {
  name                = "kv-sre-lab-${local.name_suffix}"
  resource_group_name = azurerm_resource_group.permanent.name
  location            = local.location
  tenant_id           = data.azurerm_client_config.current.tenant_id
  sku_name            = "standard"

  rbac_authorization_enabled    = true
  soft_delete_retention_days    = 7
  purge_protection_enabled      = true
  public_network_access_enabled = true

  tags = local.tags
}

# The Rancher host's objects only: the certificate rancher-tls, and the secrets
# acme-account-key and rancher-bootstrap-password. A vault of its own, so that
# the host's officer roles at vault scope reach no workload secret.
resource "azurerm_key_vault" "rancher" {
  name                = "kv-sre-rancher-${local.name_suffix}"
  resource_group_name = azurerm_resource_group.permanent.name
  location            = local.location
  tenant_id           = data.azurerm_client_config.current.tenant_id
  sku_name            = "standard"

  rbac_authorization_enabled    = true
  soft_delete_retention_days    = 7
  purge_protection_enabled      = true
  public_network_access_enabled = true

  tags = local.tags
}

# You write the secrets that are yours to write, and the Rancher configuration
# script reads and writes as you (tools/lab/configure_rancher_azure.py).
resource "azurerm_role_assignment" "operator_secrets_officer_lab" {
  scope                = azurerm_key_vault.lab.id
  role_definition_name = "Key Vault Secrets Officer"
  principal_id         = var.operator_object_id
  principal_type       = "User"
}

# On the Rancher vault you need the break-glass password, which the
# configuration script also signs in with.
resource "azurerm_role_assignment" "operator_secrets_officer_rancher" {
  scope                = azurerm_key_vault.rancher.id
  role_definition_name = "Key Vault Secrets Officer"
  principal_id         = var.operator_object_id
  principal_type       = "User"
}
