# REQ-130's US$200 budget lives in its own root, infra/azure/budget, since u3
# (BR6.1, REQ-026.2): destroying this root to pause the project would have
# deleted it, and the budget must outlive every teardown, the full teardown
# included.
#
# This block makes Terraform forget the budget and leave it in Azure. Apply this
# root first, then the budget root, whose `import` block takes the budget over.
# In between, the budget is in Azure and in no state, so nothing can delete it.
# The other order would leave it in two states for a while, and a full teardown
# in that gap would delete it. Once this root has been applied, the block only
# says why the budget is not here.

removed {
  from = azurerm_consumption_budget_subscription.lab

  lifecycle {
    destroy = false
  }
}
