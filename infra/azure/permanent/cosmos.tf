# The incident ledger (plan Step 28; LC3; RD-4, SC-2, REQ-140.3). A serverless
# Cosmos DB account for NoSQL: no charge while idle, one region, Entra ID only.
#
# The account's host name is global, so the name carries the subscription's
# suffix, as the Key Vaults do.

locals {
  ledger_database  = "sre"
  ledger_container = "incidents"

  # What an SDK client needs to read and query one container. Microsoft:
  # "To perform NoSQL queries using the SDKs, you must have both the
  # executeQuery and readChangeFeed permissions."
  ledger_read_actions = [
    "Microsoft.DocumentDB/databaseAccounts/readMetadata",
    "Microsoft.DocumentDB/databaseAccounts/sqlDatabases/containers/executeQuery",
    "Microsoft.DocumentDB/databaseAccounts/sqlDatabases/containers/readChangeFeed",
  ]
}

resource "azurerm_cosmosdb_account" "ledger" {
  name                = "cosmos-sre-lab-${local.name_suffix}"
  resource_group_name = azurerm_resource_group.permanent.name
  location            = local.location
  offer_type          = "Standard"
  kind                = "GlobalDocumentDB"

  # Entra ID only. The account keys still exist, as on every account, and open
  # nothing: the data plane refuses them, and with metadata writes by key off
  # they cannot change the account either, which is also what makes the lock
  # below hold (Microsoft, "Prevent changes from the Azure Cosmos DB SDKs").
  local_authentication_enabled       = false
  access_key_metadata_writes_enabled = false
  minimal_tls_version                = "Tls12"
  public_network_access_enabled      = true

  # Set at creation or never: the capability cannot be added to an account.
  capabilities {
    name = "EnableServerless"
  }

  # Strong: the starter reads an incident the pipeline wrote a moment before,
  # with another client, so it holds no session token for that write; under
  # Session such a read is only eventually consistent and could miss the
  # incident. With one region Strong costs no write latency; a read takes two
  # replicas, so twice the request units. No Microsoft page read on 2026-12-07
  # (serverless, limits, consistency levels) restricts the level on a
  # serverless account; the first apply proves it. If Azure refuses it, the
  # level goes back to "Session" and the starter treats an incident it does not
  # find as a retry on every delivery but the last.
  consistency_policy {
    consistency_level = "Strong"
  }

  geo_location {
    location          = local.location
    failover_priority = 0
    zone_redundant    = false
  }

  # Point-in-time restore over 30 days (RD-4). Unconfirmed on a serverless
  # account until the first apply: Microsoft's conditions (the API, one write
  # region) do not exclude it and do not name it. If Azure refuses the tier,
  # the fallback is "Continuous7Days", which has no storage charge, and RD-4
  # and REQ-140.3 are revisited. Going back to periodic backup would force a
  # new account.
  backup {
    type = "Continuous"
    tier = "Continuous30Days"
  }

  tags = local.tags
}

# Nothing deletes the ledger by accident, a teardown script included. The lock
# is inherited by the database and the container.
resource "azurerm_management_lock" "ledger" {
  name       = "cosmos-sre-lab-cannot-delete"
  scope      = azurerm_cosmosdb_account.ledger.id
  lock_level = "CanNotDelete"
  notes      = "The incident ledger (RD-4, REQ-140.3)."
}

# No throughput on either: a serverless account refuses one.
resource "azurerm_cosmosdb_sql_database" "sre" {
  name                = local.ledger_database
  resource_group_name = azurerm_cosmosdb_account.ledger.resource_group_name
  account_name        = azurerm_cosmosdb_account.ledger.name
}

resource "azurerm_cosmosdb_sql_container" "incidents" {
  name                = local.ledger_container
  resource_group_name = azurerm_cosmosdb_account.ledger.resource_group_name
  account_name        = azurerm_cosmosdb_account.ledger.name
  database_name       = azurerm_cosmosdb_sql_database.sre.name

  partition_key_paths = ["/service"]
  partition_key_kind  = "Hash"

  # Time to live on, with no default: an item expires only when it carries its
  # own ttl (BR2.3). Left out, time to live would be off and that ttl ignored.
  default_ttl = -1
}

# --- The lab stop job's containers (u3; infrastructure-specification.md, "The
# lease and the run records") ----------------------------------------------------
# Terraform manages the containers, never their items: the lease and the
# records are data, so they never show as drift. The account's lock refuses a
# delete of either, so only the full teardown removes them.

# The lease: one document, `lab`, which is its own partition (agents/labstop/
# model.py, LEASE_ID). You write it through the lab tool; the job only reads
# it (REQ-131.8). Time to live stays off: the lease never expires.
resource "azurerm_cosmosdb_sql_container" "lab_lease" {
  name                = "lab-lease"
  resource_group_name = azurerm_cosmosdb_account.ledger.resource_group_name
  account_name        = azurerm_cosmosdb_account.ledger.name
  database_name       = azurerm_cosmosdb_sql_database.sre.name

  partition_key_paths = ["/id"]
  partition_key_kind  = "Hash"
}

# One record per run of the job, partitioned by its UTC date (RunRecord.day),
# expiring after the settings file's records.expiry_days (REQ-131.17). The
# default indexing policy's range index on every path serves the newest-record
# query's ORDER BY.
resource "azurerm_cosmosdb_sql_container" "lab_stop_runs" {
  name                = "lab-stop-runs"
  resource_group_name = azurerm_cosmosdb_account.ledger.resource_group_name
  account_name        = azurerm_cosmosdb_account.ledger.name
  database_name       = azurerm_cosmosdb_sql_database.sre.name

  partition_key_paths = ["/day"]
  partition_key_kind  = "Hash"

  default_ttl = local.lab_operations.records.expiry_days * 86400
}

# --- Data roles (SD-1, REQ-102.1) -------------------------------------------------
# Two custom roles, narrower than the built-in ones (which add stored procedures
# and conflict management), each assignable on the one container only.
#
# Unconfirmed until the first function runs: whether an assignment scoped to
# one container lets the Python SDK start, since the client also reads the
# account's properties. If it fails at start, the fallback is to scope both
# assignments, and both roles' assignable scopes, to the database: the same
# path without "/colls/incidents". The database holds only this container.

resource "azurerm_cosmosdb_sql_role_definition" "ledger_writer" {
  name                = "ledger-writer"
  resource_group_name = azurerm_cosmosdb_account.ledger.resource_group_name
  account_name        = azurerm_cosmosdb_account.ledger.name
  type                = "CustomRole"
  assignable_scopes   = ["${azurerm_cosmosdb_account.ledger.id}/dbs/${azurerm_cosmosdb_sql_database.sre.name}/colls/${azurerm_cosmosdb_sql_container.incidents.name}"]

  permissions {
    data_actions = concat(local.ledger_read_actions, [
      "Microsoft.DocumentDB/databaseAccounts/sqlDatabases/containers/items/*",
    ])
  }
}

resource "azurerm_cosmosdb_sql_role_definition" "ledger_reader" {
  name                = "ledger-reader"
  resource_group_name = azurerm_cosmosdb_account.ledger.resource_group_name
  account_name        = azurerm_cosmosdb_account.ledger.name
  type                = "CustomRole"
  assignable_scopes   = ["${azurerm_cosmosdb_account.ledger.id}/dbs/${azurerm_cosmosdb_sql_database.sre.name}/colls/${azurerm_cosmosdb_sql_container.incidents.name}"]

  permissions {
    data_actions = concat(local.ledger_read_actions, [
      "Microsoft.DocumentDB/databaseAccounts/sqlDatabases/containers/items/read",
    ])
  }
}

# The pipeline records alerts and the sweep's findings (LC2b, LC20).
resource "azurerm_cosmosdb_sql_role_assignment" "pipeline_writes_ledger" {
  resource_group_name = azurerm_cosmosdb_account.ledger.resource_group_name
  account_name        = azurerm_cosmosdb_account.ledger.name
  role_definition_id  = azurerm_cosmosdb_sql_role_definition.ledger_writer.id
  principal_id        = module.function_app["pipeline"].principal_id
  scope               = "${azurerm_cosmosdb_account.ledger.id}/dbs/${azurerm_cosmosdb_sql_database.sre.name}/colls/${azurerm_cosmosdb_sql_container.incidents.name}"
}

# The starter reads the incident a session start names (LC5), and writes
# nothing: the session itself records what it does, from PR 5.
resource "azurerm_cosmosdb_sql_role_assignment" "starter_reads_ledger" {
  resource_group_name = azurerm_cosmosdb_account.ledger.resource_group_name
  account_name        = azurerm_cosmosdb_account.ledger.name
  role_definition_id  = azurerm_cosmosdb_sql_role_definition.ledger_reader.id
  principal_id        = module.function_app["starter"].principal_id
  scope               = "${azurerm_cosmosdb_account.ledger.id}/dbs/${azurerm_cosmosdb_sql_database.sre.name}/colls/${azurerm_cosmosdb_sql_container.incidents.name}"
}

# --- The lab stop job's data roles (u3; infrastructure-specification.md, "Data
# roles"; REQ-152.3, REQ-131.8) -----------------------------------------------------
# Four custom roles, each assignable on its one container only, and assigned
# there, as ledger-reader is. None grants items/upsert, items/delete or
# items/*: the job cannot replace or delete a record, and no role deletes the
# lease document. Only your sign-in may write the lease (lab-lease-writer, in
# operator.tf). tools/ci/check_plan.py holds each list (rule lab-stop-roles).
#
# The two run-record roles hold readChangeFeed beside executeQuery, which the
# specification's table leaves out: a query through the SDKs needs both, as
# local.ledger_read_actions says. It only reads.

resource "azurerm_cosmosdb_sql_role_definition" "lab_lease_reader" {
  name                = "lab-lease-reader"
  resource_group_name = azurerm_cosmosdb_account.ledger.resource_group_name
  account_name        = azurerm_cosmosdb_account.ledger.name
  type                = "CustomRole"
  assignable_scopes   = ["${azurerm_cosmosdb_account.ledger.id}/dbs/${azurerm_cosmosdb_sql_database.sre.name}/colls/${azurerm_cosmosdb_sql_container.lab_lease.name}"]

  permissions {
    data_actions = [
      "Microsoft.DocumentDB/databaseAccounts/readMetadata",
      "Microsoft.DocumentDB/databaseAccounts/sqlDatabases/containers/items/read",
    ]
  }
}

resource "azurerm_cosmosdb_sql_role_definition" "lab_run_writer" {
  name                = "lab-run-writer"
  resource_group_name = azurerm_cosmosdb_account.ledger.resource_group_name
  account_name        = azurerm_cosmosdb_account.ledger.name
  type                = "CustomRole"
  assignable_scopes   = ["${azurerm_cosmosdb_account.ledger.id}/dbs/${azurerm_cosmosdb_sql_database.sre.name}/colls/${azurerm_cosmosdb_sql_container.lab_stop_runs.name}"]

  permissions {
    data_actions = [
      "Microsoft.DocumentDB/databaseAccounts/readMetadata",
      "Microsoft.DocumentDB/databaseAccounts/sqlDatabases/containers/items/create",
      "Microsoft.DocumentDB/databaseAccounts/sqlDatabases/containers/items/read",
      "Microsoft.DocumentDB/databaseAccounts/sqlDatabases/containers/executeQuery",
      "Microsoft.DocumentDB/databaseAccounts/sqlDatabases/containers/readChangeFeed",
    ]
  }
}

resource "azurerm_cosmosdb_sql_role_definition" "lab_lease_writer" {
  name                = "lab-lease-writer"
  resource_group_name = azurerm_cosmosdb_account.ledger.resource_group_name
  account_name        = azurerm_cosmosdb_account.ledger.name
  type                = "CustomRole"
  assignable_scopes   = ["${azurerm_cosmosdb_account.ledger.id}/dbs/${azurerm_cosmosdb_sql_database.sre.name}/colls/${azurerm_cosmosdb_sql_container.lab_lease.name}"]

  permissions {
    data_actions = [
      "Microsoft.DocumentDB/databaseAccounts/readMetadata",
      "Microsoft.DocumentDB/databaseAccounts/sqlDatabases/containers/items/read",
      "Microsoft.DocumentDB/databaseAccounts/sqlDatabases/containers/items/create",
      "Microsoft.DocumentDB/databaseAccounts/sqlDatabases/containers/items/replace",
    ]
  }
}

resource "azurerm_cosmosdb_sql_role_definition" "lab_run_reader" {
  name                = "lab-run-reader"
  resource_group_name = azurerm_cosmosdb_account.ledger.resource_group_name
  account_name        = azurerm_cosmosdb_account.ledger.name
  type                = "CustomRole"
  assignable_scopes   = ["${azurerm_cosmosdb_account.ledger.id}/dbs/${azurerm_cosmosdb_sql_database.sre.name}/colls/${azurerm_cosmosdb_sql_container.lab_stop_runs.name}"]

  permissions {
    data_actions = [
      "Microsoft.DocumentDB/databaseAccounts/readMetadata",
      "Microsoft.DocumentDB/databaseAccounts/sqlDatabases/containers/items/read",
      "Microsoft.DocumentDB/databaseAccounts/sqlDatabases/containers/executeQuery",
      "Microsoft.DocumentDB/databaseAccounts/sqlDatabases/containers/readChangeFeed",
    ]
  }
}

# The job reads the lease (LSD-1), and does nothing else with it.
resource "azurerm_cosmosdb_sql_role_assignment" "lab_stop_reads_lease" {
  resource_group_name = azurerm_cosmosdb_account.ledger.resource_group_name
  account_name        = azurerm_cosmosdb_account.ledger.name
  role_definition_id  = azurerm_cosmosdb_sql_role_definition.lab_lease_reader.id
  principal_id        = module.function_app["labstop"].principal_id
  scope               = "${azurerm_cosmosdb_account.ledger.id}/dbs/${azurerm_cosmosdb_sql_database.sre.name}/colls/${azurerm_cosmosdb_sql_container.lab_lease.name}"
}

# The job creates one record per run, and reads the newest to carry its fields
# forward and to find the nightly check owed (LOD-2, REQ-131.7).
resource "azurerm_cosmosdb_sql_role_assignment" "lab_stop_writes_runs" {
  resource_group_name = azurerm_cosmosdb_account.ledger.resource_group_name
  account_name        = azurerm_cosmosdb_account.ledger.name
  role_definition_id  = azurerm_cosmosdb_sql_role_definition.lab_run_writer.id
  principal_id        = module.function_app["labstop"].principal_id
  scope               = "${azurerm_cosmosdb_account.ledger.id}/dbs/${azurerm_cosmosdb_sql_database.sre.name}/colls/${azurerm_cosmosdb_sql_container.lab_stop_runs.name}"
}

# The job counts the ledger's open agent sessions (LSD-10), with u1's
# ledger-reader: Azure has no data action that allows a count but not a read.
resource "azurerm_cosmosdb_sql_role_assignment" "lab_stop_reads_ledger" {
  resource_group_name = azurerm_cosmosdb_account.ledger.resource_group_name
  account_name        = azurerm_cosmosdb_account.ledger.name
  role_definition_id  = azurerm_cosmosdb_sql_role_definition.ledger_reader.id
  principal_id        = module.function_app["labstop"].principal_id
  scope               = "${azurerm_cosmosdb_account.ledger.id}/dbs/${azurerm_cosmosdb_sql_database.sre.name}/colls/${azurerm_cosmosdb_sql_container.incidents.name}"
}
