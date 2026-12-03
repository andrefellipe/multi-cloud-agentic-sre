# The subscription and tenant come from the environment (ARM_SUBSCRIPTION_ID,
# ARM_TENANT_ID), set by tools/tf.sh on your terminal and by the terraform
# workflow in CI. Neither is written in Git.

provider "azurerm" {
  features {
    virtual_machine {
      # Teardown removes the Rancher VM's disk with the VM (REQ-131.1).
      delete_os_disk_on_deletion = true
    }
  }

  # The CI plan identity is read-only and cannot register resource providers,
  # so Terraform never tries to. infra/azure/bootstrap.sh registers them.
  resource_provider_registrations = "none"
  storage_use_azuread             = true
}

# Signs in the same way, from the same environment variables.
provider "azapi" {}

locals {
  # REQ-131.1, SC-5: every resource carries this map. Everything here bills by
  # the hour and is removed at teardown.
  tags = {
    project           = "sre-lab"
    layer             = "lab"
    "teardown-policy" = "destroy"
    unit              = "u1"
  }

  # East US 2, where the Claude deployments are (ADR-0013). No availability
  # zones anywhere in this layer: Phase 0 hit zone restrictions, and a lab
  # needs no zone redundancy.
  location = "eastus2"
}
