# The subscription and tenant come from the environment (ARM_SUBSCRIPTION_ID,
# ARM_TENANT_ID), set by tools/tf.sh on your terminal and by the terraform
# workflow in CI. Neither is written in Git.

provider "azurerm" {
  features {}

  # The CI plan identity is read-only and cannot register resource providers,
  # so Terraform never tries to.
  resource_provider_registrations = "none"
}

locals {
  # REQ-131.1, SC-5: the tag map of this root, as each root has its own. A
  # budget takes no tags (the provider's consumption budgets have no tags
  # argument), so no resource here carries it today. Any resource this root
  # gains that takes tags sets `tags = local.tags`, as in the other roots.
  tags = {
    project           = "sre-lab"
    layer             = "budget"
    "teardown-policy" = "keep"
    unit              = "u3"
  }
}
