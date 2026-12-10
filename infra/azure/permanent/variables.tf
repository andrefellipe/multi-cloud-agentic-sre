# Private values, never in Git and with no default (infrastructure-specification.md,
# "Values kept outside Git"). On your terminal tools/tf.sh reads them from the App
# Configuration store and passes them as TF_VAR_ variables. CI plans with the
# fixed placeholders written in .github/workflows/terraform.yml.
#
# The store also holds allowlist-cidrs and read-server-image-digest, which the
# lab layer uses. A variable is declared here when this layer first uses it.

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

variable "claude_org_name" {
  description = "The billing organisation's name that Anthropic's Marketplace terms ask for on every Claude deployment (modelProviderData.organizationName; ADR-0013). App Configuration key claude-org-name."
  type        = string
  sensitive   = true

  validation {
    condition     = length(trimspace(var.claude_org_name)) > 0
    error_message = "Give the billing organisation's name."
  }
}

variable "claude_country_code" {
  description = "The billing country, as two capital letters (modelProviderData.countryCode). App Configuration key claude-country-code."
  type        = string
  sensitive   = true

  validation {
    condition     = can(regex("^[A-Z]{2}$", var.claude_country_code))
    error_message = "Give a two-letter country code in capitals, such as US."
  }
}

variable "hosted_agent_principal_id" {
  description = "The object ID of the hosted agent's Entra agent identity, which Foundry creates when tools/deploy/hosted_agent.py deploys the agent. Empty until then: the first apply makes everything around the agent, and the second apply, with this set, gives the identity its roles, admits it at the tool gateway and connects the starter (hosted_agent.tf). App Configuration key hosted-agent-principal-id."
  type        = string
  sensitive   = true
  default     = ""

  validation {
    condition     = var.hosted_agent_principal_id == "" || can(regex("^[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}$", var.hosted_agent_principal_id))
    error_message = "Give an object ID as a GUID, or leave it empty before the agent's first deployment."
  }
}

# Kept in the App Configuration store as coding-agent-object-id, which you set
# once after creating the coding agent's Entra user
# (docs/runbooks/u2-coding-agent-guardrails.md, step 3); tools/tf.sh passes it
# to Terraform like the values above.
variable "coding_agent_object_id" {
  description = "The object ID of the coding agent's own Entra user, the one principal of its read-only role (coding_agent_role.tf, REQ-013.2)."
  type        = string
  sensitive   = true

  validation {
    condition     = can(regex("^[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}$", var.coding_agent_object_id))
    error_message = "Give the coding agent's Entra object ID as a GUID."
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
