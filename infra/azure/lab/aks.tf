# The workload cluster (LC16; REQ-020, REQ-020.1, BR8.1): AKS on the free tier,
# two nodes with no public addresses, Entra-only access, and the API server open
# only to your allow-listed ranges. Rancher imports it; its agents dial out to
# Rancher, so Rancher needs no route to the API server.

# The cluster's own control-plane identity. AKS needs it to join nodes and its
# load balancer to a subnet and to a public address that it did not create
# itself. Both roles are scoped to that one subnet and that one address
# (SD-1, REQ-102.1).
resource "azurerm_user_assigned_identity" "aks" {
  name                = "id-aks-sre-lab"
  resource_group_name = azurerm_resource_group.lab.name
  location            = local.location
  tags                = local.tags
}

resource "azurerm_role_assignment" "aks_subnet" {
  scope                = azurerm_subnet.aks.id
  role_definition_name = "Network Contributor"
  principal_id         = azurerm_user_assigned_identity.aks.principal_id
  principal_type       = "ServicePrincipal"
}

resource "azurerm_role_assignment" "aks_outbound_ip" {
  scope                = azurerm_public_ip.aks_outbound.id
  role_definition_name = "Network Contributor"
  principal_id         = azurerm_user_assigned_identity.aks.principal_id
  principal_type       = "ServicePrincipal"
}

resource "azurerm_kubernetes_cluster" "lab" {
  name                = "aks-sre-lab"
  resource_group_name = azurerm_resource_group.lab.name
  location            = local.location
  dns_prefix          = "aks-sre-lab"
  sku_tier            = "Free"

  # A version in AKS standard support, not long-term support (BR8.1).
  kubernetes_version = var.kubernetes_version
  support_plan       = "KubernetesOfficial"

  # AKS copies the cluster's tags onto this resource group and what it creates
  # in it, so the tag scan covers the nodes, their disks and the load balancer.
  node_resource_group = "rg-sre-lab-aks-nodes"

  # Entra ID only: no local accounts, and Kubernetes authorization through
  # Azure RBAC (REQ-020.1).
  local_account_disabled            = true
  role_based_access_control_enabled = true

  azure_active_directory_role_based_access_control {
    azure_rbac_enabled = true
    tenant_id          = data.azurerm_client_config.current.tenant_id
  }

  # Not private: a private API server would need a VPN or a jump host to reach
  # from your terminal. AKS adds its own outbound address to these ranges.
  api_server_access_profile {
    authorized_ip_ranges = var.allowlist_cidrs
  }

  # Pods reach Azure through workload identity, not the node's identity (SD-7).
  oidc_issuer_enabled       = true
  workload_identity_enabled = true

  identity {
    type         = "UserAssigned"
    identity_ids = [azurerm_user_assigned_identity.aks.id]
  }

  default_node_pool {
    name           = "system"
    vm_size        = var.node_vm_size
    node_count     = var.node_count
    vnet_subnet_id = azurerm_subnet.aks.id

    auto_scaling_enabled   = false
    node_public_ip_enabled = false
    os_disk_type           = "Managed"
    os_disk_size_gb        = 64

    tags = local.tags

    # AKS gives a pool created without upgrade settings a 10% surge, and the
    # provider reads it back, so without this block every plan tries to remove
    # it (terraform-provider-azurerm issue 24020). Declared as Azure reports it:
    # the plan stays clean and Azure is unchanged. On this pool 10% is one extra
    # node during an upgrade (REQ-020). If a plan ever shows
    # drain_timeout_in_minutes or undrainable_node_behavior forcing replacement,
    # AKS has begun reporting a value for it: declare that value here, and do
    # not apply the replacement.
    upgrade_settings {
      max_surge = "10%"
    }
  }

  network_profile {
    network_plugin      = "azure"
    network_plugin_mode = "overlay"
    pod_cidr            = "10.244.0.0/16"
    service_cidr        = "10.41.0.0/16"
    dns_service_ip      = "10.41.0.10"
    load_balancer_sku   = "standard"
    outbound_type       = "loadBalancer"

    load_balancer_profile {
      outbound_ip_address_ids = [azurerm_public_ip.aks_outbound.id]
    }
  }

  # No node auto-provisioning: the pool above is the whole cluster.
  node_provisioning_profile {
    mode = "Manual"
  }

  # The managed Prometheus add-on. monitoring.tf associates the cluster with the
  # permanent layer's data collection rule; what the add-on scrapes is set in
  # Git (platform/overlays/azure).
  monitor_metrics {
    annotations_allowed = null
    labels_allowed      = null
  }

  tags = local.tags

  depends_on = [
    azurerm_role_assignment.aks_subnet,
    azurerm_role_assignment.aks_outbound_ip,
    azurerm_subnet_network_security_group_association.aks,
  ]
}

# With local accounts off, this is how you reach the cluster: to apply
# Rancher's registration manifest after each rebuild, and to look around.
resource "azurerm_role_assignment" "operator_cluster_admin" {
  scope                = azurerm_kubernetes_cluster.lab.id
  role_definition_name = "Azure Kubernetes Service RBAC Cluster Admin"
  principal_id         = var.operator_object_id
  principal_type       = "User"
}
