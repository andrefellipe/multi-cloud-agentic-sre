# The lab stop job's alert rules, AR-1 to AR-4 (u3; monitoring-design.md,
# "Alerts"; observability-design.md LOD-4; REQ-131.15, REQ-131.16, REQ-130.5).
#
# Four log search rules on log-sre-lab, where the workspace-based appi-sre-lab
# writes the job's invocations (AppRequests) and events (AppTraces), beside the
# workspace's own operation log (_LogOperation). Each names the job's app
# through the module, as the app names its telemetry (its site's name), and
# takes its numbers from the settings file, so no value is written twice.
#
# Each fires when its query returns a row, and notifies ag-ops: its email
# reaches you, and the notifier admits the notice through its second
# ALERT_RULE_ID_PREFIXES prefix (functions.tf), then drops it, since contract
# C7 allows only the dead-letter template in Phase 1. Each description is
# fixed text with no run data (LOD-4), and the rules have no dimensions, so no
# record's text reaches a notice. No rule has an identity, as in Microsoft's
# examples of these rules.
#
# Azure takes a mute only on a rule that does not resolve itself, so AR-3 and
# AR-4 are stateless. The design writes their 24-hour mute PT24H; the provider
# takes PT1H to PT6H, P1D or P2D for it, so 24 hours is written P1D.

locals {
  # AR-4 repeats its notice every notices.repeat_every_hours, in the provider's
  # form for a mute: whole days as P<n>D, hours as PT<n>H.
  lab_reminder_mute = (
    local.lab_operations.notices.repeat_every_hours % 24 == 0
    ? "P${local.lab_operations.notices.repeat_every_hours / 24}D"
    : "PT${local.lab_operations.notices.repeat_every_hours}H"
  )

  # The stopped lab's daily cost, from the settings file: an estimate in US
  # dollars until the cost query of LOD-6 settles it.
  lab_stopped_daily_cost = format(
    "US$%.2f to US$%.2f",
    local.lab_operations.costs.stopped_lab_daily_usd.low,
    local.lab_operations.costs.stopped_lab_daily_usd.high,
  )
}

# AR-1: a run of the job failed.
resource "azurerm_monitor_scheduled_query_rules_alert_v2" "lab_stop_failed" {
  name                = "Lab stop job failed"
  resource_group_name = azurerm_resource_group.permanent.name
  location            = local.location
  description         = "A run of the lab stop job failed in the last hour (REQ-131.15). A running lab may not have been stopped. The run's record, when the run could write one, holds its error code: python3 tools/lab/labctl.py status shows it. The alert resolves itself after an hour with no failed run."
  scopes              = [azurerm_log_analytics_workspace.lab.id]
  severity            = 2
  enabled             = true

  window_duration         = "PT1H"
  evaluation_frequency    = "PT15M"
  auto_mitigation_enabled = true

  criteria {
    query                   = <<-KQL
      AppRequests
      | where AppRoleName =~ "${module.function_app["labstop"].name}"
      | where Success == false
    KQL
    time_aggregation_method = "Count"
    operator                = "GreaterThan"
    threshold               = 0

    failing_periods {
      minimum_failing_periods_to_trigger_alert = 1
      number_of_evaluation_periods             = 1
    }
  }

  action {
    action_groups = [azurerm_monitor_action_group.ops.id]
  }

  tags = merge(local.tags, { unit = "u3" })
}

# AR-2: the job has not run for 2 hours, unless the workspace's daily cap
# stopped data in the last day, which AR-3 tells you. A count without `by`
# returns one row, 0 included, so the query sees "no run". The window is a day
# because the guard looks back 24 hours; the runs are counted over 2.
resource "azurerm_monitor_scheduled_query_rules_alert_v2" "lab_stop_not_running" {
  name                = "Lab stop job not running"
  resource_group_name = azurerm_resource_group.permanent.name
  location            = local.location
  description         = "The lab stop job has not run for 2 hours, and the workspace's daily cap was not reached in the last day (REQ-131.16). Until it runs again, nothing stops a running lab. Look at the stop job's function app in rg-sre-lab: whether its timer is disabled, or its package missing (tools/deploy/functions.md). The alert resolves itself once the job runs again."
  scopes              = [azurerm_log_analytics_workspace.lab.id]
  severity            = 1
  enabled             = true

  window_duration         = "P1D"
  evaluation_frequency    = "PT30M"
  auto_mitigation_enabled = true

  criteria {
    query                   = <<-KQL
      let capEvents = toscalar(_LogOperation
          | where TimeGenerated > ago(24h)
          | where Category =~ "Ingestion" and Detail contains "OverQuota"
          | count);
      AppRequests
      | where TimeGenerated > ago(2h)
      | where AppRoleName =~ "${module.function_app["labstop"].name}"
      | summarize runs = count()
      | where runs == 0 and capEvents == 0
    KQL
    time_aggregation_method = "Count"
    operator                = "GreaterThan"
    threshold               = 0

    failing_periods {
      minimum_failing_periods_to_trigger_alert = 1
      number_of_evaluation_periods             = 1
    }
  }

  action {
    action_groups = [azurerm_monitor_action_group.ops.id]
  }

  tags = merge(local.tags, { unit = "u3" })
}

# AR-3: the workspace's daily cap was reached: the query Microsoft documents
# for alerting on it. The operation log takes no ingestion charge, so its event
# arrives while the cap holds. The 30-minute window over a 15-minute cadence
# catches an event that lands late; the mute gives one notice a day.
#
# The design names the rule "Lab notices held back: daily cap reached". Azure
# refuses a colon in this resource's name, so the name has a dash instead.
resource "azurerm_monitor_scheduled_query_rules_alert_v2" "lab_notices_held_back" {
  name                = "Lab notices held back - daily cap reached"
  resource_group_name = azurerm_resource_group.permanent.name
  location            = local.location
  description         = "The workspace log-sre-lab reached its daily cap (REQ-131.16). Until the cap resets, the lab's notices are held back: a failed or missing run of the lab stop job, and the stopped-lab reminder, raise no notice. Status still reads the job's run records: python3 tools/lab/labctl.py status."
  scopes              = [azurerm_log_analytics_workspace.lab.id]
  severity            = 2
  enabled             = true

  window_duration                   = "PT30M"
  evaluation_frequency              = "PT15M"
  auto_mitigation_enabled           = false
  mute_actions_after_alert_duration = "P1D"

  criteria {
    query                   = <<-KQL
      _LogOperation
      | where Category =~ "Ingestion"
      | where Detail contains "OverQuota"
    KQL
    time_aggregation_method = "Count"
    operator                = "GreaterThan"
    threshold               = 0

    failing_periods {
      minimum_failing_periods_to_trigger_alert = 1
      number_of_evaluation_periods             = 1
    }
  }

  action {
    action_groups = [azurerm_monitor_action_group.ops.id]
  }

  tags = merge(local.tags, { unit = "u3" })
}

# AR-4: the newest event of the job in the last 2 hours says the lab is
# stopped, and has been for notices.stopped_after_hours or more. Azure stores
# each event attribute as text, hence todouble. The message and attribute
# names are the job's own (agents/telemetry.py, LAB_STOP_RUN_MESSAGE and
# Telemetry.lab_stop_run), which tests/u3 holds this query to.
resource "azurerm_monitor_scheduled_query_rules_alert_v2" "lab_left_stopped" {
  name                = "Lab left stopped"
  resource_group_name = azurerm_resource_group.permanent.name
  location            = local.location
  description         = "The lab has been stopped for ${local.lab_operations.notices.stopped_after_hours} hours or more (REQ-130.5). A stopped lab still costs about ${local.lab_stopped_daily_cost} a day, an estimate in US dollars from infra/azure/lab-operations.json. If you do not need it, tear it down: python3 tools/lab/labctl.py teardown. This notice comes again every ${local.lab_operations.notices.repeat_every_hours} hours while the lab stays stopped."
  scopes              = [azurerm_log_analytics_workspace.lab.id]
  severity            = 3
  enabled             = true

  window_duration                   = "PT2H"
  evaluation_frequency              = "PT1H"
  auto_mitigation_enabled           = false
  mute_actions_after_alert_duration = local.lab_reminder_mute

  criteria {
    query                   = <<-KQL
      AppTraces
      | where TimeGenerated > ago(2h)
      | where AppRoleName =~ "${module.function_app["labstop"].name}" and Message == "lab-stop-run"
      | top 1 by TimeGenerated desc
      | where tostring(Properties.labState) == "stopped"
      | where todouble(Properties.hoursStopped) >= ${local.lab_operations.notices.stopped_after_hours}
    KQL
    time_aggregation_method = "Count"
    operator                = "GreaterThan"
    threshold               = 0

    failing_periods {
      minimum_failing_periods_to_trigger_alert = 1
      number_of_evaluation_periods             = 1
    }
  }

  action {
    action_groups = [azurerm_monitor_action_group.ops.id]
  }

  tags = merge(local.tags, { unit = "u3" })

  lifecycle {
    precondition {
      condition     = contains([1, 2, 3, 4, 5, 6, 24, 48], local.lab_operations.notices.repeat_every_hours)
      error_message = "In infra/azure/lab-operations.json, notices.repeat_every_hours is 1 to 6, 24 or 48: the mutes Azure takes on a log search alert rule."
    }
  }
}
