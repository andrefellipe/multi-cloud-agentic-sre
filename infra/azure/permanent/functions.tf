# The pipeline's four function apps (plan Step 28; LC2a, LC2b, LC5, LC9, LC20;
# infrastructure-specification.md, resource and identity tables), and u3's
# lab stop job. Each is its own app with its own identity, plan and storage
# (modules/function_app), so each concurrency cap is its own (SC-1,
# REQ-130.3) and each identity holds only what its app needs (SD-1).
#
# Terraform creates the apps empty. Their code is deployed by you, from the
# packages tools/build/package.py builds (tools/deploy/functions.md).
#
# The settings are names, addresses and IDs, never a secret: every connection
# signs in as the app's identity. The names are the ones the code reads
# (agents/azure.py, agents/secure_webhook.py, agents/functions/).

locals {
  service_bus_host_name = "${azurerm_servicebus_namespace.lab.name}.servicebus.windows.net"

  # The secure webhook's checks (SD-2, agents/secure_webhook.py). A token of a
  # registration that asks for version 2 tokens names the client ID as its
  # audience; the application ID URI is listed too, which is what a version 1
  # token would carry.
  webhook_audience = {
    for key, name in local.webhook_receivers :
    key => "${azuread_application.webhook[key].client_id},${azuread_application_identifier_uri.webhook[key].identifier_uri}"
  }

  # Which alert rules each receiver takes a notification from: the demo's
  # Prometheus rule groups for the intake; for the notifier, the operations
  # metric alerts and the log search alerts (u3's lab stop rules,
  # lab_stop_alerts.tf); all only of this resource group. Prefixes, not the
  # rules' own IDs: a rule names its action group, and the action group names
  # the app. The webhook compares them in lower case (agents/secure_webhook.py).
  intake_rule_id_prefix       = "${azurerm_resource_group.permanent.id}/providers/Microsoft.AlertsManagement/prometheusRuleGroups/"
  notifier_rule_id_prefix     = "${azurerm_resource_group.permanent.id}/providers/Microsoft.Insights/metricAlerts/"
  notifier_log_rule_id_prefix = "${azurerm_resource_group.permanent.id}/providers/Microsoft.Insights/scheduledQueryRules/"

  function_apps = {
    # LC2a: answers Azure Monitor and puts the alert on the queue.
    intake = {
      http_concurrency    = 10
      service_bus_trigger = false
      settings = {
        SERVICE_BUS_NAMESPACE  = local.service_bus_host_name
        ALERTS_QUEUE           = azurerm_servicebus_queue.alerts.name
        ENTRA_TENANT_ID        = data.azurerm_client_config.current.tenant_id
        WEBHOOK_AUDIENCE       = local.webhook_audience["intake"]
        WEBHOOK_REQUIRED_ROLE  = local.webhook_role_value
        ALERT_RULE_ID_PREFIXES = local.intake_rule_id_prefix
        # A synchronous Python function runs on the worker's thread pool, whose
        # default size is Python's own (cores + 4). Named here so that ten
        # requests at once really run at once on a small instance (Microsoft,
        # "Improve throughput performance of Python apps in Azure Functions").
        PYTHON_THREADPOOL_THREAD_COUNT = "10"
      }
    }

    # LC2b and LC20: records each alert in the ledger, asks for the session
    # start, and sweeps for incidents that recovered.
    pipeline = {
      http_concurrency    = null
      service_bus_trigger = true
      settings = {
        SERVICE_BUS_NAMESPACE     = local.service_bus_host_name
        ALERTS_QUEUE              = azurerm_servicebus_queue.alerts.name
        SESSION_STARTS_QUEUE      = azurerm_servicebus_queue.session_starts.name
        ALERTS_MAX_DELIVERY_COUNT = tostring(azurerm_servicebus_queue.alerts.max_delivery_count)
        COSMOS_ENDPOINT           = azurerm_cosmosdb_account.ledger.endpoint
        COSMOS_DATABASE           = azurerm_cosmosdb_sql_database.sre.name
        COSMOS_CONTAINER          = azurerm_cosmosdb_sql_container.incidents.name
        # As for the intake: maxConcurrentCalls is 10 in the app's host.json.
        PYTHON_THREADPOOL_THREAD_COUNT = "10"
      }
    }

    # LC5: starts the agent session an incident asked for. Five at once at most
    # (host.json), which Python's default thread pool already covers. The two
    # HOSTED_AGENT_ settings stay empty, and every start is refused as not
    # connected, until the second apply knows the agent's identity and gives
    # the starter its role on the agent (hosted_agent.tf).
    starter = {
      http_concurrency    = null
      service_bus_trigger = true
      settings = {
        SESSION_STARTS_QUEUE          = azurerm_servicebus_queue.session_starts.name
        COSMOS_ENDPOINT               = azurerm_cosmosdb_account.ledger.endpoint
        COSMOS_DATABASE               = azurerm_cosmosdb_sql_database.sre.name
        COSMOS_CONTAINER              = azurerm_cosmosdb_sql_container.incidents.name
        HOSTED_AGENT_PROJECT_ENDPOINT = local.hosted_agent_ready ? local.foundry_project_endpoint : ""
        HOSTED_AGENT_NAME             = local.hosted_agent_ready ? local.hosted_agent_name : ""
      }
    }

    # LC9: turns an operations alert into a Slack notice, two at once at most.
    notifier = {
      http_concurrency    = 2
      service_bus_trigger = false
      settings = {
        KEY_VAULT_URL             = azurerm_key_vault.lab.vault_uri
        SLACK_WEBHOOK_SECRET_NAME = local.slack_webhook_secret_name
        ENTRA_TENANT_ID           = data.azurerm_client_config.current.tenant_id
        WEBHOOK_AUDIENCE          = local.webhook_audience["notifier"]
        WEBHOOK_REQUIRED_ROLE     = local.webhook_role_value
        ALERT_RULE_ID_PREFIXES    = join(",", [local.notifier_rule_id_prefix, local.notifier_log_rule_id_prefix])
        DEAD_LETTER_ALERT_RULE    = local.dead_letter_alert_name
        DEAD_LETTER_QUEUE_LABELS  = join(",", [azurerm_servicebus_queue.alerts.name, azurerm_servicebus_queue.session_starts.name])
      }
    }

    # u3: the lab stop job (LSD-1, REQ-131.3 to REQ-131.7). A timer, on the
    # hour, that stops the lab when nothing holds it up, and records each run
    # (agents/functions/labstop). One instance at most, the module's cap for
    # every app, so two runs never overlap (REQ-131.7). Its control-plane
    # roles are in lab_stop.tf, its data roles in cosmos.tf.
    labstop = {
      http_concurrency    = null
      service_bus_trigger = false
      tags                = { unit = "u3" }
      settings = {
        # The timer reads its schedule as %LAB_STOP_SCHEDULE%, so it is not in code.
        LAB_STOP_SCHEDULE = local.lab_operations.job.schedule
        # The job's sections of the settings file, as compact JSON: jsonencode
        # sorts the keys, as JobSettings.to_app_setting does.
        LAB_SETTINGS          = jsonencode({ lab = local.lab_operations.lab, mark = local.lab_operations.mark, job = local.lab_operations.job })
        AZURE_SUBSCRIPTION_ID = data.azurerm_client_config.current.subscription_id
        COSMOS_ENDPOINT       = azurerm_cosmosdb_account.ledger.endpoint
        COSMOS_DATABASE       = azurerm_cosmosdb_sql_database.sre.name
        COSMOS_CONTAINER      = azurerm_cosmosdb_sql_container.incidents.name
        LAB_LEASE_CONTAINER   = azurerm_cosmosdb_sql_container.lab_lease.name
        LAB_RUNS_CONTAINER    = azurerm_cosmosdb_sql_container.lab_stop_runs.name
        # SRE_STALE_SESSION_MINUTES is not set, here or for any of u1's apps, so
        # the job counts a session as open by u1's own default, 15 minutes
        # (agents/contracts/settings.py), and the two cannot differ.
      }
    }
  }

  # You put this secret in the workload vault by hand, once; Terraform never
  # holds its value (key_vault.tf).
  slack_webhook_secret_name = "slack-webhook-url"
}

module "function_app" {
  source   = "./modules/function_app"
  for_each = local.function_apps

  key                 = each.key
  name_suffix         = local.name_suffix
  resource_group_name = azurerm_resource_group.permanent.name
  resource_group_id   = azurerm_resource_group.permanent.id
  location            = local.location
  # An entry may add tags of its own: the stop job's unit = "u3".
  tags = merge(local.tags, try(each.value.tags, {}))

  http_concurrency            = each.value.http_concurrency
  telemetry_connection_string = azurerm_application_insights.lab.connection_string

  # For an app with a Service Bus trigger, the module adds the trigger's
  # identity-based connection, which names the app's own identity.
  service_bus_trigger_host_name = each.value.service_bus_trigger ? local.service_bus_host_name : null

  app_settings = each.value.settings
}

# --- Roles on shared resources (SD-1, REQ-102.1) -----------------------------------
# The queue roles are in service_bus.tf and the ledger's in cosmos.tf. Each
# scope is one resource, written as a direct reference (tools/ci/check_plan.py).

# appi-sre-lab takes telemetry from Entra identities only, so each app's
# identity may publish to it, and to nothing else. Not in the design's role
# table: a deviation from it, recorded in the code-generation diary of this unit.
resource "azurerm_role_assignment" "function_publishes_telemetry" {
  for_each = toset(keys(local.function_apps))

  scope                = azurerm_application_insights.lab.id
  role_definition_name = "Monitoring Metrics Publisher"
  principal_id         = module.function_app[each.key].principal_id
  principal_type       = "ServicePrincipal"
}

# The notifier reads the one secret it posts to, and no other secret of the
# vault. The scope is the secret's own ID under the vault; the secret need not
# exist yet for the assignment to be made. The name is written out, the same
# as local.slack_webhook_secret_name, so that the scope refers to the vault
# and to nothing the plan check cannot judge (tools/ci/check_plan.py).
resource "azurerm_role_assignment" "notifier_reads_slack_webhook" {
  scope                = "${azurerm_key_vault.lab.id}/secrets/slack-webhook-url"
  role_definition_name = "Key Vault Secrets User"
  principal_id         = module.function_app["notifier"].principal_id
  principal_type       = "ServicePrincipal"
}
