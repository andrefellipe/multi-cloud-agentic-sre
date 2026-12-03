# REQ-130: an Azure budget of US$200 a month on the lab subscription, covering
# the lab and the Claude calls, with alerts to you at 50%, 80% and 100% of
# actual spend, and one more when Azure forecasts that the month will end over
# the budget, which arrives while there is still time to act. A budget alerts;
# it stops nothing. A budget has no tags.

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
