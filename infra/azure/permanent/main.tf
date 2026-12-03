# The permanent layer of the lab on Azure (plan Step 10; infrastructure-specification.md,
# "Root modules and layers"). Everything here has no hourly charge, and teardown
# never touches it. The lab layer reads this layer's outputs; this layer never
# refers to the lab layer (SC-5).
#
# This PR holds the base: the resource group, the DNS child zone, the two Key
# Vaults, the Rancher host's identity, the Entra app registrations and the
# budget. Later PRs add to it: the Azure Monitor workspace, rule groups and
# action groups (PR 3); Service Bus, Cosmos DB and the function apps (PR 4); the
# Foundry resource, the registry and the tool gateway (PR 5).
#
# infra/azure/bootstrap.sh, not this root, creates the state storage, the App
# Configuration store and the CI plan identity.

data "azurerm_client_config" "current" {}

data "azurerm_subscription" "current" {}

locals {
  # Key Vault names are global. The suffix is derived from the subscription ID,
  # so it is stable, needs no extra provider, and reveals nothing.
  name_suffix = substr(sha256(data.azurerm_client_config.current.subscription_id), 0, 6)

  lab_zone_name    = "lab.${var.domain_name}"
  rancher_hostname = "rancher.${local.lab_zone_name}"
}

resource "azurerm_resource_group" "permanent" {
  name     = "rg-sre-lab"
  location = local.location
  tags     = local.tags
}
