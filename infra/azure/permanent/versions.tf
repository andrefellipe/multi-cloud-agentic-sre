# Terraform and provider pins for the permanent layer (REQ-112.1, REQ-131.1, SD-9).
#
# Each provider is pinned to one exact version, the same in every root under
# infra/azure, and .terraform.lock.hcl is committed with the linux_amd64 (CI)
# and darwin_arm64 (your Mac) hashes. Change a version in every root together,
# then run `terraform providers lock -platform=linux_amd64 -platform=darwin_arm64`.
# Newest releases on the Terraform Registry on 2026-12-02: azurerm 5.15.0,
# azapi 2.14.0, azuread 3.10.0.
#
# The state account's name is not in Git. tools/tf.sh, and the terraform
# workflow from the TFSTATE_STORAGE_ACCOUNT variable of its environment, pass it
# at init: -backend-config=storage_account_name=<name>. infra/azure/bootstrap.sh
# creates the account and its container.

terraform {
  required_version = "~> 1.17.1"

  required_providers {
    azurerm = {
      source  = "hashicorp/azurerm"
      version = "5.15.0"
    }
    azapi = {
      source  = "azure/azapi"
      version = "2.14.0"
    }
    azuread = {
      source  = "hashicorp/azuread"
      version = "3.10.0"
    }
  }

  backend "azurerm" {
    resource_group_name = "rg-sre-lab-state"
    container_name      = "tfstate"
    key                 = "permanent.tfstate"
    use_azuread_auth    = true
  }
}
