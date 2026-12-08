# Entra app registrations (plan Step 10): the two secure webhooks (SD-2) and the
# Rancher sign-in (infrastructure design Q6, REQ-021.1). None of them gets a
# secret or a certificate here. The Rancher registration's one client secret is
# created by you, outside Terraform, and stored in Key Vault, so that it never
# sits in Terraform state.
#
# The Entra tenant has no tags, so the shared tag map does not apply here.

data "azuread_application_published_app_ids" "well_known" {}

data "azuread_service_principal" "microsoft_graph" {
  client_id = data.azuread_application_published_app_ids.well_known.result["MicrosoftGraph"]
}

locals {
  # Microsoft's own application for action groups' secure webhooks, "AzNS AAD
  # Webhook". The ID is the same in every tenant and is public (Azure Monitor
  # documentation, "Configure authentication for Secure webhook").
  azure_monitor_webhook_client_id = "461e8683-5575-4561-ac7f-899cc907d62a"

  # The role name Microsoft's documentation uses for this purpose.
  webhook_role_value = "ActionGroupsSecureWebhook"

  # One registration per webhook receiver: the alert intake (LC2a, called by
  # ag-lab-alerts) and the notifier (LC9, called by ag-ops).
  webhook_receivers = {
    intake   = "sre-lab-intake"
    notifier = "sre-lab-notifier"
  }

  # "Default access": the role ID Entra uses to assign a user to an application
  # that defines no roles of its own.
  default_access_role_id = "00000000-0000-0000-0000-000000000000"

  # What Rancher's Entra provider needs from Microsoft Graph, as application
  # permissions: read users, and read group memberships (Rancher documentation,
  # "Set Required Permissions for Rancher"; the narrowest of its listed sets).
  rancher_graph_roles = toset(["User.Read.All", "GroupMember.Read.All"])
}

# The service principal of Microsoft's application in this tenant. It is created
# if the tenant does not have it yet, and adopted if it does.
resource "azuread_service_principal" "azure_monitor_webhook" {
  client_id    = local.azure_monitor_webhook_client_id
  use_existing = true
}

# --- Secure webhooks (SD-2) ---------------------------------------------------
# Each registration exposes one app role, held only by Azure Monitor's service
# principal, and requires assignment. The receiving function checks the token's
# issuer, audience and role (plan Step 26).

resource "azuread_application" "webhook" {
  for_each = local.webhook_receivers

  display_name     = each.value
  sign_in_audience = "AzureADMyOrg"

  # You own both registrations. Azure Monitor lets only an owner of the
  # registration put it on an action group as a secure webhook: without this,
  # creating or changing ag-lab-alerts or ag-ops is refused with
  # AadWebhookResourceNotOwnedByCaller (Azure Monitor documentation, "Configure
  # authentication for Secure webhook": an owner role on the application is
  # needed "to create, modify, or test the secure webhook action"). The
  # provider assigns no owner by default. An owner could add a credential to
  # the registration; none is ever added, and the receiving functions accept
  # only a token that carries the app role, which only Azure Monitor holds.
  # It must be the account that applies this root, which is yours.
  owners = [var.operator_object_id]

  api {
    requested_access_token_version = 2
  }

  app_role {
    # A stable ID derived from the name, so no generated value is kept in Git.
    id                   = uuidv5("url", "https://sre-lab.invalid/app-roles/${each.key}")
    allowed_member_types = ["Application"]
    value                = local.webhook_role_value
    display_name         = "Azure Monitor action group"
    description          = "Lets an Azure Monitor action group call this webhook."
    enabled              = true
  }

  lifecycle {
    # Set by azuread_application_identifier_uri below.
    ignore_changes = [identifier_uris]
  }
}

resource "azuread_application_identifier_uri" "webhook" {
  for_each = local.webhook_receivers

  application_id = azuread_application.webhook[each.key].id
  identifier_uri = "api://${azuread_application.webhook[each.key].client_id}"
}

resource "azuread_service_principal" "webhook" {
  for_each = local.webhook_receivers

  client_id                    = azuread_application.webhook[each.key].client_id
  app_role_assignment_required = true
}

resource "azuread_app_role_assignment" "webhook_azure_monitor" {
  for_each = local.webhook_receivers

  app_role_id         = azuread_application.webhook[each.key].app_role_ids[local.webhook_role_value]
  principal_object_id = azuread_service_principal.azure_monitor_webhook.object_id
  resource_object_id  = azuread_service_principal.webhook[each.key].object_id
}

# --- Rancher sign-in (Q6, REQ-021.1) -------------------------------------------
# Rancher's Microsoft Entra ID provider. Only users assigned to the application
# can sign in, and only you are assigned.

resource "azuread_application" "rancher" {
  display_name     = "sre-lab-rancher"
  sign_in_audience = "AzureADMyOrg"

  web {
    redirect_uris = ["https://${local.rancher_hostname}/verify-auth-azure"]
  }

  required_resource_access {
    resource_app_id = data.azuread_service_principal.microsoft_graph.client_id

    dynamic "resource_access" {
      for_each = local.rancher_graph_roles

      content {
        id   = data.azuread_service_principal.microsoft_graph.app_role_ids[resource_access.value]
        type = "Role"
      }
    }
  }
}

resource "azuread_service_principal" "rancher" {
  client_id                    = azuread_application.rancher.client_id
  app_role_assignment_required = true
}

resource "azuread_app_role_assignment" "rancher_operator" {
  app_role_id         = local.default_access_role_id
  principal_object_id = var.operator_object_id
  resource_object_id  = azuread_service_principal.rancher.object_id
}

# Admin consent for the two Graph permissions, given by you when you apply.
resource "azuread_app_role_assignment" "rancher_graph" {
  for_each = local.rancher_graph_roles

  app_role_id         = data.azuread_service_principal.microsoft_graph.app_role_ids[each.value]
  principal_object_id = azuread_service_principal.rancher.object_id
  resource_object_id  = data.azuread_service_principal.microsoft_graph.object_id
}

# --- The tool gateway and the read server (plan Step 33; ADR-0014, ADR-0022) ------
# Two audiences, one per hop, so that a token for one hop is refused at the
# other (BR9.2):
#   - sre-lab-tool-gateway: the agent identity asks for a token for it, and the
#     gateway's policy checks the token's audience and its oid (the agent's);
#   - sre-lab-mcp: the gateway asks for a token for it with its own managed
#     identity, and the read server's Container Apps authentication admits that
#     identity alone.
# Neither registration has an app role, a credential or a redirect URI; no
# token for either can do anything but reach that one hop.

locals {
  tool_audiences = {
    tool_gateway = "sre-lab-tool-gateway"
    read_server  = "sre-lab-mcp"
  }
}

resource "azuread_application" "tool_audience" {
  for_each = local.tool_audiences

  display_name     = each.value
  sign_in_audience = "AzureADMyOrg"

  lifecycle {
    # Set by azuread_application_identifier_uri below.
    ignore_changes = [identifier_uris]
  }
}

resource "azuread_application_identifier_uri" "tool_audience" {
  for_each = local.tool_audiences

  application_id = azuread_application.tool_audience[each.key].id
  identifier_uri = "api://${azuread_application.tool_audience[each.key].client_id}"
}

# Entra issues tokens only for an application that has a service principal in
# the tenant.
resource "azuread_service_principal" "tool_audience" {
  for_each = local.tool_audiences

  client_id = azuread_application.tool_audience[each.key].client_id
}
