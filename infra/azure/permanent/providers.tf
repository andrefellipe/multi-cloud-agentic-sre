# The subscription and tenant come from the environment (ARM_SUBSCRIPTION_ID,
# ARM_TENANT_ID), set by tools/tf.sh on your terminal and by the terraform
# workflow in CI. Neither is written in Git.

provider "azurerm" {
  features {}

  # The CI plan identity is read-only and cannot register resource providers,
  # so Terraform never tries to. infra/azure/bootstrap.sh registers the ones the
  # two layers use.
  resource_provider_registrations = "none"
  storage_use_azuread             = true
}

provider "azuread" {}

# azapi is pinned here with the other two (plan Step 10). It declares the
# function apps (modules/function_app says why) and, from plan Step 33, the
# Foundry resource and the Claude deployments.
provider "azapi" {}

locals {
  # REQ-131.1, SC-5: every resource carries this map. Nothing here bills by the
  # hour, and teardown never touches it.
  tags = {
    project           = "sre-lab"
    layer             = "permanent"
    "teardown-policy" = "keep"
    unit              = "u1"
  }

  location = "eastus2"
}
