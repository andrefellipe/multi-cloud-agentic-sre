# Terraform and provider pins for the budget's own root (REQ-112.2, BR6.1;
# u3's infrastructure-specification.md, "The budget's place").
#
# This root holds only budgets, so that no teardown can remove them: the US$200
# budget and, from u3's PR 5 until its PR 16, the US$1 test budget. No command
# of the lab tool plans it, and only you plan or apply it, with
# tools/tf.sh budget. It declares only the provider it uses, azurerm, at the
# exact version every root under infra/azure pins. .terraform.lock.hcl is
# committed with the linux_amd64 (CI) and darwin_arm64 (your Mac) hashes, the
# same as the permanent root's. Change the version in every root together, then
# run `terraform providers lock -platform=linux_amd64 -platform=darwin_arm64`.
#
# The state account's name is not in Git. tools/tf.sh, and the terraform
# workflow from the TFSTATE_STORAGE_ACCOUNT secret of its environment, pass it
# at init: -backend-config=storage_account_name=<name>. The state is a third file
# beside the other two in rg-sre-lab-state, which no teardown touches.

terraform {
  required_version = "~> 1.17.1"

  required_providers {
    azurerm = {
      source  = "hashicorp/azurerm"
      version = "5.15.0"
    }
  }

  backend "azurerm" {
    resource_group_name = "rg-sre-lab-state"
    container_name      = "tfstate"
    key                 = "budget.tfstate"
    use_azuread_auth    = true
  }
}
