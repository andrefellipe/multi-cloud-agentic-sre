# The Kubernetes read server (plan Step 33; LC19; ADR-0022): our own one-tool
# MCP server (agents/read_server), on Azure Container Apps, behind the tool
# gateway (LC7) in the permanent layer.
#
# How it reaches Rancher. The Container Apps environment is a workload-profiles
# environment, Consumption profile only, integrated into the lab network through
# its own /27, which is delegated to it and holds nothing else. Rancher's NSG
# lets that /27, and nothing else new, reach the Rancher VM on 443. The read
# server connects to the VM's private address and names Rancher's host in TLS
# (RANCHER_ADDRESS), so Rancher's certificate is checked against its own name
# and no DNS record is needed: no Private DNS zone, which would also answer for
# the zone's _acme-challenge records. No NAT gateway (BR8.1): the platform gives
# the environment its own outbound address.
#
# Who may call it. Ingress is external, because API Management's Consumption
# tier has no fixed address and no virtual network. Container Apps
# authentication answers 401 to any request without an Entra token for the
# sre-lab-mcp audience, and admits only the gateway's identity among the
# tokens it accepts; the app's own CallerCheck checks the same identity again
# (BR9.2). Ingress is the only way in: the app exposes no other port, the
# environment holds no other app, and the probes are TCP, so no path is left
# open around authentication. In the seconds between the app's creation and
# its authentication settings, a call would still be refused: it has no
# Rancher token, which only the gateway holds.
#
# Nothing here is free while the lab is up: the environment's two public
# addresses and its load balancer bill by the hour, and so does the app's one
# replica, kept up so that a call never waits for a start from zero. Teardown
# removes it all.

variable "read_server_image_digest" {
  description = "The digest of the read server's image in the permanent layer's registry, repository read-server, as `az acr build` reported it: sha256: and 64 hex digits (docs/runbooks/phase-1-skeleton.md). App Configuration key read-server-image-digest."
  type        = string

  validation {
    condition     = can(regex("^sha256:[0-9a-f]{64}$", var.read_server_image_digest))
    error_message = "Give a digest as sha256: and 64 lowercase hex digits."
  }
}

locals {
  read_server = local.permanent.read_server_configuration

  read_server_port      = 8080
  read_server_namespace = "otel-demo"
  read_server_image     = "${local.read_server.registry_login_server}/read-server@${var.read_server_image_digest}"
}

resource "azurerm_subnet" "read_server" {
  name                 = "snet-read-server"
  resource_group_name  = azurerm_resource_group.lab.name
  virtual_network_name = azurerm_virtual_network.lab.name
  address_prefixes     = ["10.40.9.0/27"]

  # The environment's own load balancer and public address carry its traffic
  # out; nothing uses Azure's implicit default outbound address.
  default_outbound_access_enabled = false

  delegation {
    name = "container-apps"

    service_delegation {
      name    = "Microsoft.App/environments"
      actions = ["Microsoft.Network/virtualNetworks/subnets/join/action"]
    }
  }
}

# The one new way into the Rancher host: 443 from the read server's subnet.
resource "azurerm_network_security_rule" "rancher_https_read_server" {
  name                        = "allow-https-from-read-server"
  resource_group_name         = azurerm_resource_group.lab.name
  network_security_group_name = azurerm_network_security_group.rancher.name
  priority                    = 120
  direction                   = "Inbound"
  access                      = "Allow"
  protocol                    = "Tcp"
  source_port_range           = "*"
  destination_port_range      = "443"
  source_address_prefix       = azurerm_subnet.read_server.address_prefixes[0]
  destination_address_prefix  = azurerm_network_interface.rancher.private_ip_address
}

# azapi, as for the app below: azurerm's container app reads the app's secrets
# on every plan, which the CI plan identity may not do.
resource "azapi_resource" "read_server_environment" {
  type      = "Microsoft.App/managedEnvironments@2024-03-01"
  name      = "cae-sre-lab"
  parent_id = azurerm_resource_group.lab.id
  location  = local.location
  tags      = local.tags

  body = {
    properties = {
      vnetConfiguration = {
        infrastructureSubnetId = azurerm_subnet.read_server.id
        internal               = false
      }
      workloadProfiles = [
        {
          name                = "Consumption"
          workloadProfileType = "Consumption"
        }
      ]
      # Console and system logs go to log-sre-lab through the diagnostic
      # setting below: no workspace key is handed over.
      appLogsConfiguration = {
        destination = "azure-monitor"
      }
      zoneRedundant = false
    }
  }
}

resource "azurerm_monitor_diagnostic_setting" "read_server_environment" {
  name                       = "to-log-sre-lab"
  target_resource_id         = azapi_resource.read_server_environment.id
  log_analytics_workspace_id = local.permanent.log_analytics_workspace_id

  enabled_log {
    category = "ContainerAppConsoleLogs"
  }

  enabled_log {
    category = "ContainerAppSystemLogs"
  }
}

resource "azapi_resource" "read_server" {
  type      = "Microsoft.App/containerApps@2024-03-01"
  name      = "ca-read-server"
  parent_id = azurerm_resource_group.lab.id
  location  = local.location
  tags      = local.tags

  # Pulls its image with this identity, which holds AcrPull on the registry
  # alone (infra/azure/permanent/registry.tf). The app uses it for nothing else.
  identity {
    type         = "UserAssigned"
    identity_ids = [local.read_server.identity_id]
  }

  # Azure answers the ingress transport capitalised ("Http"), and an update
  # would follow on every plan without this, because the gateway's
  # read-server-url waits for the app's address. Its values do not depend on
  # letter case. Set on 2026-12-08, after the first lab apply; one update of
  # the app records it, and plans after it are clean.
  ignore_casing = true

  body = {
    properties = {
      environmentId       = azapi_resource.read_server_environment.id
      workloadProfileName = "Consumption"
      configuration = {
        activeRevisionsMode = "Single"
        ingress = {
          external      = true
          targetPort    = local.read_server_port
          transport     = "http"
          allowInsecure = false
          traffic = [
            {
              latestRevision = true
              weight         = 100
            }
          ]
        }
        registries = [
          {
            server   = local.read_server.registry_login_server
            identity = local.read_server.identity_id
          }
        ]
      }
      template = {
        containers = [
          {
            name  = "read-server"
            image = local.read_server_image
            resources = {
              cpu    = 0.25
              memory = "0.5Gi"
            }
            # The settings agents/read_server/settings.py reads. No token: the
            # gateway sends Rancher's with each call (SD-4). The last two are
            # where its logs and metrics go and the identity it signs in with
            # there (agents/telemetry.py, ADR-0024).
            env = [
              { name = "RANCHER_URL", value = local.read_server.rancher_url },
              { name = "RANCHER_ADDRESS", value = azurerm_network_interface.rancher.private_ip_address },
              { name = "RANCHER_CLUSTER_NAME", value = azurerm_kubernetes_cluster.lab.name },
              { name = "ALLOWED_CALLER_OID", value = local.read_server.gateway_principal_id },
              { name = "ALLOWED_NAMESPACES", value = local.read_server_namespace },
              { name = "RANCHER_TIMEOUT_SECONDS", value = "10" },
              { name = "APPLICATIONINSIGHTS_CONNECTION_STRING", value = local.read_server.telemetry_connection },
              { name = "AZURE_CLIENT_ID", value = local.read_server.identity_client_id },
            ]
            # TCP, so that no probe needs a path that authentication leaves open.
            # In the order Azure answers them, by type, so that a plan does
            # not read the list as changed.
            probes = [
              {
                type          = "Liveness"
                tcpSocket     = { port = local.read_server_port }
                periodSeconds = 30
              },
              {
                type          = "Readiness"
                tcpSocket     = { port = local.read_server_port }
                periodSeconds = 10
              },
              {
                type          = "Startup"
                tcpSocket     = { port = local.read_server_port }
                periodSeconds = 3
              },
            ]
          }
        ]
        # One replica stays up while the lab runs: a start from zero can take longer than
        # the session's 30-second limit on a tool call (BR5.5). At 0.25 vCPU and 0.5 GiB
        # it costs about US$0.008 an hour idle, only while the lab exists.
        scale = {
          minReplicas = 1
          maxReplicas = 1
        }
      }
    }
  }

  response_export_values = ["properties.configuration.ingress.fqdn"]
}

# Container Apps authentication (Easy Auth), version 1 tokens: a managed
# identity's token for an application that asks for no version is a version 1
# token, issued by sts.windows.net.
resource "azapi_resource" "read_server_auth" {
  type      = "Microsoft.App/containerApps/authConfigs@2024-03-01"
  name      = "current"
  parent_id = azapi_resource.read_server.id

  body = {
    properties = {
      platform = {
        enabled = true
      }
      globalValidation = {
        unauthenticatedClientAction = "Return401"
      }
      identityProviders = {
        azureActiveDirectory = {
          enabled = true
          registration = {
            clientId     = local.read_server.audience_client_id
            openIdIssuer = "https://sts.windows.net/${local.read_server.tenant_id}/"
          }
          validation = {
            allowedAudiences = [
              local.read_server.audience_identifier_uri,
              local.read_server.audience_client_id,
            ]
            defaultAuthorizationPolicy = {
              allowedPrincipals = {
                identities = [local.read_server.gateway_principal_id]
              }
            }
          }
        }
      }
    }
  }
}

# Points the gateway at this read server, once its authentication is on. The
# named value belongs to the permanent layer, which ignores changes to its
# value; destroying this resource changes nothing in Azure, so after a teardown
# the gateway keeps the old address and its calls fail as unreachable until
# the next rebuild writes the new one.
resource "azapi_update_resource" "gateway_read_server_url" {
  type        = "Microsoft.ApiManagement/service/namedValues@2024-05-01"
  resource_id = local.read_server.url_named_value_id

  body = {
    properties = {
      value = "https://${azapi_resource.read_server.output.properties.configuration.ingress.fqdn}"
    }
  }

  depends_on = [azapi_resource.read_server_auth]
}
