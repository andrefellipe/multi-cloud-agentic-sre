# REQ-130: an Azure budget of US$200 a month on the lab subscription, covering
# the lab and the Claude calls, with alerts to you at 50%, 80% and 100% of
# actual spend, and one more when Azure forecasts that the month will end over
# the budget, which arrives while there is still time to act. A budget alerts;
# it stops nothing. A budget has no tags.
#
# The budget lives in this root of its own so that it outlives every teardown,
# the full teardown included (u3, BR6.1, REQ-026.2): no command of the lab tool
# plans this root. It was made by infra/azure/permanent and moved here unchanged
# by u3's PR 4: the permanent root forgot it with a `removed` block
# (destroy = false), and an `import` block here took it over. PR 5 removed that
# block once the import was applied, because it made a plan fail in a
# subscription that has no budget yet. So in an empty subscription this root
# creates the budget. Where the budget exists in Azure but not in this root's
# state, the apply refuses to create it, since the provider checks first, and
# it has to be imported again.

data "azurerm_subscription" "current" {}

locals {
  # The four alerts that both budgets below send, as u1 built them (BR6.2): at
  # 50%, 80% and 100% of actual spend, and the early warning when the month's
  # forecast reaches the budget, which shows a lab left running days before the
  # 80% alert does. Each budget names its recipient, var.operator_email, as
  # u1's budget did.
  budget_alerts = [
    { threshold = 50, threshold_type = "Actual" },
    { threshold = 80, threshold_type = "Actual" },
    { threshold = 100, threshold_type = "Actual" },
    { threshold = 100, threshold_type = "Forecasted" },
  ]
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
    for_each = local.budget_alerts

    content {
      enabled        = true
      threshold      = notification.value.threshold
      threshold_type = notification.value.threshold_type
      operator       = "GreaterThanOrEqualTo"
      contact_emails = [var.operator_email]
    }
  }

  lifecycle {
    # Azure fills in an end date ten years out.
    ignore_changes = [time_period[0].end_date]
  }
}

# BR6.3, W8: the US$1 test budget, which proves that the budget's emails reach
# you. It is the budget above in everything but its name and amount: the same
# time grain, start date, alerts and recipient, which
# tests/u3/test_budget_root_wiring.py holds equal line by line. A month's real
# spend crosses its thresholds within a day or two. US$1 is the least amount the
# provider accepts. Azure creates a monthly budget whose start date has passed
# only within that month, so it is applied before the month ends (u3 runbook,
# rollout step 5).
#
# It exists only until PR 16 (chore/REQ-130-remove-test-budget) removes it,
# once you have confirmed its emails, or after 7 days.
resource "azurerm_consumption_budget_subscription" "test" {
  name            = "budget-sre-lab-test"
  subscription_id = data.azurerm_subscription.current.id
  amount          = 1
  time_grain      = "Monthly"

  time_period {
    start_date = var.budget_start_date
  }

  dynamic "notification" {
    for_each = local.budget_alerts

    content {
      enabled        = true
      threshold      = notification.value.threshold
      threshold_type = notification.value.threshold_type
      operator       = "GreaterThanOrEqualTo"
      contact_emails = [var.operator_email]
    }
  }

  lifecycle {
    # Azure fills in an end date ten years out.
    ignore_changes = [time_period[0].end_date]
  }
}
