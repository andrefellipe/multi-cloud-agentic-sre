# The hosted agent's identity and the starter's connection to it (plan Step 33;
# LC6, LC5; SD-1; infrastructure-specification.md, "The hosted agent").
#
# Foundry creates the agent's Entra identity when tools/deploy/hosted_agent.py
# deploys the agent, so none of this exists in the first apply. You put the
# identity's object ID in App Configuration (hosted-agent-principal-id) and
# apply this layer a second time; tools/tf.sh passes it as
# var.hosted_agent_principal_id. That second apply:
#   - gives the identity its three roles below;
#   - admits it at the tool gateway (the named value agent-oid, gateway.tf);
#   - gives the starter Foundry Agent Consumer on this one agent, and the two
#     settings that connect it (functions.tf).
# Deploy a new agent version later and its identity may change: put the new
# object ID in App Configuration and apply again (docs/runbooks/phase-1-skeleton.md).

locals {
  # Whether the agent's identity is known. Whether a value is set is not secret,
  # though the value is.
  hosted_agent_ready = nonsensitive(var.hosted_agent_principal_id != "")
}

# The session's writes to the ledger: the incident's start and its end, in
# the one container (BR3.7, BR5.7).
resource "azurerm_cosmosdb_sql_role_assignment" "agent_writes_ledger" {
  count = local.hosted_agent_ready ? 1 : 0

  resource_group_name = azurerm_cosmosdb_account.ledger.resource_group_name
  account_name        = azurerm_cosmosdb_account.ledger.name
  role_definition_id  = azurerm_cosmosdb_sql_role_definition.ledger_writer.id
  principal_id        = var.hosted_agent_principal_id
  scope               = "${azurerm_cosmosdb_account.ledger.id}/dbs/${azurerm_cosmosdb_sql_database.sre.name}/colls/${azurerm_cosmosdb_sql_container.incidents.name}"
}

# BR10.1: Claude on the Foundry resource's Anthropic endpoint, with the
# agent's Entra token. The agent's implicit access covers model inference
# through the project's endpoint only; the Anthropic endpoint is the
# resource's, so a role on the resource is needed. Cognitive Services User is
# the role Microsoft's Claude page names and the one the gateway spike proved;
# its key-listing action opens nothing while key authentication is off. A
# custom role with the data action Microsoft.CognitiveServices/accounts/MaaS/*
# alone would be narrower, and is an open question in ADR-0022.
resource "azurerm_role_assignment" "agent_calls_claude" {
  count = local.hosted_agent_ready ? 1 : 0

  scope                = azapi_resource.foundry.id
  role_definition_name = "Cognitive Services User"
  principal_id         = var.hosted_agent_principal_id
  principal_type       = "ServicePrincipal"
}

# The session's spans go to appi-sre-lab, which takes Entra-signed telemetry
# only (REQ-104, REQ-107).
resource "azurerm_role_assignment" "agent_publishes_telemetry" {
  count = local.hosted_agent_ready ? 1 : 0

  scope                = azurerm_application_insights.lab.id
  role_definition_name = "Monitoring Metrics Publisher"
  principal_id         = var.hosted_agent_principal_id
  principal_type       = "ServicePrincipal"
}

# PD-2: the starter calls this one agent's Responses endpoint, and no other
# agent's. The scope is the agent's own, under the project; its name is
# written out, the same as local.hosted_agent_name, so that the scope refers
# to the project and to nothing the plan check cannot judge.
resource "azurerm_role_assignment" "starter_invokes_agent" {
  count = local.hosted_agent_ready ? 1 : 0

  scope              = "${azapi_resource.foundry_project.id}/agents/sre-skeleton"
  role_definition_id = "${data.azurerm_subscription.current.id}/providers/Microsoft.Authorization/roleDefinitions/${local.foundry_agent_consumer_role_id}"
  principal_id       = module.function_app["starter"].principal_id
  principal_type     = "ServicePrincipal"
}
