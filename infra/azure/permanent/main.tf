# The permanent layer of the lab on Azure (plan Step 10; infrastructure-specification.md,
# "Root modules and layers"). Everything here has no hourly charge, and teardown
# never touches it. The lab layer reads this layer's outputs; this layer never
# refers to the lab layer (SC-5).
#
# It holds the base (the resource group, the DNS child zone, the two Key
# Vaults, the Rancher host's identity and the Entra app registrations), the
# telemetry stores, the alert rules and their action groups
# (monitoring.tf), and the pipeline: Service Bus (service_bus.tf), the incident
# ledger (cosmos.tf) and the four function apps (functions.tf). PR 5 adds the
# Foundry resource, the registry and the tool gateway. u3 adds the lab stop
# job: a fifth function app, its containers and data roles in cosmos.tf, its
# control-plane roles (lab_stop.tf) and its alert rules (lab_stop_alerts.tf).
#
# infra/azure/bootstrap.sh, not this root, creates the state storage, the App
# Configuration store and the CI plan identity. The budget has a root of its
# own, infra/azure/budget, since u3 (budget.tf here says why).

data "azurerm_client_config" "current" {}

data "azurerm_subscription" "current" {}

locals {
  # Key Vault names are global. The suffix is derived from the subscription ID,
  # so it is stable, needs no extra provider, and reveals nothing.
  name_suffix = substr(sha256(data.azurerm_client_config.current.subscription_id), 0, 6)

  lab_zone_name    = "lab.${var.domain_name}"
  rancher_hostname = "rancher.${local.lab_zone_name}"

  # The lab's operations settings: one file for this root, the lab root, the
  # stop job and the lab tool (agents/contracts/lab_operations.py checks it).
  # This root reads the job's sections into its app settings, the record
  # expiry into lab-stop-runs, and the reminder's threshold, repeat and cost
  # into alert rule AR-4. A change reaches the job when this root is applied.
  lab_operations = jsondecode(file("${path.module}/../lab-operations.json"))
}

resource "azurerm_resource_group" "permanent" {
  name     = "rg-sre-lab"
  location = local.location
  tags     = local.tags
}
