# One function app on Flex Consumption with everything that is its own: a
# user-assigned identity, a plan (Flex allows one app per plan), a storage
# account for the host and the deployment package, and the identity's two roles
# on that account (infrastructure-specification.md, resource and identity
# tables; SD-1, SC-1, REQ-130.3).
#
# No key and no connection string anywhere: the host reaches its storage, the
# deployment container and Application Insights as the identity. Roles on
# shared resources (a queue, the ledger, a secret, Application Insights) are in
# the root, where each scope is written as a direct reference to that resource.

locals {
  # Global names carry the subscription's suffix, as the Key Vaults do.
  app_name             = "func-sre-${var.key}-${var.name_suffix}"
  storage_account_name = "stfunc${var.key}${var.name_suffix}"
  deployment_container = "deployments"

  # What every app gets. AZURE_CLIENT_ID is what the code's own clients sign in
  # with (agents/azure.py); the AzureWebJobsStorage__ and APPLICATIONINSIGHTS_
  # settings are the Functions host's (Azure Functions app settings reference).
  # The Flex Consumption plan refuses FUNCTIONS_WORKER_RUNTIME,
  # FUNCTIONS_EXTENSION_VERSION and the build settings; the runtime is set in
  # functionAppConfig below.
  base_settings = {
    AZURE_CLIENT_ID                           = azurerm_user_assigned_identity.this.client_id
    AzureWebJobsStorage__accountName          = azurerm_storage_account.host.name
    AzureWebJobsStorage__credential           = "managedidentity"
    AzureWebJobsStorage__clientId             = azurerm_user_assigned_identity.this.client_id
    APPLICATIONINSIGHTS_CONNECTION_STRING     = var.telemetry_connection_string
    APPLICATIONINSIGHTS_AUTHENTICATION_STRING = "Authorization=AAD;ClientId=${azurerm_user_assigned_identity.this.client_id}"
  }

  # The Service Bus trigger's identity-based connection. Its name,
  # ServiceBusConnection, is the one the functions declare
  # (agents/functions/runtime.py).
  trigger_settings = var.service_bus_trigger_host_name == null ? {} : {
    ServiceBusConnection__fullyQualifiedNamespace = var.service_bus_trigger_host_name
    ServiceBusConnection__credential              = "managedidentity"
    ServiceBusConnection__clientId                = azurerm_user_assigned_identity.this.client_id
  }

  # The cap of REQ-130.3: one instance, never one kept warm. For an HTTP app
  # the requests one instance takes at once are capped here too; a Service Bus
  # app's cap is maxConcurrentCalls in its host.json.
  scale = {
    maximumInstanceCount = 1
    instanceMemoryMB     = 512
    alwaysReady          = []
  }
  http_scale = var.http_concurrency == null ? {} : {
    triggers = {
      http = {
        perInstanceConcurrency = var.http_concurrency
      }
    }
  }
}

resource "azurerm_user_assigned_identity" "this" {
  name                = "id-func-${var.key}"
  resource_group_name = var.resource_group_name
  location            = var.location
  tags                = var.tags
}

# --- Host storage ----------------------------------------------------------------

# Shared keys are off, so the account answers Entra sign-ins only. The public
# endpoint stays on: the control is identity, not network (PD-3).
resource "azurerm_storage_account" "host" {
  name                     = local.storage_account_name
  resource_group_name      = var.resource_group_name
  location                 = var.location
  account_kind             = "StorageV2"
  account_tier             = "Standard"
  account_replication_type = "LRS"

  min_tls_version                  = "TLS1_2"
  https_traffic_only_enabled       = true
  shared_access_key_enabled        = false
  default_to_oauth_authentication  = true
  allow_nested_items_to_be_public  = false
  cross_tenant_replication_enabled = false
  local_user_enabled               = false

  tags = var.tags
}

# Where a deployment leaves the app's package. Private, like every container
# of an account that allows no public access.
resource "azurerm_storage_container" "deployment" {
  name                  = local.deployment_container
  storage_account_id    = azurerm_storage_account.host.id
  container_access_type = "private"
}

# "The minimum" for the host's connection (Microsoft, "Connecting to host
# storage with an identity"): leases for the timer and the host lock, and the
# deployment package.
resource "azurerm_role_assignment" "host_blobs" {
  scope                = azurerm_storage_account.host.id
  role_definition_name = "Storage Blob Data Owner"
  principal_id         = azurerm_user_assigned_identity.this.principal_id
  principal_type       = "ServicePrincipal"
}

# The host writes its diagnostic events to a table; without this role it only
# logs warnings. Not in the design's role table: a deviation from it, recorded
# in the code-generation diary of this unit.
resource "azurerm_role_assignment" "host_tables" {
  scope                = azurerm_storage_account.host.id
  role_definition_name = "Storage Table Data Contributor"
  principal_id         = azurerm_user_assigned_identity.this.principal_id
  principal_type       = "ServicePrincipal"
}

# --- The app -----------------------------------------------------------------------

resource "azurerm_service_plan" "this" {
  name                = "asp-func-sre-${var.key}"
  resource_group_name = var.resource_group_name
  location            = var.location
  os_type             = "Linux"
  sku_name            = "FC1"

  tags = var.tags
}

# azapi, not azurerm_function_app_flex_consumption: with identity
# authentication the pinned azurerm provider still writes an AzureWebJobsStorage
# app setting, a connection string with an empty key, which the host then
# prefers over the identity settings (provider issue 29149). Declared directly,
# the app has exactly the settings below.
#
# The body follows Microsoft's template reference for Microsoft.Web/sites
# 2025-03-01 (functionAppConfig: deployment, runtime, scaleAndConcurrency), and
# azapi checks every property name against that version's schema at validate.
resource "azapi_resource" "site" {
  type      = "Microsoft.Web/sites@2025-03-01"
  name      = local.app_name
  parent_id = var.resource_group_id
  location  = var.location
  tags      = var.tags

  identity {
    type         = "UserAssigned"
    identity_ids = [azurerm_user_assigned_identity.this.id]
  }

  body = {
    kind = "functionapp,linux"
    properties = {
      serverFarmId        = azurerm_service_plan.this.id
      httpsOnly           = true
      publicNetworkAccess = "Enabled"
      clientCertEnabled   = false

      functionAppConfig = {
        deployment = {
          storage = {
            type  = "blobContainer"
            value = "${azurerm_storage_account.host.primary_blob_endpoint}${azurerm_storage_container.deployment.name}"
            authentication = {
              type                           = "UserAssignedIdentity"
              userAssignedIdentityResourceId = azurerm_user_assigned_identity.this.id
            }
          }
        }
        runtime = {
          name    = "python"
          version = "3.12"
        }
        scaleAndConcurrency = merge(local.scale, local.http_scale)
      }

      siteConfig = {
        minTlsVersion = "1.2"
        ftpsState     = "Disabled"
        http20Enabled = true
        appSettings = [
          for name, value in merge(local.base_settings, local.trigger_settings, var.app_settings) : {
            name  = name
            value = value
          }
        ]
      }
    }
  }

  response_export_values = ["properties.defaultHostName"]

  # Azure gives serverFarmId back as .../serverfarms/... while the plan's ID,
  # which is sent, reads .../serverFarms/... . Compared exactly, every plan
  # would update the app and, because an update leaves defaultHostName unknown
  # until applied, both action groups that call it as well. Azure resource IDs
  # do not depend on letter case, so values that differ only in case count as
  # equal. A one-time update of each app sets this; plans after it are clean.
  ignore_casing = true

  # The roles first: the host starts as soon as the app exists, and reads its
  # storage at once.
  depends_on = [
    azurerm_role_assignment.host_blobs,
    azurerm_role_assignment.host_tables,
  ]
}

# No publishing with a user name and password, on either endpoint. Azure
# creates both policies with the app, so they are updated, not created: a
# deployment signs in with Entra ID (tools/deploy/functions.md).
resource "azapi_update_resource" "no_basic_publishing" {
  for_each = toset(["ftp", "scm"])

  type        = "Microsoft.Web/sites/basicPublishingCredentialsPolicies@2025-03-01"
  resource_id = "${azapi_resource.site.id}/basicPublishingCredentialsPolicies/${each.key}"

  body = {
    properties = {
      allow = false
    }
  }
}
