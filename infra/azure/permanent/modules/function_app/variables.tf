variable "key" {
  description = "The app's short name: intake, pipeline, starter or notifier. It names the identity (id-func-<key>), the plan and the app."
  type        = string

  validation {
    condition     = can(regex("^[a-z]{3,10}$", var.key))
    error_message = "Give 3 to 10 lower-case letters: the storage account's name is built from it and allows nothing else."
  }
}

variable "name_suffix" {
  description = "The suffix of this subscription's globally named resources. The app's host name and the storage account's name are global."
  type        = string
}

variable "resource_group_name" {
  description = "The resource group everything of the app is created in."
  type        = string
}

variable "resource_group_id" {
  description = "The same resource group's ID: azapi names a resource's parent by ID."
  type        = string
}

variable "location" {
  description = "The Azure region."
  type        = string
}

variable "tags" {
  description = "The tags every resource carries (REQ-131.1)."
  type        = map(string)
}

variable "http_concurrency" {
  description = "For an app with an HTTP trigger, the most requests one instance handles at once (REQ-130.3). Null for an app with no HTTP trigger."
  type        = number
  default     = null
}

variable "service_bus_trigger_host_name" {
  description = "For an app with a Service Bus trigger, the namespace's fully qualified host name: the trigger's connection, ServiceBusConnection, then signs in as the app's identity. Null for an app with no such trigger."
  type        = string
  default     = null
}

variable "telemetry_connection_string" {
  description = "The connection string of the Application Insights resource the app writes to. With local authentication off there, it is an address, not a credential."
  type        = string
  sensitive   = true
}

variable "app_settings" {
  description = "The app's own settings, added to the ones every app gets (identity, host storage, telemetry). No secret: a secret is read from Key Vault at run time."
  type        = map(string)
  default     = {}
}
