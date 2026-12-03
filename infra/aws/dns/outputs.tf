output "delegated_name_servers" {
  description = "The name servers lab.<your domain> is delegated to."
  value       = aws_route53_record.lab_delegation.records
}
