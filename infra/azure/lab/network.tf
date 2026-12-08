# The lab network (LC15; REQ-020, REQ-020.1, BR8.1). One virtual network, two
# subnets and no NAT gateway: AKS reaches out through its own Standard load
# balancer and one static address, the Rancher host through its public address.
# tools/ci/check_plan.py fails any plan that adds a NAT gateway.

resource "azurerm_virtual_network" "lab" {
  name                = "vnet-sre-lab"
  resource_group_name = azurerm_resource_group.lab.name
  location            = local.location
  address_space       = ["10.40.0.0/16"]
  tags                = local.tags
}

resource "azurerm_subnet" "aks" {
  name                 = "snet-aks"
  resource_group_name  = azurerm_resource_group.lab.name
  virtual_network_name = azurerm_virtual_network.lab.name
  address_prefixes     = ["10.40.0.0/22"]

  # Outbound only through the cluster's load balancer, never Azure's implicit
  # default outbound address.
  default_outbound_access_enabled = false
}

resource "azurerm_subnet" "rancher" {
  name                 = "snet-rancher"
  resource_group_name  = azurerm_resource_group.lab.name
  virtual_network_name = azurerm_virtual_network.lab.name
  address_prefixes     = ["10.40.8.0/24"]

  default_outbound_access_enabled = false
}

# AKS nodes: nothing from the internet. The NSG has no rule of its own, so
# Azure's default rules apply: traffic inside the virtual network and from
# Azure's load balancer probe is allowed, everything else inbound is denied.
resource "azurerm_network_security_group" "aks" {
  name                = "nsg-sre-lab-aks"
  resource_group_name = azurerm_resource_group.lab.name
  location            = local.location
  tags                = local.tags
}

resource "azurerm_subnet_network_security_group_association" "aks" {
  subnet_id                 = azurerm_subnet.aks.id
  network_security_group_id = azurerm_network_security_group.aks.id
}

# The Rancher host: 443 from your allow-listed ranges and from AKS's outbound
# address, whose cluster agents dial out to Rancher. Everything else inbound is
# denied, including from inside the virtual network; there is no SSH
# (REQ-021.1, REQ-020.1). The read server LC19 has the one other rule, 443 from
# its own subnet, in read_server.tf (ADR-0022).
resource "azurerm_network_security_group" "rancher" {
  name                = "nsg-sre-lab-rancher"
  resource_group_name = azurerm_resource_group.lab.name
  location            = local.location
  tags                = local.tags
}

resource "azurerm_network_security_rule" "rancher_https_allowlist" {
  name                        = "allow-https-from-allowlist"
  resource_group_name         = azurerm_resource_group.lab.name
  network_security_group_name = azurerm_network_security_group.rancher.name
  priority                    = 100
  direction                   = "Inbound"
  access                      = "Allow"
  protocol                    = "Tcp"
  source_port_range           = "*"
  destination_port_range      = "443"
  source_address_prefixes     = var.allowlist_cidrs
  destination_address_prefix  = "*"
}

resource "azurerm_network_security_rule" "rancher_https_aks" {
  name                        = "allow-https-from-aks-outbound"
  resource_group_name         = azurerm_resource_group.lab.name
  network_security_group_name = azurerm_network_security_group.rancher.name
  priority                    = 110
  direction                   = "Inbound"
  access                      = "Allow"
  protocol                    = "Tcp"
  source_port_range           = "*"
  destination_port_range      = "443"
  source_address_prefix       = azurerm_public_ip.aks_outbound.ip_address
  destination_address_prefix  = "*"
}

resource "azurerm_network_security_rule" "rancher_deny_inbound" {
  name                        = "deny-all-other-inbound"
  resource_group_name         = azurerm_resource_group.lab.name
  network_security_group_name = azurerm_network_security_group.rancher.name
  priority                    = 4096
  direction                   = "Inbound"
  access                      = "Deny"
  protocol                    = "*"
  source_port_range           = "*"
  destination_port_range      = "*"
  source_address_prefix       = "*"
  destination_address_prefix  = "*"
}

resource "azurerm_subnet_network_security_group_association" "rancher" {
  subnet_id                 = azurerm_subnet.rancher.id
  network_security_group_id = azurerm_network_security_group.rancher.id

  # The rules are in place before the subnet, and so the VM, is behind the NSG.
  depends_on = [
    azurerm_network_security_rule.rancher_https_allowlist,
    azurerm_network_security_rule.rancher_https_aks,
    azurerm_network_security_rule.rancher_https_read_server,
    azurerm_network_security_rule.rancher_deny_inbound,
  ]
}

# The two public addresses of the lab: static, Standard, no zones.
resource "azurerm_public_ip" "aks_outbound" {
  name                = "pip-sre-lab-aks-outbound"
  resource_group_name = azurerm_resource_group.lab.name
  location            = local.location
  allocation_method   = "Static"
  sku                 = "Standard"
  tags                = local.tags
}

resource "azurerm_public_ip" "rancher" {
  name                = "pip-sre-lab-rancher"
  resource_group_name = azurerm_resource_group.lab.name
  location            = local.location
  allocation_method   = "Static"
  sku                 = "Standard"
  tags                = local.tags
}
