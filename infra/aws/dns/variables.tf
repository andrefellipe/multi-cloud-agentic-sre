# All three are yours and have no default: nothing private is in Git. Pass them
# as TF_VAR_ environment variables when you plan and apply (README.md).

variable "route53_zone_id" {
  description = "ID of the Route 53 hosted zone of your domain."
  type        = string
  sensitive   = true

  validation {
    condition     = can(regex("^Z[A-Z0-9]+$", var.route53_zone_id))
    error_message = "Give a hosted zone ID, which starts with Z."
  }
}

variable "domain_name" {
  description = "The domain you own, without the lab label; the same value as the App Configuration key domain-name."
  type        = string
  sensitive   = true

  validation {
    condition     = can(regex("^([a-z0-9]([a-z0-9-]*[a-z0-9])?\\.)+[a-z]{2,}$", var.domain_name))
    error_message = "Give a domain name in lower case, such as example.com, with no trailing dot."
  }
}

variable "azure_name_servers" {
  description = "The four name servers of the Azure DNS zone lab.<your domain>: the output dns_zone_name_servers of infra/azure/permanent."
  type        = list(string)

  validation {
    condition     = length(var.azure_name_servers) == 4
    error_message = "Azure DNS gives a zone exactly four name servers."
  }

  validation {
    condition     = alltrue([for server in var.azure_name_servers : can(regex("^ns[0-9]-[0-9]+\\.azure-dns\\.(com|net|org|info)\\.?$", lower(server)))])
    error_message = "Each name server must be an Azure DNS name server, such as ns1-01.azure-dns.com."
  }
}
