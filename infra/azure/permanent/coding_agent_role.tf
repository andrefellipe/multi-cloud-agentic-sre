# The coding agent's read-only role and its one assignment (GC11; REQ-013.2,
# SD-5, SD-11; cicd-pipeline.md of u2, section 5).
#
# The coding agent signs in to Azure as its own Entra user, from its own Azure
# CLI folder. This role is all that user holds: reads of the lab
# subscription's control plane, with the reads that return secrets excluded,
# and no data actions, so Key Vault secret, key and certificate contents and
# storage data stay out of reach.
#
# The assignment sits at the subscription by design (REQ-013.2), wider than one
# resource. tools/ci/check_plan.py's role-scope rule (REQ-102.1) refuses such an
# assignment, with one exception for this assignment alone: in this root, at
# the subscription, to the role definition below, whose actions all end in
# /read, with no data actions and the subscription as its only assignable
# scope, and to a principal of type User.
#
# The user's object ID never enters Git: var.coding_agent_object_id comes from
# the App Configuration store's key coding-agent-object-id, which tools/tf.sh
# passes to Terraform (docs/runbooks/u2-coding-agent-guardrails.md, step 3). CI
# plans with the zero GUID.
#
# Keep this file's shape fixed. The read-only-role check reads it as text,
# without running Terraform (SD-11, step 1): one role definition and one
# assignment; actions, not_actions and data_actions as literal string lists;
# assignable_scopes as the one subscription reference; the principal ID from
# the variable. Any other shape fails that check as role-text-unreadable. This
# path is protected: a change needs the owner's label.
#
# not_actions holds the Azure operations behind the guard's secretReads list
# (BR3.8), each confirmed with `az provider operation show` (plan Step 20). Most
# are POST actions that */read does not grant anyway; they are listed so the
# role says in one place what it must never hold, and a later widening of
# actions cannot bring them back. The Key Vault entries map to data actions such
# as Microsoft.KeyVault/vaults/secrets/getSecret/action, and storage blob, file
# and queue downloads map to storage data actions. Those are not listed here:
# not_actions cannot exclude a data action, and this role grants none, which
# is what keeps them out (data_actions is empty).

resource "azurerm_role_definition" "coding_agent_read_only" {
  name        = "sre-lab-coding-agent-read-only"
  scope       = data.azurerm_subscription.current.id
  description = "The coding agent's read-only role: reads of the lab subscription's control plane, the secret reads excluded, no data actions (REQ-013.2)."

  permissions {
    actions = [
      "*/read",
    ]
    not_actions = [
      "Microsoft.Storage/storageAccounts/listKeys/action",
      "Microsoft.ContainerService/managedClusters/listClusterUserCredential/action",
      "Microsoft.ContainerService/managedClusters/listClusterAdminCredential/action",
      "Microsoft.ContainerService/managedClusters/listClusterMonitoringUserCredential/action",
      "Microsoft.ContainerRegistry/registries/listCredentials/action",
      "Microsoft.Web/sites/config/list/action",
      "Microsoft.Web/sites/publishxml/action",
      "Microsoft.Web/sites/host/listkeys/action",
      "Microsoft.DocumentDB/databaseAccounts/listKeys/action",
      "Microsoft.DocumentDB/databaseAccounts/listConnectionStrings/action",
      "Microsoft.ServiceBus/namespaces/authorizationRules/listKeys/action",
      "Microsoft.OperationalInsights/workspaces/sharedKeys/action",
      "Microsoft.CognitiveServices/accounts/listKeys/action",
    ]
    data_actions = []
  }

  assignable_scopes = [data.azurerm_subscription.current.id]
}

resource "azurerm_role_assignment" "coding_agent_read_only" {
  scope              = data.azurerm_subscription.current.id
  role_definition_id = azurerm_role_definition.coding_agent_read_only.role_definition_resource_id
  principal_id       = var.coding_agent_object_id
  principal_type     = "User"
}
