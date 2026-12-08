# Private values, never in Git and with no default (infrastructure-specification.md,
# "Values kept outside Git"). On your terminal tools/tf.sh reads them from the App
# Configuration store and passes them as TF_VAR_ variables. CI plans with the
# fixed placeholders written in .github/workflows/terraform.yml.
#
# The store also holds allowlist-cidrs (used by the lab layer) and, from later
# PRs, claude-org-name, claude-country-code and hosted-agent-principal-id. A
# variable is declared here when this layer first uses it.

variable "operator_email" {
  description = "Your email address: the budget alerts go to it (REQ-130). App Configuration key operator-email."
  type        = string
  sensitive   = true

  validation {
    condition     = can(regex("^[^@[:space:]]+@[^@[:space:]]+$", var.operator_email))
    error_message = "Give one email address."
  }
}

variable "operator_object_id" {
  description = "Your Entra object ID: the Key Vault officer roles, the only user assigned to the Rancher sign-in, your data roles on the pipeline, and the owner of the two secure-webhook registrations. It must be the account that applies this root. App Configuration key operator-object-id."
  type        = string
  sensitive   = true

  validation {
    condition     = can(regex("^[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}$", var.operator_object_id))
    error_message = "Give an object ID as a GUID."
  }
}

variable "domain_name" {
  description = "The domain you own, without the lab label: the DNS child zone is lab.<domain_name>. App Configuration key domain-name."
  type        = string
  sensitive   = true

  validation {
    condition     = can(regex("^([a-z0-9]([a-z0-9-]*[a-z0-9])?\\.)+[a-z]{2,}$", var.domain_name))
    error_message = "Give a domain name in lower case, such as example.com, with no trailing dot."
  }
}

# Not private.

variable "budget_amount_usd" {
  description = "The monthly Azure budget for the lab subscription, in US dollars (REQ-130)."
  type        = number
  default     = 200
}

variable "budget_start_date" {
  description = "First day of the budget's first month, in UTC. Azure accepts only the first day of a month, and refuses a change after the budget exists."
  type        = string
  default     = "2026-12-01T00:00:00Z"
}
