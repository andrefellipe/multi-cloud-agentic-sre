# A private value, never in Git and with no default (infrastructure-specification.md,
# "Values kept outside Git"). On your terminal tools/tf.sh reads it from the App
# Configuration store and passes it as a TF_VAR_ variable; it passes this root
# no other private value. CI plans with the fixed placeholder written in
# .github/workflows/terraform.yml.

variable "operator_email" {
  description = "Your email address: the budget's alerts go to it (REQ-130). App Configuration key operator-email."
  type        = string
  sensitive   = true

  validation {
    condition     = can(regex("^[^@[:space:]]+@[^@[:space:]]+$", var.operator_email))
    error_message = "Give one email address."
  }
}

# Not private. Moved unchanged from infra/azure/permanent (u3, BR6.1).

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
