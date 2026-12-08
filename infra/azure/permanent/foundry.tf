# Claude on Microsoft Foundry (plan Step 33; LC21, BR10.1, BR10.2, REQ-108;
# ADR-0013). The Foundry resource with key authentication off, its project, and
# the three Claude deployments the session may name (agents/session/settings.py
# DECLARED_DEPLOYMENTS). Nothing here bills by the hour: Claude bills per token,
# and the project and the resource have no charge of their own.
#
# All three are azapi resources on the 2025-10-01-preview API: the stable API
# drops modelProviderData without a warning, and Azure then refuses the
# deployment with InvalidModelProviderData (tools/spikes/azure-model-test,
# azure-rest-api-specs issue 43610). azurerm_cognitive_deployment cannot send
# that field either (terraform-provider-azurerm issue 31140).
#
# The hosted agent (LC6) itself is not here: an agent and its versions are
# Foundry data-plane objects, which tools/deploy/hosted_agent.py creates. Its
# identity's roles are in hosted_agent.tf. No capability host: Microsoft's
# hosted-agent pages (2026-12-06) list none, and the gateway spike's agent
# became active without one.

locals {
  foundry_name         = "aif-sre-lab-${local.name_suffix}"
  foundry_project_name = "sre-lab-proj"

  # The project's endpoint, where the hosted agent is deployed and called
  # (agents/starter/hosted_agent.py, tools/deploy/hosted_agent.py).
  foundry_project_endpoint = "https://${local.foundry_name}.services.ai.azure.com/api/projects/${local.foundry_project_name}"

  # The hosted agent's name. The starter's role on it (hosted_agent.tf) writes
  # the same name out in its scope, so that the plan check reads that scope as
  # one resource (tools/ci/check_plan.py); tests/u1/infra pins the two together.
  hosted_agent_name = "sre-skeleton"

  # What Anthropic's Marketplace terms need on every Claude deployment: the
  # billing name and country, from App Configuration through tools/tf.sh.
  claude_model_provider_data = {
    organizationName = var.claude_org_name
    countryCode      = var.claude_country_code
    industry         = "technology"
  }

  # Each deployment: version 2 is the Azure-hosted model, the only one offered
  # as Data Zone Standard (US); capacity 10 is 10,000 tokens a minute.
  claude_sku = {
    name     = "DataZoneStandard"
    capacity = 10
  }

  # Built-in role IDs. The Foundry roles were renamed in 2026 (Azure AI User
  # became Foundry User), so they are named by ID, as Microsoft advises.
  foundry_user_role_id           = "53ca6127-db72-4b80-b1b0-d745d6d5456d"
  foundry_agent_consumer_role_id = "eed3b665-ab3a-47b6-8f48-c9382fb1dad6"
}

resource "azapi_resource" "foundry" {
  type      = "Microsoft.CognitiveServices/accounts@2025-10-01-preview"
  name      = local.foundry_name
  parent_id = azurerm_resource_group.permanent.id
  location  = local.location
  tags      = local.tags

  identity {
    type = "SystemAssigned"
  }

  body = {
    kind = "AIServices"
    sku = {
      name = "S0"
    }
    properties = {
      customSubDomainName    = local.foundry_name
      allowProjectManagement = true
      # BR10.1: no key exists that could call Claude; every caller presents an
      # Entra token.
      disableLocalAuth    = true
      publicNetworkAccess = "Enabled"
    }
  }
}

resource "azapi_resource" "foundry_project" {
  type      = "Microsoft.CognitiveServices/accounts/projects@2025-10-01-preview"
  name      = local.foundry_project_name
  parent_id = azapi_resource.foundry.id
  location  = local.location
  tags      = local.tags

  # Foundry uses the project's identity to pull the hosted agent's image.
  identity {
    type = "SystemAssigned"
  }

  body = {
    properties = {
      displayName = local.foundry_project_name
      description = "The SRE lab's hosted agent."
    }
  }
}

# The Foundry resource takes one operation at a time: a second one while
# another runs is refused with 409 RequestConflict (gateway spike finding, and
# the first apply on 2026-12-08, when the project met the Opus deployment). So
# the project and the three deployments are one chain, the project first. The
# names are the model names. azapi
# checks each body against the schema it carries, which for this API does not
# yet list modelProviderData, so that check is off for the three; Azure itself
# still checks the body, and refuses a deployment without the field.

resource "azapi_resource" "claude_haiku" {
  type      = "Microsoft.CognitiveServices/accounts/deployments@2025-10-01-preview"
  name      = "claude-haiku-5-5"
  parent_id = azapi_resource.foundry.id

  # azapi 2.14.0's built-in schema for this API lacks modelProviderData.
  schema_validation_enabled = false

  body = {
    sku = local.claude_sku
    properties = {
      model = {
        format  = "Anthropic"
        name    = "claude-haiku-5-5"
        version = "2"
      }
      modelProviderData    = local.claude_model_provider_data
      versionUpgradeOption = "NoAutoUpgrade"
      raiPolicyName        = "Microsoft.DefaultV2"
    }
  }

  depends_on = [azapi_resource.foundry_project]
}

resource "azapi_resource" "claude_sonnet" {
  type      = "Microsoft.CognitiveServices/accounts/deployments@2025-10-01-preview"
  name      = "claude-sonnet-5-5"
  parent_id = azapi_resource.foundry.id

  # azapi 2.14.0's built-in schema for this API lacks modelProviderData.
  schema_validation_enabled = false

  body = {
    sku = local.claude_sku
    properties = {
      model = {
        format  = "Anthropic"
        name    = "claude-sonnet-5-5"
        version = "2"
      }
      modelProviderData    = local.claude_model_provider_data
      versionUpgradeOption = "NoAutoUpgrade"
      raiPolicyName        = "Microsoft.DefaultV2"
    }
  }

  depends_on = [azapi_resource.claude_haiku]
}

resource "azapi_resource" "claude_opus" {
  type      = "Microsoft.CognitiveServices/accounts/deployments@2025-10-01-preview"
  name      = "claude-opus-5-5"
  parent_id = azapi_resource.foundry.id

  # azapi 2.14.0's built-in schema for this API lacks modelProviderData.
  schema_validation_enabled = false

  body = {
    sku = local.claude_sku
    properties = {
      model = {
        format  = "Anthropic"
        name    = "claude-opus-5-5"
        version = "2"
      }
      modelProviderData    = local.claude_model_provider_data
      versionUpgradeOption = "NoAutoUpgrade"
      raiPolicyName        = "Microsoft.DefaultV2"
    }
  }

  depends_on = [azapi_resource.claude_sonnet]
}

# --- Roles (SD-1, REQ-102.1) -------------------------------------------------------
# Each scope is one resource, written as a direct reference
# (tools/ci/check_plan.py).

# Microsoft's minimum for a project that runs hosted agents: Foundry User on
# the resource for the project's identity ("Hosted agent permissions").
resource "azurerm_role_assignment" "project_foundry_user" {
  scope              = azapi_resource.foundry.id
  role_definition_id = "${data.azurerm_subscription.current.id}/providers/Microsoft.Authorization/roleDefinitions/${local.foundry_user_role_id}"
  principal_id       = azapi_resource.foundry_project.identity[0].principal_id
  principal_type     = "ServicePrincipal"
}

# You deploy the hosted agent's versions (tools/deploy/hosted_agent.py): the
# project's data actions, on the project only. Owner of the subscription opens
# no data action.
resource "azurerm_role_assignment" "operator_foundry_user" {
  scope              = azapi_resource.foundry_project.id
  role_definition_id = "${data.azurerm_subscription.current.id}/providers/Microsoft.Authorization/roleDefinitions/${local.foundry_user_role_id}"
  principal_id       = var.operator_object_id
  principal_type     = "User"
}
