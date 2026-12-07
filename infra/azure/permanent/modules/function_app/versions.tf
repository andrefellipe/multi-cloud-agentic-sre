# The root pins every provider to one exact version (../../versions.tf). This
# file only says where each comes from: without it Terraform would look for
# azapi under hashicorp/.

terraform {
  required_providers {
    azurerm = {
      source = "hashicorp/azurerm"
    }
    azapi = {
      source = "azure/azapi"
    }
  }
}
