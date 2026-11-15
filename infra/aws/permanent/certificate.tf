# The TLS certificate for rancher.<domain>, used by both Rancher load balancers in
# the lab layer (infrastructure-design Q1, Q4), and the read server's below. They
# live here so that they, and their renewal, survive every teardown. ACM renews
# each on its own while its DNS validation record stays in the zone.

resource "aws_acm_certificate" "rancher" {
  domain_name       = local.rancher_fqdn
  validation_method = "DNS"

  lifecycle {
    create_before_destroy = true
  }
}

locals {
  # One name, so one validation record. Indexing the set keeps the sensitive
  # domain out of for_each, which Terraform refuses for sensitive values.
  rancher_validation = tolist(aws_acm_certificate.rancher.domain_validation_options)[0]
}

resource "aws_route53_record" "rancher_validation" {
  zone_id         = data.aws_route53_zone.public.zone_id
  name            = local.rancher_validation.resource_record_name
  type            = local.rancher_validation.resource_record_type
  records         = [local.rancher_validation.resource_record_value]
  ttl             = 300
  allow_overwrite = true
}

resource "aws_acm_certificate_validation" "rancher" {
  certificate_arn         = aws_acm_certificate.rancher.arn
  validation_record_fqdns = [aws_route53_record.rancher_validation.fqdn]
}

# The Kubernetes read server's name, rancher-mcp.<domain>, on the lab's MCP load
# balancer (LC19, ADR-0002 decision 4). The Gateway trusts only publicly issued
# certificates, so the name needs one although nothing outside the lab VPC can
# reach it. No DNS record points at it: the Gateway reaches the load balancer
# through its private endpoint, by the routing domain, and sends this name for TLS.
resource "aws_acm_certificate" "rancher_mcp" {
  domain_name       = local.rancher_mcp_fqdn
  validation_method = "DNS"

  lifecycle {
    create_before_destroy = true
  }
}

locals {
  rancher_mcp_validation = tolist(aws_acm_certificate.rancher_mcp.domain_validation_options)[0]
}

resource "aws_route53_record" "rancher_mcp_validation" {
  zone_id         = data.aws_route53_zone.public.zone_id
  name            = local.rancher_mcp_validation.resource_record_name
  type            = local.rancher_mcp_validation.resource_record_type
  records         = [local.rancher_mcp_validation.resource_record_value]
  ttl             = 300
  allow_overwrite = true
}

resource "aws_acm_certificate_validation" "rancher_mcp" {
  certificate_arn         = aws_acm_certificate.rancher_mcp.arn
  validation_record_fqdns = [aws_route53_record.rancher_mcp_validation.fqdn]
}
