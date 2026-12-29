# Where the demo's telemetry lands, and the alert rules on it (plan Step 17;
# LC12, LC13; monitoring-design.md). All of it is permanent, so the alert rules
# and the history survive a teardown. The lab layer attaches the cluster to the
# data collection rule and gives Grafana its reader roles; nothing here refers
# to the lab layer (SC-5).
#
# The pipeline's own evidence goes to appi-sre-lab, and its operations alerts
# to ag-ops (plan Step 28). Of those alerts only "Dead letters waiting" exists
# so far. Still to come, with what they watch: Failed alert deliveries, once
# the intake's request telemetry has been seen on the live app; the alerts on
# the pipeline's own metrics (Intake errors, Ledger failures, Start failures,
# Slow record), which need the telemetry port of PR 5; Model call failures and
# Slow session, with the agent session of PR 5; and the two guards "Too many
# series" and "Demo log volume". u3's lab stop job adds four log search rules
# of its own, also to ag-ops, in lab_stop_alerts.tf.

# --- Logs and traces (REQ-024, REQ-130.2) ---------------------------------------

# Entra-only: nothing writes to the workspace with its shared keys. Application
# Insights writes to it as a workspace-based resource.
resource "azurerm_log_analytics_workspace" "lab" {
  name                = "log-sre-lab"
  resource_group_name = azurerm_resource_group.permanent.name
  location            = local.location
  sku                 = "PerGB2018"
  retention_in_days   = 30

  # The cap on everything the workspace takes in a day, the demo's telemetry
  # and, from plan Step 28, the pipeline's. The design expects about 3 GB a
  # month, 0.1 GB a day. At 0.5 GB the workspace stops taking billable data
  # until the next day, so the worst month is 15 GB: 10 GB over the free 5.
  daily_quota_gb = 0.5

  local_authentication_enabled = false

  tags = local.tags
}

# The demo's logs and traces, apart from the pipeline's own evidence in
# appi-sre-lab. Local authentication stays on, so the resource's connection
# string works as a credential: the Collector's azure_monitor exporter signs in
# with it (ADR-0016). A keyless path exists on paper: the exporter's
# AUTHENTICATION.md (contrib v0.163.0) shows `auth: { authenticator: azureauth }`
# with the azureauth extension, which is beta and supports workload identity.
# It is unproven here: the same document also says the exporter needs a proxy
# for Entra sign-in, and the pod would need a client ID and the tenant ID
# delivered from outside Git. Trying it on the live lab is a follow-up; if it
# works, this turns to false.
#
# Until then the daily cap bounds what a leaked string can cost. The "Demo log
# volume" guard warns at 0.2 GB a day (monitoring-design.md); the cap is 0.3 GB,
# so the warning comes first, and it is under the workspace's 0.5 GB, so a
# flood of demo data cannot use up the pipeline's share. A leaked string could
# still add false demo data up to the cap, and nothing else.
resource "azurerm_application_insights" "demo" {
  name                 = "appi-sre-demo"
  resource_group_name  = azurerm_resource_group.permanent.name
  location             = local.location
  workspace_id         = azurerm_log_analytics_workspace.lab.id
  application_type     = "other"
  retention_in_days    = 30
  daily_data_cap_in_gb = 0.3

  local_authentication_enabled = true

  tags = local.tags
}

# The pipeline's own logs and traces: the four function apps and u3's lab stop
# job, the agent session and the tool gateway from PR 5 (LC12). The lab stop
# job's alert rules read them here (lab_stop_alerts.tf). Entra ID only: the connection
# string is an address, not a credential, and each writer's identity holds
# Monitoring Metrics Publisher on this one resource (functions.tf). It has no
# cap of its own: the workspace's 0.5 GB a day bounds it.
resource "azurerm_application_insights" "lab" {
  name                = "appi-sre-lab"
  resource_group_name = azurerm_resource_group.permanent.name
  location            = local.location
  workspace_id        = azurerm_log_analytics_workspace.lab.id
  application_type    = "other"
  retention_in_days   = 30

  local_authentication_enabled = false

  tags = local.tags
}

# --- Metrics (REQ-024, LC13) ------------------------------------------------------

# Managed Prometheus. Azure also creates a resource group of its own for the
# workspace (MA_amw-sre-lab_eastus2_managed) with a default endpoint and rule;
# they carry no tags and are not used.
resource "azurerm_monitor_workspace" "lab" {
  name                = "amw-sre-lab"
  resource_group_name = azurerm_resource_group.permanent.name
  location            = local.location

  public_network_access_enabled = true

  tags = local.tags
}

resource "azurerm_monitor_data_collection_endpoint" "prometheus" {
  name                = "dce-sre-lab"
  resource_group_name = azurerm_resource_group.permanent.name
  location            = local.location
  kind                = "Linux"

  tags = local.tags
}

# What the AKS managed Prometheus add-on follows once the lab layer associates
# the cluster with this rule: everything the add-on scrapes goes to the
# workspace, signed with the cluster's own identity. What it scrapes is set in
# Git, in platform/overlays/azure.
resource "azurerm_monitor_data_collection_rule" "prometheus" {
  name                        = "dcr-sre-lab-prometheus"
  resource_group_name         = azurerm_resource_group.permanent.name
  location                    = local.location
  kind                        = "Linux"
  data_collection_endpoint_id = azurerm_monitor_data_collection_endpoint.prometheus.id
  description                 = "Managed Prometheus metrics from the lab's AKS cluster to amw-sre-lab."

  data_sources {
    prometheus_forwarder {
      name    = "PrometheusDataSource"
      streams = ["Microsoft-PrometheusMetrics"]
    }
  }

  destinations {
    monitor_account {
      name               = "MonitoringAccount"
      monitor_account_id = azurerm_monitor_workspace.lab.id
    }
  }

  data_flow {
    streams      = ["Microsoft-PrometheusMetrics"]
    destinations = ["MonitoringAccount"]
  }

  tags = local.tags
}

# --- The pipeline's input (LC13, contract C1, BR8.7) -------------------------------

locals {
  # The receivers of ag-lab-alerts: a name and the URL Azure Monitor calls. The
  # name is also the key of the receiver's app registration (entra.tf). The
  # route is the intake function's own (agents/functions/intake).
  lab_alert_webhooks = {
    intake = "https://${module.function_app["intake"].host_name}/api/alerts"
  }

  # The name the notifier knows the dead-letter alert by: it reads the queue
  # counts from that alert's notification only (DEAD_LETTER_ALERT_RULE).
  dead_letter_alert_name = "Dead letters waiting"

  # The demo's alert rules, kept in Git beside the bundles and read here,
  # because Azure Monitor evaluates Prometheus rules in the workspace, not in
  # the cluster (logical-components.md). promtool tests the same file
  # (platform/alerts/tests/).
  demo_alert_rule_groups = {
    for group in yamldecode(file("${path.module}/../../../platform/alerts/demo-fault.yaml")).groups :
    group.name => group
  }

  # Azure Monitor's severity for each value of a rule's `severity` label.
  alert_severity = {
    critical = 0
    error    = 1
    warning  = 2
    info     = 3
  }

  # A Prometheus duration of hours, minutes and seconds, such as 1m or 1m30s.
  # "PT" and the upper-cased duration is then the ISO 8601 form Azure takes.
  simple_duration = "^([0-9]+h)?([0-9]+m)?([0-9]+s)?$"
}

# Called by the demo's Prometheus rule groups only. It carries no email, so a
# demo alert never pages you: it goes to the intake function, and so to the
# agent.
resource "azurerm_monitor_action_group" "lab_alerts" {
  name                = "ag-lab-alerts"
  resource_group_name = azurerm_resource_group.permanent.name
  short_name          = "lab-alerts"

  # A secure webhook: Azure Monitor signs in to Entra ID as its own service
  # principal and sends a token for the receiver's app registration, the only
  # holder of that registration's role (SD-2, entra.tf).
  dynamic "webhook_receiver" {
    for_each = local.lab_alert_webhooks

    content {
      name                    = webhook_receiver.key
      service_uri             = webhook_receiver.value
      use_common_alert_schema = true

      aad_auth {
        object_id      = azuread_application.webhook[webhook_receiver.key].object_id
        identifier_uri = azuread_application_identifier_uri.webhook[webhook_receiver.key].identifier_uri
        tenant_id      = data.azurerm_client_config.current.tenant_id
      }
    }
  }

  tags = local.tags
}

# One rule group per group of the rules file, evaluated on the whole workspace,
# so one rule serves every cluster that writes to it. Each alert carries the
# five labels of contract C1 (BR8.7): alertname, set here from the rule's name
# as Prometheus itself does; severity and service, set in the file; cluster and
# cloud, kept from the series by the rule's `by (cluster, cloud)`.
resource "azurerm_monitor_alert_prometheus_rule_group" "demo" {
  for_each = local.demo_alert_rule_groups

  name                = each.key
  resource_group_name = azurerm_resource_group.permanent.name
  location            = local.location
  description         = "Demo alert rules from platform/alerts/demo-fault.yaml."
  scopes              = [azurerm_monitor_workspace.lab.id]
  interval            = "PT${upper(each.value.interval)}"
  rule_group_enabled  = true

  dynamic "rule" {
    for_each = each.value.rules

    content {
      alert      = rule.value.alert
      expression = trimspace(rule.value.expr)
      for        = "PT${upper(rule.value.for)}"
      severity   = local.alert_severity[rule.value.labels.severity]
      enabled    = true

      labels      = merge(rule.value.labels, { alertname = rule.value.alert })
      annotations = try(rule.value.annotations, {})

      action {
        action_group_id = azurerm_monitor_action_group.lab_alerts.id
      }

      # A recovered service resolves the alert, and the action group says so.
      alert_resolution {
        auto_resolved   = true
        time_to_resolve = "PT5M"
      }
    }
  }

  tags = local.tags

  lifecycle {
    precondition {
      condition = alltrue(concat(
        [can(regex(local.simple_duration, each.value.interval)) && each.value.interval != ""],
        [for rule in each.value.rules : can(regex(local.simple_duration, rule.for)) && rule.for != ""],
      ))
      error_message = "In platform/alerts/demo-fault.yaml, write each interval and each for as hours, minutes and seconds, such as 1m or 1m30s."
    }

    precondition {
      condition     = alltrue([for rule in each.value.rules : contains(keys(local.alert_severity), rule.labels.severity)])
      error_message = "In platform/alerts/demo-fault.yaml, a rule's severity label is one of critical, error, warning and info."
    }
  }
}

# --- The pipeline's own health (LC10, REQ-140.2; monitoring-design.md) --------------

# Called by the operations alert rules only: the notifier turns the alert into
# a Slack notice, and you get an email, so a notice that Slack loses still
# reaches you. Your address comes from the App Configuration store when you
# plan; it is never in Git.
resource "azurerm_monitor_action_group" "ops" {
  name                = "ag-ops"
  resource_group_name = azurerm_resource_group.permanent.name
  short_name          = "ops"

  # A secure webhook, as on ag-lab-alerts, with the notifier's registration.
  webhook_receiver {
    name                    = "notifier"
    service_uri             = "https://${module.function_app["notifier"].host_name}/api/notify"
    use_common_alert_schema = true

    aad_auth {
      object_id      = azuread_application.webhook["notifier"].object_id
      identifier_uri = azuread_application_identifier_uri.webhook["notifier"].identifier_uri
      tenant_id      = data.azurerm_client_config.current.tenant_id
    }
  }

  email_receiver {
    name                    = "operator"
    email_address           = var.operator_email
    use_common_alert_schema = true
  }

  tags = local.tags
}

# A message that used its three deliveries, or outlived its day, waits in a
# dead-letter sub-queue until you replay it (tools/lab/replay_dead_letters.py).
# Split by entity, so the notification says which queue and how many. Checked
# every minute over one minute; no data means no dead letter and does not
# fire; the alert resolves by itself once the sub-queues are empty again.
resource "azurerm_monitor_metric_alert" "dead_letters_waiting" {
  name                = local.dead_letter_alert_name
  resource_group_name = azurerm_resource_group.permanent.name
  description         = "A message is waiting in a dead-letter sub-queue of alerts or session-starts (REQ-140.2)."
  scopes              = [azurerm_servicebus_namespace.lab.id]
  severity            = 1
  enabled             = true
  frequency           = "PT1M"
  window_size         = "PT1M"
  auto_mitigate       = true

  criteria {
    metric_namespace = "Microsoft.ServiceBus/namespaces"
    metric_name      = "DeadletteredMessages"
    aggregation      = "Maximum"
    operator         = "GreaterThanOrEqual"
    threshold        = 1

    dimension {
      name     = "EntityName"
      operator = "Include"
      values   = ["*"]
    }
  }

  action {
    action_group_id = azurerm_monitor_action_group.ops.id
  }

  tags = local.tags
}
