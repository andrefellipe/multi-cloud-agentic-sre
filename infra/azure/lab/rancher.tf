# The Rancher host (LC17; REQ-021, REQ-021.1): one Ubuntu VM running K3s,
# Rancher and Fleet at pinned versions, installed by cloud-init at first boot.
# It runs as the identity id-rancher-host from the permanent layer, which can
# reach only its own Key Vault and the TXT records of the DNS child zone.
#
# After each apply you run tools/lab/configure_rancher_azure.py: sign-in, the
# agent's read-only access, the AKS import and Fleet are Rancher configuration,
# not Terraform, so that no token or client secret reaches Terraform state.

locals {
  rancher_hostname = local.permanent.rancher_hostname

  rancher_custom_data = templatefile("${path.module}/templates/rancher-host-cloud-init.sh.tftpl", {
    k3s_version           = var.k3s_version
    k3s_version_url       = replace(var.k3s_version, "+", "%2B")
    k3s_sha256            = var.k3s_sha256
    k3s_install_sha256    = var.k3s_install_script_sha256
    k3s_images_sha256     = var.k3s_airgap_images_sha256
    pod_cidr              = var.rancher_pod_cidr
    rancher_image_tag     = "v${var.rancher_chart_version}@${var.rancher_image_digest}"
    rancher_chart_version = var.rancher_chart_version
    rancher_chart_sha256  = var.rancher_chart_sha256
    lego_version          = var.lego_version
    lego_sha256           = var.lego_sha256
    acme_server           = var.acme_server
    rancher_hostname      = local.rancher_hostname
    rancher_key_vault_url = local.permanent.rancher_key_vault_uri
    identity_client_id    = local.permanent.rancher_host_identity.client_id
    tenant_id             = data.azurerm_client_config.current.tenant_id
    dns_subscription_id   = data.azurerm_client_config.current.subscription_id
    dns_resource_group    = local.permanent.resource_group_name
    dns_zone_name         = local.permanent.dns_zone_name
    key_vault_helper_b64  = filebase64("${path.module}/../../../tools/lab/rancher_host/key_vault.py")
  })
}

resource "azurerm_network_interface" "rancher" {
  name                = "nic-sre-rancher"
  resource_group_name = azurerm_resource_group.lab.name
  location            = local.location
  tags                = local.tags

  ip_configuration {
    name                          = "primary"
    subnet_id                     = azurerm_subnet.rancher.id
    private_ip_address_allocation = "Dynamic"
    public_ip_address_id          = azurerm_public_ip.rancher.id
  }
}

# Azure refuses to create a Linux VM with no login method, and nobody is meant
# to log in to this one: admin access is `az vm run-command` (REQ-020.1), port
# 22 is closed by the NSG and the SSH server is stopped at first boot. So the
# VM gets a key pair that Azure generates at apply and whose private half
# nobody keeps:
#   - the first resource is an empty Azure SSH public key resource;
#   - the action asks Azure to generate the pair. Azure returns the private key
#     once, in that response only, and does not store it. Of the response, the
#     action keeps the public key alone (response_export_values), so the private
#     key reaches neither Terraform state nor any file.
# No key is written in Git, and none of yours is involved.
resource "azapi_resource" "rancher_login_key" {
  type      = "Microsoft.Compute/sshPublicKeys@2024-11-01"
  name      = "ssh-sre-rancher-unused"
  parent_id = azurerm_resource_group.lab.id
  location  = local.location
  tags      = local.tags

  body = {
    properties = {}
  }

  # Azure fills the public key in when the pair is generated.
  lifecycle {
    ignore_changes = [body]
  }
}

resource "azapi_resource_action" "rancher_login_key_pair" {
  type        = "Microsoft.Compute/sshPublicKeys@2024-11-01"
  resource_id = azapi_resource.rancher_login_key.id
  action      = "generateKeyPair"
  method      = "POST"

  # Only this field of the response is kept. Never add privateKey here.
  response_export_values = ["publicKey"]
}

resource "azurerm_linux_virtual_machine" "rancher" {
  name                = "vm-sre-rancher"
  resource_group_name = azurerm_resource_group.lab.name
  location            = local.location
  size                = var.rancher_vm_size

  network_interface_ids = [azurerm_network_interface.rancher.id]

  # Trusted Launch.
  secure_boot_enabled = true
  vtpm_enabled        = true

  # Azure requires a login method. Nobody holds this key's private half (see
  # above), port 22 is closed and the SSH server is stopped.
  admin_username                  = "labadmin"
  disable_password_authentication = true

  admin_ssh_key {
    username   = "labadmin"
    public_key = azapi_resource_action.rancher_login_key_pair.output.publicKey
  }

  identity {
    type         = "UserAssigned"
    identity_ids = [local.permanent.rancher_host_identity.id]
  }

  os_disk {
    name                 = "osdisk-sre-rancher"
    caching              = "ReadWrite"
    storage_account_type = "StandardSSD_LRS"
    disk_size_gb         = 64
  }

  source_image_reference {
    publisher = "Canonical"
    offer     = "ubuntu-24_04-lts"
    sku       = "server"
    version   = var.rancher_image_version
  }

  custom_data = base64encode(local.rancher_custom_data)

  tags = local.tags

  # The NSG is on the subnet before the VM gets its address.
  depends_on = [azurerm_subnet_network_security_group_association.rancher]
}

# REQ-131: Azure stops and deallocates the Rancher host every night, so a lab
# left up does not pay for this machine around the clock. Deallocated, the VM
# costs only its disk and its public address. Nothing starts it again: you do,
# with `az vm start --resource-group rg-sre-lab-env --name vm-sre-rancher`, and K3s
# and Rancher come back as services. The AKS nodes are not covered: AKS has no
# schedule of its own, so `tools/tf.sh lab destroy` is still what ends the
# lab's cost.
resource "azurerm_dev_test_global_vm_shutdown_schedule" "rancher" {
  virtual_machine_id = azurerm_linux_virtual_machine.rancher.id
  location           = local.location
  enabled            = true

  daily_recurrence_time = var.rancher_shutdown_time
  timezone              = var.rancher_shutdown_timezone

  # No warning mail: it would need your address in this layer, and the
  # schedule is fixed and written here.
  notification_settings {
    enabled = false
  }

  tags = local.tags
}

# rancher.lab.<your domain>, in the permanent layer's zone, re-pointed at each
# rebuild. The record belongs to this layer and goes with it at teardown.
resource "azurerm_dns_a_record" "rancher" {
  name                = "rancher"
  zone_name           = local.permanent.dns_zone_name
  resource_group_name = local.permanent.resource_group_name
  ttl                 = 60
  records             = [azurerm_public_ip.rancher.ip_address]
  tags                = local.tags
}
