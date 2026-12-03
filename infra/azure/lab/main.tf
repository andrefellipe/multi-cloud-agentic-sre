# The lab layer on Azure (plan Step 11; LC15 to LC17): the virtual network, AKS,
# the Rancher host and Azure Managed Grafana. Everything here bills by the hour;
# you create it for a session and destroy it after (REQ-131.1).
#
# It reads the permanent layer's outputs and nothing in the permanent layer
# refers to it (SC-5). Later PRs add to it: the data collection rule association
# for AKS and Grafana's reader roles (PR 3).

data "azurerm_client_config" "current" {}

# The permanent layer's outputs, from its state in the same storage account.
data "terraform_remote_state" "permanent" {
  backend = "azurerm"

  config = {
    resource_group_name  = "rg-sre-lab-state"
    storage_account_name = var.state_storage_account_name
    container_name       = "tfstate"
    key                  = "permanent.tfstate"
    use_azuread_auth     = true
  }
}

locals {
  permanent = data.terraform_remote_state.permanent.outputs
}

resource "azurerm_resource_group" "lab" {
  name     = "rg-sre-lab-env"
  location = local.location
  tags     = local.tags
}
