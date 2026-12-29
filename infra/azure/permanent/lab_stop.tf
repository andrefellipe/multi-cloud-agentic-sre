# The lab stop job's control-plane roles (u3; infrastructure-specification.md,
# "Control-plane roles"; LSD-2, REQ-152.3). The job's app is in functions.tf,
# its containers and data roles in cosmos.tf, its alert rules in
# lab_stop_alerts.tf.
#
# Four custom roles, each assignable at this subscription alone, as the coding
# agent's role is (coding_agent_role.tf), with plain actions only: no
# not_actions, no data action, no wildcard. The job can read the lab, stop
# the cluster and deallocate the host, and nothing else: no start, restart,
# write, delete or power-off without deallocation.
#
# This root assigns only the group list, at the subscription, because the job
# must find which of the lab's groups exist, and a group that does not exist
# cannot hold an assignment. The lab root assigns the other three, each on one
# group or resource, with the IDs this root outputs (outputs.tf), so that they
# come and go with the lab (SC-5).
#
# tools/ci/check_plan.py holds each definition's list and each assignment's
# references (rule lab-stop-roles), and lets the group list's assignment pass
# role-scope as its second exception.
#
# The Azure names carry the sre-lab- prefix of the coding agent's role, since
# a custom role's name must be unique across the tenant.

resource "azurerm_role_definition" "lab_stop_group_list" {
  name        = "sre-lab-stop-group-list"
  scope       = data.azurerm_subscription.current.id
  description = "The lab stop job: lists the subscription's resource groups, to find which of the lab's groups exist. Nothing inside a group (REQ-152.3)."

  permissions {
    actions = [
      "Microsoft.Resources/subscriptions/resourceGroups/read",
    ]
  }

  assignable_scopes = [data.azurerm_subscription.current.id]
}

resource "azurerm_role_definition" "lab_stop_reader" {
  name        = "sre-lab-stop-reader"
  scope       = data.azurerm_subscription.current.id
  description = "The lab stop job: reads one lab group, its resources, the cluster and the host with its power state. Assigned by the lab root on each lab group (REQ-152.3)."

  permissions {
    actions = [
      "Microsoft.Resources/subscriptions/resourceGroups/read",
      "Microsoft.Resources/subscriptions/resourceGroups/resources/read",
      "Microsoft.ContainerService/managedClusters/read",
      "Microsoft.Compute/virtualMachines/read",
      "Microsoft.Compute/virtualMachines/instanceView/read",
    ]
  }

  assignable_scopes = [data.azurerm_subscription.current.id]
}

resource "azurerm_role_definition" "lab_stop_cluster" {
  name        = "sre-lab-stop-cluster"
  scope       = data.azurerm_subscription.current.id
  description = "The lab stop job: reads and stops the lab's AKS cluster, and cannot start it. Assigned by the lab root on the cluster (REQ-152.3)."

  permissions {
    actions = [
      "Microsoft.ContainerService/managedClusters/read",
      "Microsoft.ContainerService/managedClusters/stop/action",
    ]
  }

  assignable_scopes = [data.azurerm_subscription.current.id]
}

resource "azurerm_role_definition" "lab_stop_host" {
  name        = "sre-lab-stop-host"
  scope       = data.azurerm_subscription.current.id
  description = "The lab stop job: reads and deallocates the Rancher host, and cannot start, restart or power it off. Assigned by the lab root on the host (REQ-152.3)."

  permissions {
    actions = [
      "Microsoft.Compute/virtualMachines/read",
      "Microsoft.Compute/virtualMachines/deallocate/action",
    ]
  }

  assignable_scopes = [data.azurerm_subscription.current.id]
}

# The one assignment at the subscription: the group list. Its scope and role
# are written as direct references, which is how role-scope's second
# exception knows it (tools/ci/check_plan.py).
resource "azurerm_role_assignment" "lab_stop_lists_groups" {
  scope              = data.azurerm_subscription.current.id
  role_definition_id = azurerm_role_definition.lab_stop_group_list.role_definition_resource_id
  principal_id       = module.function_app["labstop"].principal_id
  principal_type     = "ServicePrincipal"
}
