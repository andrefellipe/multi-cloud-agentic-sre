# The one AWS resource of the Azure build (plan Step 12; infrastructure design
# Q5): an NS record in your Route 53 zone that delegates lab.<your domain> to
# the Azure DNS zone of infra/azure/permanent. You apply it once, after the
# permanent layer has created that zone and printed its name servers.

provider "aws" {
  # Route 53 is a global service; its API is served from us-east-1.
  region = "us-east-1"

  default_tags {
    tags = local.tags
  }
}

locals {
  # Route 53 records carry no tags; the map is here for anything added later.
  tags = {
    project           = "sre-lab"
    layer             = "permanent"
    "teardown-policy" = "keep"
    unit              = "u1"
  }

  # Route 53 stores name servers with a trailing dot or without; one form keeps
  # the plan stable.
  name_servers = sort([for server in var.azure_name_servers : trimsuffix(lower(server), ".")])
}

resource "aws_route53_record" "lab_delegation" {
  zone_id = var.route53_zone_id
  name    = "lab.${var.domain_name}"
  type    = "NS"
  ttl     = 3600
  records = local.name_servers
}
