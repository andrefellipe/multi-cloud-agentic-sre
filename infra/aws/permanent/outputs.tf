# Read by infra/aws/lab through terraform_remote_state, and by you. Outputs that
# carry your domain or an account-bearing ARN are sensitive, so the public plan
# comment never prints them; read one with `terraform output -raw <name>`.

output "rancher_url" {
  description = "Rancher's address, https://rancher.<domain>."
  value       = local.rancher_url
  sensitive   = true
}

output "rancher_certificate_arn" {
  description = "The validated ACM certificate for rancher.<domain>, used by both load balancers."
  value       = aws_acm_certificate_validation.rancher.certificate_arn
  sensitive   = true
}

output "public_zone_id" {
  description = "The public hosted zone of your domain."
  value       = data.aws_route53_zone.public.zone_id
}

output "cognito_user_pool_id" {
  description = "The user pool Rancher signs in through."
  value       = aws_cognito_user_pool.sre_lab.id
}

output "cognito_sign_in_domain" {
  description = "The hosted sign-in domain of the user pool."
  value       = "https://${aws_cognito_user_pool_domain.sre_lab.domain}.auth.${local.region}.amazoncognito.com"
}

output "grafana_url" {
  description = "The Managed Grafana workspace."
  value       = "https://${aws_grafana_workspace.sre_lab.endpoint}"
}

output "ci_plan_role_arn" {
  description = "Store this as the repository secret AWS_PLAN_ROLE_ARN; the workflow masks the account ID it carries."
  value       = aws_iam_role.ci_plan.arn
  sensitive   = true
}

output "ci_plan_role_name" {
  description = "Name of the CI plan role; infra/aws/lab refuses it the Rancher secrets."
  value       = aws_iam_role.ci_plan.name
}

output "prometheus_workspace_id" {
  description = "The Managed Prometheus workspace. Read by infra/aws/lab for the Collector's role, and set once in platform/otel-collector/values-aws.yaml."
  value       = aws_prometheus_workspace.sre_lab.id
}

output "prometheus_endpoint" {
  description = "The workspace's Prometheus endpoint; infra/aws/dashboards points Grafana at it."
  value       = aws_prometheus_workspace.sre_lab.prometheus_endpoint
}

output "lab_alerts_topic_arn" {
  description = "The lab topic (LC1) the alert manager publishes to; the intake subscribes to it."
  value       = aws_sns_topic.lab_alerts.arn
  sensitive   = true
}

output "demo_log_group_name" {
  description = "The demo's log group; infra/aws/lab lets the Collector write to it."
  value       = aws_cloudwatch_log_group.demo.name
}

output "grafana_workspace_id" {
  description = "The Managed Grafana workspace, for creating the dashboards root's short-lived token."
  value       = aws_grafana_workspace.sre_lab.id
}

output "grafana_dashboards_service_account_id" {
  description = "The Grafana service account infra/aws/dashboards applies with."
  value       = aws_grafana_workspace_service_account.dashboards.service_account_id
}

output "incident_table_name" {
  description = "The incident table (LC3)."
  value       = aws_dynamodb_table.incidents.name
}

output "dead_letter_queue_url" {
  description = "The dead-letter queue (LC8), for the check after each demo; its URL carries the account ID."
  value       = aws_sqs_queue.dead_letters.url
  sensitive   = true
}

output "session_start_queue_url" {
  description = "The session-start queue (LC4); its URL carries the account ID."
  value       = aws_sqs_queue.session_starts.url
  sensitive   = true
}

output "intake_function_name" {
  description = "The intake function (LC2), which the replay tool invokes."
  value       = aws_lambda_function.intake.function_name
}

output "notifier_function_name" {
  description = "The notifier function (LC9)."
  value       = aws_lambda_function.notifier.function_name
}

output "functions_package" {
  description = "The package `make package` must have built under build/lambda/ before an apply: named after the hash of its sources."
  value       = basename(local.functions_package)
}

output "runtime_package" {
  description = "The agent runtime's package, built by `make package` beside the functions' one."
  value       = basename(local.runtime_package)
}

output "starter_function_name" {
  description = "The session starter (LC5)."
  value       = aws_lambda_function.starter.function_name
}

output "agent_runtime_id" {
  description = "The agent runtime (LC6); its logs are in /aws/bedrock-agentcore/runtimes/<ID>-DEFAULT."
  value       = aws_bedrockagentcore_agent_runtime.session.agent_runtime_id
}

output "agent_runtime_arn" {
  description = "The agent runtime the starter invokes; its ARN carries the account ID."
  value       = aws_bedrockagentcore_agent_runtime.session.agent_runtime_arn
  sensitive   = true
}

output "runtime_log_group_name" {
  description = "The agent runtime's log group, for tools/skeleton/verify.py."
  value       = aws_cloudwatch_log_group.runtime.name
}

output "gateway_id" {
  description = "The Gateway (LC7). infra/aws/lab adds its k8s-read target to it."
  value       = aws_bedrockagentcore_gateway.tools.gateway_id
}

output "gateway_url" {
  description = "The Gateway's MCP address, which the agent runtime and tools/skeleton/verify.py call, signed with SigV4."
  value       = aws_bedrockagentcore_gateway.tools.gateway_url
}

output "gateway_log_group_name" {
  description = "The Gateway's call and denial log, kept 30 days (REQ-110.2)."
  value       = aws_cloudwatch_log_group.gateway.name
}

output "gateway_target_name" {
  description = "The name infra/aws/lab gives the Gateway's one target; the runtime calls its tool as <target>___listKubernetesResources."
  value       = local.gateway_target_name
}

output "gateway_tool_name" {
  description = "The one tool in the Gateway's catalogue, as the Gateway names it (C9)."
  value       = local.gateway_tool_name
}

output "rancher_agent_credential_provider_name" {
  description = "The API key credential provider infra/aws/lab creates for the Rancher token; the Gateway's role may read it alone."
  value       = local.rancher_agent_provider_name
}

output "rancher_cluster_id_parameter" {
  description = "The SSM parameter infra/aws/lab creates and configure_rancher.py fills with the cluster's Rancher ID; the runtime reads it."
  value       = local.rancher_cluster_id_parameter
}

output "rancher_mcp_certificate_arn" {
  description = "The validated ACM certificate for rancher-mcp.<domain>, used by the lab's MCP load balancer."
  value       = aws_acm_certificate_validation.rancher_mcp.certificate_arn
  sensitive   = true
}

output "rancher_mcp_repository_name" {
  description = "The ECR repository of the read server's image; push v1.2.0-alpha.5 there before you apply infra/aws/lab."
  value       = aws_ecr_repository.rancher_mcp.name
}
