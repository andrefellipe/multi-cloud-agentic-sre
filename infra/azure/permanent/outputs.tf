# What the lab layer reads through terraform_remote_state (SC-5), and what you
# need after an apply. Anything that holds your domain, tenant or object ID is
# marked sensitive, so `terraform apply` does not print it; read one with
# `tools/tf.sh permanent output -raw <name>`.

output "resource_group_name" {
  description = "The permanent layer's resource group."
  value       = azurerm_resource_group.permanent.name
}

output "name_suffix" {
  description = "The suffix of this subscription's globally named resources."
  value       = local.name_suffix
}

output "dns_zone_name" {
  description = "The child zone, lab.<your domain>."
  value       = azurerm_dns_zone.lab.name
  sensitive   = true
}

output "dns_zone_name_servers" {
  description = "The zone's four Azure DNS name servers, for the NS record in infra/aws/dns."
  value       = sort(tolist(azurerm_dns_zone.lab.name_servers))
}

output "rancher_hostname" {
  description = "The name Rancher answers on."
  value       = local.rancher_hostname
  sensitive   = true
}

output "rancher_host_identity" {
  description = "The Rancher host's user-assigned identity: the lab layer attaches it to the VM."
  sensitive   = true
  value = {
    id           = azurerm_user_assigned_identity.rancher_host.id
    client_id    = azurerm_user_assigned_identity.rancher_host.client_id
    principal_id = azurerm_user_assigned_identity.rancher_host.principal_id
  }
}

output "key_vault_uri" {
  description = "The workload vault's URI."
  value       = azurerm_key_vault.lab.vault_uri
}

output "rancher_key_vault_uri" {
  description = "The Rancher host's vault's URI."
  value       = azurerm_key_vault.rancher.vault_uri
}

output "webhook_applications" {
  description = "The secure webhooks' app registrations: the client ID and the application ID URI of each (SD-2)."
  sensitive   = true
  value = {
    for key, name in local.webhook_receivers : key => {
      client_id      = azuread_application.webhook[key].client_id
      identifier_uri = azuread_application_identifier_uri.webhook[key].identifier_uri
      role           = local.webhook_role_value
    }
  }
}

output "rancher_application_client_id" {
  description = "The Rancher sign-in's application (client) ID: you create its client secret with it."
  value       = azuread_application.rancher.client_id
  sensitive   = true
}

# Everything tools/lab/configure_rancher_azure.py needs, as one object:
#   tools/tf.sh permanent output -json rancher_configuration | uv run python tools/lab/configure_rancher_azure.py --settings -
output "rancher_configuration" {
  description = "Settings for the Rancher configuration script. No secret: names, URLs and IDs only."
  sensitive   = true
  value = {
    rancher_url           = "https://${local.rancher_hostname}"
    tenant_id             = data.azurerm_client_config.current.tenant_id
    application_id        = azuread_application.rancher.client_id
    operator_object_id    = var.operator_object_id
    key_vault_url         = azurerm_key_vault.lab.vault_uri
    rancher_key_vault_url = azurerm_key_vault.rancher.vault_uri
    # The resource ID of appi-sre-demo, not its connection string: the script
    # reads the string from Azure with your sign-in at run time (ADR-0016).
    demo_telemetry_component_id = azurerm_application_insights.demo.id
  }
}

# --- Telemetry (plan Step 17) ---------------------------------------------------
# Resource IDs hold the subscription ID, so they are sensitive too.

output "monitor_workspace_id" {
  description = "The Azure Monitor workspace (managed Prometheus): the lab layer gives Grafana its integration and reader roles on it."
  value       = azurerm_monitor_workspace.lab.id
  sensitive   = true
}

output "prometheus_data_collection_rule_id" {
  description = "The data collection rule the lab layer associates the AKS cluster with."
  value       = azurerm_monitor_data_collection_rule.prometheus.id
  sensitive   = true
}

output "log_analytics_workspace_id" {
  description = "The Log Analytics workspace's resource ID: the lab layer gives Grafana its reader role on it."
  value       = azurerm_log_analytics_workspace.lab.id
  sensitive   = true
}

# The connection string of appi-sre-demo is deliberately not an output: the lab
# layer and CI read this layer's outputs, and neither needs it. The Rancher
# configuration script reads it from Azure (rancher_configuration, above).

output "application_insights_id" {
  description = "appi-sre-lab's resource ID: the lab layer gives Grafana its reader role on it."
  value       = azurerm_application_insights.lab.id
  sensitive   = true
}

# --- The pipeline (plan Step 28) -------------------------------------------------

output "service_bus_namespace_id" {
  description = "The Service Bus namespace's resource ID: the lab layer gives Grafana its reader role on it."
  value       = azurerm_servicebus_namespace.lab.id
  sensitive   = true
}

output "service_bus_host_name" {
  description = "The Service Bus namespace's host name: tools/lab/replay_dead_letters.py reads the dead-letter sub-queues there."
  value       = local.service_bus_host_name
}

output "ledger_endpoint" {
  description = "The incident ledger's Cosmos DB endpoint."
  value       = azurerm_cosmosdb_account.ledger.endpoint
}

output "function_apps" {
  description = "The five function apps, by short name: the app a package is deployed to, and its host storage account (tools/deploy/functions.md)."
  value = {
    for key, app in module.function_app : key => {
      name            = app.name
      host_name       = app.host_name
      storage_account = app.storage_account_name
    }
  }
}

output "alert_webhook_urls" {
  description = "The two secure webhooks Azure Monitor calls: the alert intake and the notifier."
  value = {
    intake   = local.lab_alert_webhooks["intake"]
    notifier = "https://${module.function_app["notifier"].host_name}/api/notify"
  }
}

# --- The lab stop job (u3; infrastructure-specification.md, "Outputs the lab root
# reads") ------------------------------------------------------------------------
# The lab root assigns the job its reader, cluster and host roles on the lab's
# groups and resources, reading these as local.permanent. Each is exactly the
# expression below: tools/ci/check_plan.py (rule lab-stop-roles) checks that.
# An object ID, and role definition IDs that hold the subscription ID, so all
# four are sensitive.

output "lab_stop_principal_id" {
  description = "The lab stop job's identity: the principal the lab root's assignments name."
  value       = module.function_app["labstop"].principal_id
  sensitive   = true
}

output "lab_stop_reader_role_id" {
  description = "The role definition sre-lab-stop-reader, which the lab root assigns on each lab group."
  value       = azurerm_role_definition.lab_stop_reader.role_definition_resource_id
  sensitive   = true
}

output "lab_stop_cluster_role_id" {
  description = "The role definition sre-lab-stop-cluster, which the lab root assigns on the cluster."
  value       = azurerm_role_definition.lab_stop_cluster.role_definition_resource_id
  sensitive   = true
}

output "lab_stop_host_role_id" {
  description = "The role definition sre-lab-stop-host, which the lab root assigns on the Rancher host."
  value       = azurerm_role_definition.lab_stop_host.role_definition_resource_id
  sensitive   = true
}

# --- Foundry, the registry and the tool gateway (plan Step 33) ----------------------

output "foundry_name" {
  description = "The Foundry resource: Claude is called at https://<name>.services.ai.azure.com/anthropic/."
  value       = azapi_resource.foundry.name
}

output "foundry_project_endpoint" {
  description = "The Foundry project's endpoint, where the hosted agent is deployed and called."
  value       = local.foundry_project_endpoint
}

output "container_registry_name" {
  description = "The registry the two images are built in and pulled from, by digest."
  value       = azurerm_container_registry.lab.name
}

output "tool_gateway_url" {
  description = "The tool gateway's MCP address, which every hosted-agent version carries."
  value       = "${azurerm_api_management.gateway.gateway_url}/${azurerm_api_management_api.k8s_tools.path}/mcp"
}

output "tool_gateway_name" {
  description = "The API Management service: the kill switch is its named value kill-switch."
  value       = azurerm_api_management.gateway.name
}

# What the lab layer needs to run the read server (infra/azure/lab/read_server.tf).
output "read_server_configuration" {
  description = "The read server's identity, registry, audience and allowed caller, where it sends its telemetry, and the gateway's named value that the lab layer points at it. IDs and the Application Insights connection string, which writes nothing without an Entra sign-in; never a secret."
  sensitive   = true
  value = {
    identity_id             = azurerm_user_assigned_identity.read_server.id
    identity_client_id      = azurerm_user_assigned_identity.read_server.client_id
    telemetry_connection    = azurerm_application_insights.lab.connection_string
    registry_login_server   = azurerm_container_registry.lab.login_server
    tenant_id               = data.azurerm_client_config.current.tenant_id
    audience_client_id      = azuread_application.tool_audience["read_server"].client_id
    audience_identifier_uri = azuread_application_identifier_uri.tool_audience["read_server"].identifier_uri
    gateway_principal_id    = azurerm_api_management.gateway.identity[0].principal_id
    url_named_value_id      = azurerm_api_management_named_value.read_server_url.id
    rancher_url             = "https://${local.rancher_hostname}"
    log_analytics_id        = azurerm_log_analytics_workspace.lab.id
  }
}

# Everything tools/deploy/hosted_agent.py needs, as one object:
#   uv run python -m tools.deploy.hosted_agent deploy --settings <(tools/tf.sh permanent output -json hosted_agent_configuration) --image-digest sha256:...
output "hosted_agent_configuration" {
  description = "Settings for the hosted agent's deploy script: the project, the agent's name and the agent's environment (agents/session/settings.py). No key: the agent signs in as itself."
  sensitive   = true
  value = {
    project_endpoint      = local.foundry_project_endpoint
    agent_name            = local.hosted_agent_name
    registry_login_server = azurerm_container_registry.lab.login_server
    environment = {
      SKELETON_MODEL_ID       = azapi_resource.claude_haiku.name
      CLAUDE_FOUNDRY_RESOURCE = azapi_resource.foundry.name
      GATEWAY_URL             = "${azurerm_api_management.gateway.gateway_url}/${azurerm_api_management_api.k8s_tools.path}/mcp"
      GATEWAY_AUDIENCE        = azuread_application_identifier_uri.tool_audience["tool_gateway"].identifier_uri
      COSMOS_ENDPOINT         = azurerm_cosmosdb_account.ledger.endpoint
      COSMOS_DATABASE         = azurerm_cosmosdb_sql_database.sre.name
      COSMOS_CONTAINER        = azurerm_cosmosdb_sql_container.incidents.name
      # Foundry keeps APPLICATIONINSIGHTS_* for itself; the session reads this
      # name and exports with its Entra identity (agents/session/app.py).
      SRE_TELEMETRY_CONNECTION_STRING = azurerm_application_insights.lab.connection_string
    }
  }
}

# The permanent half of what tools/skeleton/verify.py reads; the lab layer's
# output of the same name has the other half.
output "verify_configuration" {
  description = "Settings for the skeleton verification: where the incident, the spans, the decision records and the agent's token are, and whom the gateway and the read server admit. IDs and names, never a secret."
  sensitive   = true
  value = {
    cosmos_endpoint           = azurerm_cosmosdb_account.ledger.endpoint
    cosmos_database           = azurerm_cosmosdb_sql_database.sre.name
    cosmos_container          = azurerm_cosmosdb_sql_container.incidents.name
    log_analytics_workspace   = azurerm_log_analytics_workspace.lab.workspace_id
    key_vault_url             = azurerm_key_vault.lab.vault_uri
    key_vault_id              = azurerm_key_vault.lab.id
    rancher_token_secret_name = local.rancher_token_secret_name
    rancher_url               = "https://${local.rancher_hostname}"
    gateway_url               = "${azurerm_api_management.gateway.gateway_url}/${azurerm_api_management_api.k8s_tools.path}/mcp"
    gateway_principal_id      = azurerm_api_management.gateway.identity[0].principal_id
    tool_catalogue_id         = azurerm_api_management_named_value.tool_catalogue.id
    agent_principal_id        = var.hosted_agent_principal_id
  }
}
