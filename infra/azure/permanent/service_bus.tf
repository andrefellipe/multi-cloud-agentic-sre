# The pipeline's two queues (plan Step 28; LC1, LC4, LC8; REQ-120.1, REQ-130.3,
# SC-3). Basic tier: queues, a dead-letter sub-queue for each, Entra data roles.
# Basic has no sessions, duplicate detection or forwarding, and the design uses
# none: the ledger makes a redelivery harmless (BR2).
#
# The namespace's host name is global, so the name carries the subscription's
# suffix, as the Key Vaults do.

locals {
  # Three deliveries, then the queue itself moves the message to its
  # dead-letter sub-queue (ADR-0020). agents/intake/consumer.py holds the same
  # number as its default, and tests/u1/infra pins the two together.
  queue_max_delivery_count = 3
}

resource "azurerm_servicebus_namespace" "lab" {
  name                = "sbns-sre-lab-${local.name_suffix}"
  resource_group_name = azurerm_resource_group.permanent.name
  location            = local.location
  sku                 = "Basic"

  # Entra ID only: no shared access key opens a queue.
  local_auth_enabled            = false
  minimum_tls_version           = "1.2"
  public_network_access_enabled = true

  tags = local.tags
}

# Alerts the intake accepted, waiting for the pipeline (LC1, LC2a to LC2b).
resource "azurerm_servicebus_queue" "alerts" {
  name         = "alerts"
  namespace_id = azurerm_servicebus_namespace.lab.id

  lock_duration                        = "PT30S"
  max_delivery_count                   = local.queue_max_delivery_count
  default_message_ttl                  = "P1D"
  dead_lettering_on_message_expiration = true
}

# Session starts the pipeline asked for, waiting for the starter (LC4, C4).
resource "azurerm_servicebus_queue" "session_starts" {
  name         = "session-starts"
  namespace_id = azurerm_servicebus_namespace.lab.id

  lock_duration                        = "PT30S"
  max_delivery_count                   = local.queue_max_delivery_count
  default_message_ttl                  = "P1D"
  dead_lettering_on_message_expiration = true
}

# --- Who may send and who may receive (SD-1, REQ-102.1) ------------------------------
# One role on one queue each, as the design's identity table has it. Each scope
# is a direct reference to the queue (tools/ci/check_plan.py).
#
# The two receivers hold Data Receiver only. Microsoft's trigger page says the
# Functions scale controller reads a queue's runtime properties to decide when
# to wake an app, which takes Data Owner or a custom role with a read action;
# with Data Receiver alone it "silently falls back to using peek-based message
# estimation". With one instance at most, the only effect is how fast an app
# wakes from zero, and that is measured after the first apply (REQ-120.1's
# 60 s). If it is too slow, the fallback is a custom role with
# Microsoft.ServiceBus/namespaces/queues/read on the one queue; Data Owner
# would also let a receiver send and manage, and is not the fallback.

resource "azurerm_role_assignment" "intake_sends_alerts" {
  scope                = azurerm_servicebus_queue.alerts.id
  role_definition_name = "Azure Service Bus Data Sender"
  principal_id         = module.function_app["intake"].principal_id
  principal_type       = "ServicePrincipal"
}

resource "azurerm_role_assignment" "pipeline_receives_alerts" {
  scope                = azurerm_servicebus_queue.alerts.id
  role_definition_name = "Azure Service Bus Data Receiver"
  principal_id         = module.function_app["pipeline"].principal_id
  principal_type       = "ServicePrincipal"
}

# The pipeline asks for a session start, at intake and from the recovery sweep.
resource "azurerm_role_assignment" "pipeline_sends_session_starts" {
  scope                = azurerm_servicebus_queue.session_starts.id
  role_definition_name = "Azure Service Bus Data Sender"
  principal_id         = module.function_app["pipeline"].principal_id
  principal_type       = "ServicePrincipal"
}

resource "azurerm_role_assignment" "starter_receives_session_starts" {
  scope                = azurerm_servicebus_queue.session_starts.id
  role_definition_name = "Azure Service Bus Data Receiver"
  principal_id         = module.function_app["starter"].principal_id
  principal_type       = "ServicePrincipal"
}
