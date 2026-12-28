# What you need on the pipeline's data, as yourself (plan Step 28; W5, BR6.6).
# Service Bus and the ledger answer Entra ID only, and being the subscription's
# owner opens neither: a queue and a container each take a data role. Without
# these, tools/lab/replay_dead_letters.py cannot read a dead letter, and no
# check after a deployment can read an incident.
#
# They are the narrowest roles the replay takes: receive from and send to each
# of the two queues (a queue's role covers its dead-letter sub-queue), and read
# the ledger, never write it. Each scope is one resource, written as a direct
# reference (SD-1, tools/ci/check_plan.py). The coding agent's read-only
# identity holds none of them (REQ-013.1).
#
# Not in the design's identity table, whose row for you lists the vault,
# Grafana, the registry and the Foundry project: a deviation from it, recorded
# in the code-generation diary of this unit.

resource "azurerm_role_assignment" "operator_receives_alerts" {
  scope                = azurerm_servicebus_queue.alerts.id
  role_definition_name = "Azure Service Bus Data Receiver"
  principal_id         = var.operator_object_id
  principal_type       = "User"
}

resource "azurerm_role_assignment" "operator_sends_alerts" {
  scope                = azurerm_servicebus_queue.alerts.id
  role_definition_name = "Azure Service Bus Data Sender"
  principal_id         = var.operator_object_id
  principal_type       = "User"
}

resource "azurerm_role_assignment" "operator_receives_session_starts" {
  scope                = azurerm_servicebus_queue.session_starts.id
  role_definition_name = "Azure Service Bus Data Receiver"
  principal_id         = var.operator_object_id
  principal_type       = "User"
}

resource "azurerm_role_assignment" "operator_sends_session_starts" {
  scope                = azurerm_servicebus_queue.session_starts.id
  role_definition_name = "Azure Service Bus Data Sender"
  principal_id         = var.operator_object_id
  principal_type       = "User"
}

# The replay asks the ledger whether an incident still needs its session.
resource "azurerm_cosmosdb_sql_role_assignment" "operator_reads_ledger" {
  resource_group_name = azurerm_cosmosdb_account.ledger.resource_group_name
  account_name        = azurerm_cosmosdb_account.ledger.name
  role_definition_id  = azurerm_cosmosdb_sql_role_definition.ledger_reader.id
  principal_id        = var.operator_object_id
  scope               = "${azurerm_cosmosdb_account.ledger.id}/dbs/${azurerm_cosmosdb_sql_database.sre.name}/colls/${azurerm_cosmosdb_sql_container.incidents.name}"
}

# --- The lab's lease and the stop job's records (u3; infrastructure-
# specification.md, "Data roles") --------------------------------------------------
# The lab tool runs as you. It writes the lease and the in-progress mark, which
# no other identity may write (REQ-131.8, BR2.2), and status reads the job's
# run records. The coding agent holds neither role, so its status prints both
# parts as not readable with its sign-in (REQ-152.4).

resource "azurerm_cosmosdb_sql_role_assignment" "operator_writes_lease" {
  resource_group_name = azurerm_cosmosdb_account.ledger.resource_group_name
  account_name        = azurerm_cosmosdb_account.ledger.name
  role_definition_id  = azurerm_cosmosdb_sql_role_definition.lab_lease_writer.id
  principal_id        = var.operator_object_id
  scope               = "${azurerm_cosmosdb_account.ledger.id}/dbs/${azurerm_cosmosdb_sql_database.sre.name}/colls/${azurerm_cosmosdb_sql_container.lab_lease.name}"
}

resource "azurerm_cosmosdb_sql_role_assignment" "operator_reads_runs" {
  resource_group_name = azurerm_cosmosdb_account.ledger.resource_group_name
  account_name        = azurerm_cosmosdb_account.ledger.name
  role_definition_id  = azurerm_cosmosdb_sql_role_definition.lab_run_reader.id
  principal_id        = var.operator_object_id
  scope               = "${azurerm_cosmosdb_account.ledger.id}/dbs/${azurerm_cosmosdb_sql_database.sre.name}/colls/${azurerm_cosmosdb_sql_container.lab_stop_runs.name}"
}
