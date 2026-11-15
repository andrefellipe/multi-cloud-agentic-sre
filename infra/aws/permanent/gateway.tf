# AgentCore Gateway (LC7): the agents' only way to their tools (REQ-050,
# REQ-110.1, REQ-111.1; SD-3, contract C9). It lives here, so the gateway, its
# role and its call log survive every teardown. Its one target, k8s-read, is in
# infra/aws/lab: it is recreated on each rebuild against the read server there
# (LC19), with the credential provider of the Rancher token (ADR-0002).
#
# - Inbound: AWS_IAM. Every call is signed with the caller's AWS identity, and
#   only the agent runtime's role may invoke this gateway (session.tf), so no
#   client secret exists (SD-3).
# - Outbound: the target sends sre-agent's Rancher token in the header R_token,
#   read at call time through the credential provider from the Secrets Manager
#   secret sre-lab/rancher-agent-token (SD-4, REQ-103.1).
# - Detailed errors stay off (no exception_level): ADR-0002 turned them on only
#   to diagnose the spike.

locals {
  gateway_name = "sre-lab-tools"
  # The target and its one tool, which infra/aws/lab creates. The gateway names
  # each tool <target>___<tool> (agents/session/settings.py).
  gateway_target_name = "k8s-read"
  gateway_tool_name   = "${local.gateway_target_name}___listKubernetesResources"

  rancher_agent_provider_name = "sre-lab-rancher-agent"
  rancher_agent_token_secret  = "sre-lab/rancher-agent-token"

  # The gateway's own workload identity, which AgentCore creates with it.
  gateway_workload_identity = [
    "${local.agentcore_arn_prefix}:workload-identity-directory/default",
    "${local.agentcore_arn_prefix}:workload-identity-directory/default/workload-identity/${local.gateway_name}-*",
  ]
}

data "aws_iam_policy_document" "gateway_trust" {
  statement {
    actions = ["sts:AssumeRole"]

    principals {
      type        = "Service"
      identifiers = ["bedrock-agentcore.amazonaws.com"]
    }

    # Confused-deputy protection: this gateway, in this account.
    condition {
      test     = "StringEquals"
      variable = "aws:SourceAccount"
      values   = [local.account_id]
    }

    condition {
      test     = "ArnLike"
      variable = "aws:SourceArn"
      values   = ["${local.agentcore_arn_prefix}:gateway/${local.gateway_name}-*"]
    }
  }
}

resource "aws_iam_role" "gateway" {
  name               = "sre-lab-gateway"
  description        = "AgentCore Gateway (LC7): read the sre-agent Rancher token at call time, for the k8s-read target."
  assume_role_policy = data.aws_iam_policy_document.gateway_trust.json
}

# ADR-0002, decision 5 (SD-1, "its own entry only"): the gateway's own workload
# identity, the token vault and the one credential provider, and that provider's
# secret alone, named by its ARN pattern (Secrets Manager adds six characters).
# AgentCore checks GetResourceApiKey against the workload identity as well as the
# provider. Its documented example omits that, and every tool call then fails
# while the target reads READY (the spike, from CloudTrail, 2026-11-14).
data "aws_iam_policy_document" "gateway" {
  statement {
    sid       = "OwnWorkloadAccessToken"
    actions   = ["bedrock-agentcore:GetWorkloadAccessToken"]
    resources = local.gateway_workload_identity
  }

  statement {
    sid     = "RancherTokenFromTheVault"
    actions = ["bedrock-agentcore:GetResourceApiKey"]
    resources = concat(local.gateway_workload_identity, [
      "${local.agentcore_arn_prefix}:token-vault/default",
      "${local.agentcore_arn_prefix}:token-vault/default/apikeycredentialprovider/${local.rancher_agent_provider_name}",
    ])
  }

  statement {
    sid       = "RancherTokenSecret"
    actions   = ["secretsmanager:GetSecretValue"]
    resources = ["arn:${local.partition}:secretsmanager:${local.region}:${local.account_id}:secret:${local.rancher_agent_token_secret}-??????"]
  }
}

resource "aws_iam_role_policy" "gateway" {
  name   = "read-rancher-token"
  role   = aws_iam_role.gateway.id
  policy = data.aws_iam_policy_document.gateway.json
}

resource "aws_bedrockagentcore_gateway" "tools" {
  name            = local.gateway_name
  description     = "LC7: the tools of the SRE agents. One target, k8s-read, with one read tool (C9)."
  role_arn        = aws_iam_role.gateway.arn
  protocol_type   = "MCP"
  authorizer_type = "AWS_IAM"

  depends_on = [aws_iam_role_policy.gateway]
}

# REQ-110.2, SD-3: every call, and every refusal, kept 30 days in this layer
# (monitoring-design.md). The gateway's application logs reach the log group
# through CloudWatch Logs delivery; the /aws/vendedlogs/ prefix keeps the
# delivery's log group policy small.
resource "aws_cloudwatch_log_group" "gateway" {
  name              = "/aws/vendedlogs/bedrock-agentcore/gateway/${local.gateway_name}"
  retention_in_days = 30
}

resource "aws_cloudwatch_log_delivery_source" "gateway" {
  name         = "${local.gateway_name}-application-logs"
  log_type     = "APPLICATION_LOGS"
  resource_arn = aws_bedrockagentcore_gateway.tools.gateway_arn
}

resource "aws_cloudwatch_log_delivery_destination" "gateway" {
  name = "${local.gateway_name}-call-log"

  delivery_destination_configuration {
    destination_resource_arn = aws_cloudwatch_log_group.gateway.arn
  }
}

resource "aws_cloudwatch_log_delivery" "gateway" {
  delivery_source_name     = aws_cloudwatch_log_delivery_source.gateway.name
  delivery_destination_arn = aws_cloudwatch_log_delivery_destination.gateway.arn
}

# The read server's image (LC19, ADR-0002 decision 1): rancher-ai-mcp
# v1.2.0-alpha.5, which SUSE publishes to no public registry. You build it from
# its pinned commit and push it here once (docs/runbooks/phase-1-skeleton.md),
# and the Rancher host pulls it by digest (SD-9). Tags are immutable, so a tag
# always names the same image, and each push is scanned.
resource "aws_ecr_repository" "rancher_mcp" {
  name                 = "sre-lab/rancher-ai-mcp"
  image_tag_mutability = "IMMUTABLE"

  image_scanning_configuration {
    scan_on_push = true
  }

  encryption_configuration {
    encryption_type = "AES256"
  }
}
