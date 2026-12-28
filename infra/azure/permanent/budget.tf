# REQ-130's US$200 budget lives in its own root, infra/azure/budget, since u3
# (BR6.1, REQ-026.2): destroying this root to pause the project would have
# deleted it, and the budget must outlive every teardown, the full teardown
# included.
#
# This block made Terraform forget the budget and leave it in Azure. This root
# was applied first, then the budget root, whose `import` block took the budget
# over (u3's PR 4, applied on 2026-12-28; PR 5 removed that `import` block). In
# between, the budget was in Azure and in no state, so nothing could delete it.
# The other order would have left it in two states for a while, and a full
# teardown in that gap would have deleted it. Now the block only says why the
# budget is not here.

removed {
  from = azurerm_consumption_budget_subscription.lab

  lifecycle {
    destroy = false
  }
}
