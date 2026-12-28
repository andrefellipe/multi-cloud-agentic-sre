# REQ-130: an Azure budget of US$200 a month on the lab subscription, covering
# the lab and the Claude calls, with alerts to you at 50%, 80% and 100% of
# actual spend, and one more when Azure forecasts that the month will end over
# the budget, which arrives while there is still time to act. A budget alerts;
# it stops nothing. A budget has no tags.
#
# The budget lives in this root of its own so that it outlives every teardown,
# the full teardown included (u3, BR6.1, REQ-026.2): no command of the lab tool
# plans this root. It was made by infra/azure/permanent and moved here unchanged.
# The permanent root forgets it with a `removed` block (destroy = false), and
# the `import` block below takes it over. Apply the permanent root first, then
# this one: in between, the budget is in Azure and in no state, so nothing can
# delete it. The other order would leave it in two states for a while.

data "azurerm_subscription" "current" {}

# Known at plan time: the data source depends on nothing. Once the budget is in
# this root's state, Terraform skips the block.
import {
  to = azurerm_consumption_budget_subscription.lab
  id = "${data.azurerm_subscription.current.id}/providers/Microsoft.Consumption/budgets/budget-sre-lab"
}

resource "azurerm_consumption_budget_subscription" "lab" {
  name            = "budget-sre-lab"
  subscription_id = data.azurerm_subscription.current.id
  amount          = var.budget_amount_usd
  time_grain      = "Monthly"

  time_period {
    start_date = var.budget_start_date
  }

  dynamic "notification" {
    for_each = toset([50, 80, 100])

    content {
      enabled        = true
      threshold      = notification.value
      threshold_type = "Actual"
      operator       = "GreaterThanOrEqualTo"
      contact_emails = [var.operator_email]
    }
  }

  # The early warning: the month's forecast reaches the budget. A lab left
  # running shows up here days before the 80% alert on actual spend.
  notification {
    enabled        = true
    threshold      = 100
    threshold_type = "Forecasted"
    operator       = "GreaterThanOrEqualTo"
    contact_emails = [var.operator_email]
  }

  lifecycle {
    # Azure fills in an end date ten years out.
    ignore_changes = [time_period[0].end_date]
  }
}
