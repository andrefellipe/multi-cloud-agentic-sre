# The review action's own Foundry resource (u2; GC16, SD-16, REQ-074.1;
# ADR-0026). The CI review identity holds Cognitive Services User, and that
# role reaches everything on the resource it is assigned at, not only the
# Claude deployments. The lab's Foundry resource (foundry.tf) also holds the
# project sre-lab-proj and its hosted agent, so the review gets a resource of
# its own that holds one Claude deployment and nothing else.
#
# The review identity and its role here are not in Terraform:
# infra/azure/bootstrap.sh creates both, outside Terraform, as it does the plan
# identity, and finds this resource by its name. Nothing here bills by the
# hour: Claude bills per token, and the resource has no charge of its own.
#
# Same API and the same reasons as foundry.tf: azapi on 2025-10-01-preview,
# which keeps modelProviderData.

locals {
  # 21 characters: a valid account name and custom subdomain (2 to 64 letters,
  # digits and hyphens). Its prefix differs from foundry.tf's aif-sre-lab-, so
  # neither name can be the other's, and bootstrap.sh's lookup of one never
  # finds the other.
  foundry_review_name = "aif-sre-review-${local.name_suffix}"

  # Fits the subscription's Data Zone quota as of 2026-12-10.
  claude_review_sku = {
    name     = "DataZoneStandard"
    capacity = 40
  }
}

resource "azapi_resource" "foundry_review" {
  type      = "Microsoft.CognitiveServices/accounts@2025-10-01-preview"
  name      = local.foundry_review_name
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
      customSubDomainName = local.foundry_review_name
      # Project management stays on, as on foundry.tf's resource, where the
      # lab's model test (tools/spikes/azure-model-test) proved Claude; Azure
      # has not been shown to deploy Claude with it off. No project is created
      # here, so nothing but the deployment below sits on the resource, and
      # the u2 runbook's read-back checks that it holds no project.
      allowProjectManagement = true
      # BR10.1: no key exists that could call Claude; the review identity
      # presents an Entra token.
      disableLocalAuth = true
      # GitHub-hosted runners call it, from addresses the lab does not know.
      publicNetworkAccess = "Enabled"
    }
  }
}

# The review's one model. The name is the model name, as in foundry.tf. azapi
# checks the body against the schema it carries, which for this API does not
# yet list modelProviderData, so that check is off; Azure itself still checks
# the body, and refuses a deployment without the field.
resource "azapi_resource" "claude_review_sonnet" {
  type      = "Microsoft.CognitiveServices/accounts/deployments@2025-10-01-preview"
  name      = "claude-sonnet-5-5"
  parent_id = azapi_resource.foundry_review.id

  # azapi 2.14.0's built-in schema for this API lacks modelProviderData.
  schema_validation_enabled = false

  body = {
    sku = local.claude_review_sku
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
}
