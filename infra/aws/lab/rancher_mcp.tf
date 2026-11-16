# The Kubernetes read server (LC19) and the Gateway's private way to it
# (REQ-050, REQ-102, REQ-103; ADR-0002, ADR-0007).
#
# - The server, rancher-ai-mcp with its read tools only, runs in K3s on the
#   Rancher host, beside Rancher (templates/rancher-mcp.yaml.tftpl). The host's
#   user data installs it when its image is in the permanent layer's ECR
#   repository (rancher.tf).
# - Its own internal load balancer, with the permanent layer's certificate for
#   rancher-mcp.<domain>, re-encrypts to it on a node port of the host. This one
#   keeps invalid header fields: R_token, the header that carries the sre-agent
#   token, has an underscore, which the header check drops (ADR-0002). The two
#   Rancher load balancers still drop them.
# - The Gateway's k8s-read target reaches that load balancer through a VPC
#   Lattice endpoint in the lab subnets, so nothing is open to the internet. Its
#   static catalogue holds one tool (C9), so the Gateway lists, and calls, no other.
# - The token reaches the Gateway through an API key credential provider that
#   reads the secret sre-lab/rancher-agent-token, where configure_rancher.py
#   writes it as {"token": ...} (SD-4, REQ-103.1).
#
# The Gateway, its target's name and the certificate come from the permanent
# layer. Until it is applied with them, this root plans the load balancer
# without its listener and the Gateway without its target, and warns (check
# below), so a plan never fails because of the order of applies.

locals {
  gateway_id                  = try(data.terraform_remote_state.permanent.outputs.gateway_id, null)
  gateway_target_name         = try(data.terraform_remote_state.permanent.outputs.gateway_target_name, null)
  rancher_agent_provider_name = try(data.terraform_remote_state.permanent.outputs.rancher_agent_credential_provider_name, null)
  rancher_mcp_certificate_arn = try(data.terraform_remote_state.permanent.outputs.rancher_mcp_certificate_arn, null)
  rancher_mcp_repository_name = try(data.terraform_remote_state.permanent.outputs.rancher_mcp_repository_name, null)

  # One bit leaves the sensitive certificate ARN: whether it is there.
  gateway_ready = (
    local.gateway_id != null && local.gateway_target_name != null
    && local.rancher_agent_provider_name != null
    && nonsensitive(local.rancher_mcp_certificate_arn != null)
  )

  rancher_mcp_fqdn      = "rancher-mcp.${local.domain_name}"
  rancher_mcp_node_port = 30992

  # The image by digest (SD-9): the one ECR holds for the pinned tag, if any.
  rancher_mcp_image_digest = try(one([
    for image in data.aws_ecr_images.rancher_mcp[0].image_ids : image.image_digest
    if image.image_tag == var.rancher_mcp_image_tag
  ]), null)
  rancher_mcp_image = (
    local.rancher_mcp_image_digest == null ? null
    : "${local.account_id}.dkr.ecr.${local.region}.amazonaws.com/${local.rancher_mcp_repository_name}@${local.rancher_mcp_image_digest}"
  )

  # The Gateway's catalogue (C9): the server's pod listing alone. The skeleton
  # calls it for Pods in one namespace; Rancher's RBAC refuses Secrets and every
  # write, and the server registers no write tool (ADR-0002).
  k8s_read_tool = {
    name        = "listKubernetesResources"
    description = "Lists the Kubernetes resources of one kind in one namespace of one cluster, read-only, through Rancher."
    inputSchema = {
      type = "object"
      properties = {
        cluster   = { type = "string", description = "The ID of the cluster in Rancher." }
        namespace = { type = "string", description = "The namespace to list." }
        kind      = { type = "string", description = "The kind of resource to list, such as Pod." }
        limit     = { type = "integer", description = "The most resources to return; 100 at most." }
      }
      required = ["cluster", "namespace", "kind"]
    }
  }
}

data "aws_ecr_images" "rancher_mcp" {
  count = local.rancher_mcp_repository_name == null ? 0 : 1

  repository_name = local.rancher_mcp_repository_name
}

# The lab cluster's ID in Rancher, which changes on every rebuild. Created here
# holding "unset"; tools/lab/configure_rancher.py writes the ID once the cluster
# is registered, and the agent runtime reads it at each session.
resource "aws_ssm_parameter" "rancher_cluster_id" {
  name        = "/sre-lab/rancher-cluster-id"
  description = "Rancher ID of the lab EKS cluster, written by tools/lab/configure_rancher.py and read by the agent runtime."
  type        = "String"
  value       = "unset"

  lifecycle {
    ignore_changes = [value]
  }
}

resource "aws_security_group" "gateway_endpoint" {
  name        = "sre-lab-gateway-endpoint"
  description = "AgentCore Gateway private endpoint: HTTPS to the MCP load balancer only"
  vpc_id      = aws_vpc.lab.id
}

resource "aws_security_group" "rancher_mcp_alb" {
  name        = "sre-lab-rancher-mcp-alb"
  description = "MCP load balancer: HTTPS from the Gateway endpoint only"
  vpc_id      = aws_vpc.lab.id
}

resource "aws_security_group_rule" "gateway_endpoint_to_rancher_mcp_alb" {
  type                     = "egress"
  description              = "HTTPS to the MCP load balancer"
  security_group_id        = aws_security_group.gateway_endpoint.id
  protocol                 = "tcp"
  from_port                = 443
  to_port                  = 443
  source_security_group_id = aws_security_group.rancher_mcp_alb.id
}

resource "aws_security_group_rule" "rancher_mcp_alb_from_gateway_endpoint" {
  type                     = "ingress"
  description              = "HTTPS from the AgentCore Gateway endpoint"
  security_group_id        = aws_security_group.rancher_mcp_alb.id
  protocol                 = "tcp"
  from_port                = 443
  to_port                  = 443
  source_security_group_id = aws_security_group.gateway_endpoint.id
}

resource "aws_security_group_rule" "rancher_mcp_alb_to_read_server" {
  type                     = "egress"
  description              = "HTTPS to the read server node port on the Rancher host"
  security_group_id        = aws_security_group.rancher_mcp_alb.id
  protocol                 = "tcp"
  from_port                = local.rancher_mcp_node_port
  to_port                  = local.rancher_mcp_node_port
  source_security_group_id = aws_security_group.rancher.id
}

resource "aws_security_group_rule" "read_server_from_rancher_mcp_alb" {
  type                     = "ingress"
  description              = "Read server node port from the MCP load balancer"
  security_group_id        = aws_security_group.rancher.id
  protocol                 = "tcp"
  from_port                = local.rancher_mcp_node_port
  to_port                  = local.rancher_mcp_node_port
  source_security_group_id = aws_security_group.rancher_mcp_alb.id
}

resource "aws_lb" "rancher_mcp" {
  name               = "sre-lab-rancher-mcp"
  load_balancer_type = "application"
  internal           = true
  subnets            = aws_subnet.public[*].id
  security_groups    = [aws_security_group.rancher_mcp_alb.id]
  # ADR-0002: the token's header, R_token, has an underscore, which this check
  # treats as invalid and drops.
  drop_invalid_header_fields = false
}

resource "aws_lb_target_group" "rancher_mcp" {
  name        = "sre-lab-rancher-mcp"
  vpc_id      = aws_vpc.lab.id
  target_type = "instance"
  protocol    = "HTTPS"
  port        = local.rancher_mcp_node_port

  # The server answers MCP on every path; a bare GET gets a 4xx, which still
  # shows that it is up.
  health_check {
    protocol            = "HTTPS"
    port                = "traffic-port"
    path                = "/"
    matcher             = "200-499"
    interval            = 15
    timeout             = 5
    healthy_threshold   = 2
    unhealthy_threshold = 3
  }
}

resource "aws_lb_target_group_attachment" "rancher_mcp" {
  target_group_arn = aws_lb_target_group.rancher_mcp.arn
  target_id        = aws_instance.rancher.id
  port             = local.rancher_mcp_node_port
}

resource "aws_lb_listener" "rancher_mcp" {
  count = local.gateway_ready ? 1 : 0

  load_balancer_arn = aws_lb.rancher_mcp.arn
  port              = 443
  protocol          = "HTTPS"
  # TLS 1.3 and 1.2 only (SD-6).
  ssl_policy      = "ELBSecurityPolicy-TLS13-1-2-2021-06"
  certificate_arn = local.rancher_mcp_certificate_arn

  default_action {
    type             = "forward"
    target_group_arn = aws_lb_target_group.rancher_mcp.arn
  }
}

# ADR-0002: the provider reads the token from the secret at call time, so the
# Gateway never holds a copy, and a rotation needs no apply. It can be created
# only once the secret has a current value: the placeholder (secrets.tf).
resource "aws_bedrockagentcore_api_key_credential_provider" "rancher_agent" {
  count = local.gateway_ready ? 1 : 0

  name                  = local.rancher_agent_provider_name
  api_key_secret_source = "EXTERNAL"

  api_key_secret_config {
    secret_id = aws_secretsmanager_secret.rancher_agent_token.arn
    json_key  = "token"
  }

  depends_on = [aws_secretsmanager_secret_version.rancher_agent_token_placeholder]
}

resource "aws_bedrockagentcore_gateway_target" "k8s_read" {
  count = local.gateway_ready ? 1 : 0

  gateway_identifier = local.gateway_id
  name               = local.gateway_target_name
  description        = "k8s_read (C9): rancher-ai-mcp read tools, through Rancher as sre-agent, listing only."

  target_configuration {
    mcp {
      mcp_server {
        # The server answers MCP on every path; /mcp is the path ADR-0002 proved.
        endpoint = "https://${local.rancher_mcp_fqdn}/mcp"

        mcp_tool_schema {
          inline_payload {
            payload = jsonencode({ tools = [local.k8s_read_tool] })
          }
        }
      }
    }
  }

  # The token in R_token with no prefix: the header rancher-ai-mcp reads.
  credential_provider_configuration {
    api_key {
      provider_arn              = aws_bedrockagentcore_api_key_credential_provider.rancher_agent[0].credential_provider_arn
      credential_location       = "HEADER"
      credential_parameter_name = "R_token"
    }
  }

  # The managed endpoint takes subnets in use1-az1, az2, az4, az5 and az6 only;
  # the lab's are in use1-az1 and use1-az2 (network.tf).
  private_endpoint {
    managed_vpc_resource {
      vpc_identifier           = aws_vpc.lab.id
      subnet_ids               = aws_subnet.public[*].id
      endpoint_ip_address_type = "IPV4"
      security_group_ids       = [aws_security_group.gateway_endpoint.id]
      routing_domain           = aws_lb.rancher_mcp.dns_name
    }
  }

  depends_on = [aws_lb_listener.rancher_mcp]
}

check "permanent_layer_has_the_gateway" {
  assert {
    condition     = local.gateway_ready
    error_message = "The permanent layer has no Gateway or read server certificate outputs yet, so the MCP load balancer is planned without its listener and the Gateway without its k8s-read target. Apply infra/aws/permanent from main, then plan and apply this root again."
  }
}

check "read_server_image_is_in_ecr" {
  assert {
    condition     = local.rancher_mcp_image != null
    error_message = "No image tagged ${var.rancher_mcp_image_tag} is in the read server's ECR repository, so the Rancher host is planned without the read server (LC19). Push it first (docs/runbooks/phase-1-skeleton.md): adding it after the apply replaces the Rancher host."
  }
}
