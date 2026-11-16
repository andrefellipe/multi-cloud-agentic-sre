# terraform test for infra/aws/lab, with a mocked AWS provider: no credentials, no
# AWS call, no state. It evaluates what `terraform validate` cannot: the sensitive
# SSM values flowing into resources, the rendered user data, the remote state,
# the preconditions, and the Collector's role. Every value below is synthetic.
#
# Run it with: terraform -chdir=infra/aws/lab init -backend=false && terraform -chdir=infra/aws/lab test

mock_provider "aws" {
  # The provider checks that policies are JSON objects; a mock returns random text.
  mock_data "aws_iam_policy_document" {
    defaults = {
      json          = "{\"Version\":\"2012-10-17\",\"Statement\":[]}"
      minified_json = "{\"Version\":\"2012-10-17\",\"Statement\":[]}"
    }
  }
}

override_data {
  target = data.aws_caller_identity.current
  values = {
    account_id = "123456789012"
  }
}

override_data {
  target = data.aws_partition.current
  values = {
    partition = "aws"
  }
}

override_data {
  target = data.aws_region.current
  values = {
    region = "us-east-1"
  }
}

override_data {
  target = data.aws_ssm_parameter.domain_name
  values = {
    value = "example.com"
  }
}

override_data {
  target = data.aws_ssm_parameter.allowlist_cidrs
  values = {
    value = "203.0.113.7/32, 198.51.100.0/28"
  }
}

override_data {
  target = data.aws_ssm_parameter.ubuntu_ami
  values = {
    insecure_value = "ami-0123456789abcdef0"
  }
}

override_data {
  target = data.aws_eks_cluster_versions.standard
  values = {
    cluster_versions = [
      { cluster_version = "1.35" },
      { cluster_version = "1.36" },
      { cluster_version = "1.37" },
    ]
  }
}

override_data {
  target = data.terraform_remote_state.permanent
  values = {
    outputs = {
      rancher_certificate_arn                = "arn:aws:acm:us-east-1:123456789012:certificate/00000000-0000-0000-0000-000000000000"
      public_zone_id                         = "Z0000000EXAMPLE"
      ci_plan_role_name                      = "sre-lab-ci-terraform-plan"
      prometheus_workspace_id                = "ws-00000000-0000-0000-0000-000000000000"
      demo_log_group_name                    = "/sre-lab/otel-demo"
      gateway_id                             = "sre-lab-tools-abcdefghij"
      gateway_target_name                    = "k8s-read"
      rancher_agent_credential_provider_name = "sre-lab-rancher-agent"
      rancher_mcp_certificate_arn            = "arn:aws:acm:us-east-1:123456789012:certificate/11111111-1111-1111-1111-111111111111"
      rancher_mcp_repository_name            = "sre-lab/rancher-ai-mcp"
    }
  }
}

# The read server's repository holds an older release and the pinned one.
override_data {
  target = data.aws_ecr_images.rancher_mcp
  values = {
    image_ids = [
      { image_tag = "v1.1.1", image_digest = "sha256:1111111111111111111111111111111111111111111111111111111111111111" },
      { image_tag = "v1.2.0-alpha.5", image_digest = "sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa" },
    ]
  }
}

run "lab_matches_the_design" {
  command = plan

  # REQ-020: the pinned version in standard support; private API plus the allow-list.
  assert {
    condition     = aws_eks_cluster.lab.version == "1.36" && aws_eks_cluster.lab.upgrade_policy[0].support_type == "STANDARD"
    error_message = "EKS must run the pinned standard-support version and never enter extended support."
  }

  assert {
    condition     = aws_eks_cluster.lab.vpc_config[0].endpoint_private_access && aws_eks_cluster.lab.vpc_config[0].endpoint_public_access
    error_message = "The EKS API is private, with public access for the allow-list only."
  }

  assert {
    condition     = nonsensitive(aws_eks_cluster.lab.vpc_config[0].public_access_cidrs == toset(["203.0.113.7/32", "198.51.100.0/28"]))
    error_message = "The EKS public endpoint must be limited to the allow-list, split and trimmed."
  }

  assert {
    condition     = nonsensitive(aws_security_group_rule.public_alb_https_from_allowlist.cidr_blocks == tolist(["203.0.113.7/32", "198.51.100.0/28"]))
    error_message = "The public load balancer must accept HTTPS from the allow-list only."
  }

  # REQ-020.1: IMDSv2 with a hop limit of 1 on the nodes and the Rancher host.
  assert {
    condition     = aws_launch_template.eks_nodes.metadata_options[0].http_tokens == "required" && aws_launch_template.eks_nodes.metadata_options[0].http_put_response_hop_limit == 1
    error_message = "EKS nodes must require IMDSv2 with a hop limit of 1."
  }

  assert {
    condition     = aws_instance.rancher.metadata_options[0].http_tokens == "required" && aws_instance.rancher.metadata_options[0].http_put_response_hop_limit == 1
    error_message = "The Rancher host must require IMDSv2 with a hop limit of 1."
  }

  assert {
    condition     = aws_instance.rancher.root_block_device[0].encrypted && aws_launch_template.eks_nodes.block_device_mappings[0].ebs[0].encrypted == "true"
    error_message = "Volumes must be encrypted (SD-6)."
  }

  assert {
    condition     = aws_eks_node_group.default.ami_type == "AL2023_ARM_64_STANDARD" && aws_eks_node_group.default.scaling_config[0].desired_size == 2
    error_message = "Two Graviton nodes run the arm64 image."
  }

  # REQ-021.1: TLS 1.2 or later, the permanent layer's certificate, and a health
  # check on Rancher's /healthz.
  assert {
    condition     = alltrue([for listener in aws_lb_listener.rancher_https : listener.ssl_policy == "ELBSecurityPolicy-TLS13-1-2-2021-06"])
    error_message = "Both listeners must allow TLS 1.2 and 1.3 only."
  }

  assert {
    condition     = nonsensitive(aws_lb_listener.rancher_https["public"].certificate_arn) == "arn:aws:acm:us-east-1:123456789012:certificate/00000000-0000-0000-0000-000000000000"
    error_message = "The listeners must use the certificate from the permanent layer."
  }

  assert {
    condition     = alltrue([for group in aws_lb_target_group.rancher : group.health_check[0].path == "/healthz" && group.health_check[0].protocol == "HTTPS" && group.port == 443])
    error_message = "Targets are Rancher on 443, checked on /healthz over HTTPS."
  }

  assert {
    condition     = aws_lb.rancher["internal"].internal && !aws_lb.rancher["public"].internal
    error_message = "One internet-facing and one internal load balancer."
  }

  # Split horizon: the same name in the public zone and in a private zone of the VPC.
  assert {
    condition     = nonsensitive(aws_route53_record.rancher_public.name) == "rancher.example.com" && aws_route53_record.rancher_public.zone_id == "Z0000000EXAMPLE"
    error_message = "rancher.<domain> must be built from the SSM parameter and live in the public zone."
  }

  assert {
    condition     = nonsensitive(aws_route53_zone.rancher_private.name) == "rancher.example.com"
    error_message = "The private zone must carry rancher.<domain> for the VPC."
  }

  # The rendered user data pins K3s and the Rancher chart by version and SHA-256.
  assert {
    condition = alltrue([
      for expected in [
        "hostname: rancher.example.com",
        "readonly K3S_VERSION='v1.36.6+k3s1'",
        "readonly K3S_VERSION_URL='v1.36.6%2Bk3s1'",
        "66ceb8e67edfa547195135d74783bfadc2ecc04a91059e90ae5f70a3dbc98c15",
        "46177d4c99440b4c0311b67233823a8e8a2fc09693f6c89af1a7161e152fbfad",
        "343888c66421a9f5666b562cdfeca751d63da994edbe7b1b36752f8ffcf5ecd4",
        "chart: https://%%{KUBERNETES_API}%/static/charts/rancher-2.15.3.tgz",
        "readonly ADMIN_SECRET='sre-lab/rancher-admin-password'",
        "agentTLSMode: system-store",
        "tls: external",
      ] : strcontains(nonsensitive(local.rancher_user_data), expected)
    ])
    error_message = "The user data must carry the pinned versions, their SHA-256 and the Rancher settings."
  }

  # The Rancher secrets: no value in Terraform, gone at teardown without a recovery window.
  assert {
    condition     = aws_secretsmanager_secret.rancher_agent_token.recovery_window_in_days == 0 && aws_secretsmanager_secret.rancher_admin_password.recovery_window_in_days == 0
    error_message = "Lab secrets are deleted at teardown so the next rebuild can create them again."
  }

  # The token's placeholder is write-only, so its value never reaches the plan or
  # the state, and it is written once, at creation (REQ-103.1).
  assert {
    condition = (
      aws_secretsmanager_secret_version.rancher_agent_token_placeholder.secret_string == null
      && aws_secretsmanager_secret_version.rancher_agent_token_placeholder.secret_binary == null
      && aws_secretsmanager_secret_version.rancher_agent_token_placeholder.secret_string_wo_version == 1
    )
    error_message = "The token secret's placeholder must be write-only and written once."
  }

  # REQ-013.1: the coding agent's read-only role and the CI role are refused the values.
  assert {
    condition = toset(one(data.aws_iam_policy_document.refuse_secret_reads.statement[0].condition).values) == toset([
      "arn:aws:iam::123456789012:role/aws-reserved/sso.amazonaws.com/*AWSReservedSSO_SreLabReadOnly_*",
      "arn:aws:iam::123456789012:role/sre-lab-ci-terraform-plan",
    ])
    error_message = "The Rancher secrets must refuse the coding agent's read-only role and the CI plan role."
  }

  assert {
    condition     = data.aws_iam_policy_document.rancher_host.statement[0].actions == toset(["secretsmanager:PutSecretValue"])
    error_message = "The Rancher host may only write the admin password."
  }

  # REQ-024, SD-1: the Collector's service account, and only it, gets the Collector's role.
  assert {
    condition     = aws_eks_pod_identity_association.collector.namespace == "observability" && aws_eks_pod_identity_association.collector.service_account == "otel-collector"
    error_message = "The role belongs to the service account observability/otel-collector, which platform/otel-collector creates."
  }

  assert {
    condition = (
      one(data.aws_iam_policy_document.collector_trust.statement[0].principals).identifiers == toset(["pods.eks.amazonaws.com"])
      && toset(data.aws_iam_policy_document.collector_trust.statement[0].actions) == toset(["sts:AssumeRole", "sts:TagSession"])
    )
    error_message = "Only EKS Pod Identity may assume the Collector's role."
  }

  assert {
    condition = [for statement in data.aws_iam_policy_document.collector.statement : statement.sid] == [
      "RemoteWriteToTheLabWorkspace",
      "WriteTheDemoLogGroup",
      "WriteTraceSpansInThisRegion",
    ]
    error_message = "The Collector may write metrics, demo logs and trace spans, and nothing else."
  }

  assert {
    condition = (
      data.aws_iam_policy_document.collector.statement[0].actions == toset(["aps:RemoteWrite"])
      && data.aws_iam_policy_document.collector.statement[0].resources == toset(["arn:aws:aps:us-east-1:123456789012:workspace/ws-00000000-0000-0000-0000-000000000000"])
      && data.aws_iam_policy_document.collector.statement[1].actions == toset(["logs:PutLogEvents"])
      && data.aws_iam_policy_document.collector.statement[1].resources == toset(["arn:aws:logs:us-east-1:123456789012:log-group:/sre-lab/otel-demo:log-stream:*"])
    )
    error_message = "Metrics go to the lab workspace and logs to the demo's log group only."
  }

  # X-Ray has no resource-level permissions for writing spans, so the statement is held to the Region.
  assert {
    condition = (
      data.aws_iam_policy_document.collector.statement[2].actions == toset(["xray:PutTraceSegments"])
      && one(data.aws_iam_policy_document.collector.statement[2].condition).variable == "aws:RequestedRegion"
      && one(data.aws_iam_policy_document.collector.statement[2].condition).values == tolist(["us-east-1"])
    )
    error_message = "Trace spans may be written in us-east-1 only."
  }
}

run "collector_role_waits_for_the_permanent_outputs" {
  command = plan

  # The permanent layer as it is before PR 2 is applied: none of the new outputs.
  override_data {
    target = data.terraform_remote_state.permanent
    values = {
      outputs = {
        rancher_certificate_arn = "arn:aws:acm:us-east-1:123456789012:certificate/00000000-0000-0000-0000-000000000000"
        public_zone_id          = "Z0000000EXAMPLE"
        ci_plan_role_name       = "sre-lab-ci-terraform-plan"
      }
    }
  }

  # The plan warns instead of failing, so CI can plan this root before you apply permanent.
  expect_failures = [
    check.permanent_layer_has_the_collector_destinations,
    check.permanent_layer_has_the_gateway,
    check.read_server_image_is_in_ecr,
  ]

  assert {
    condition     = [for statement in data.aws_iam_policy_document.collector.statement : statement.sid] == ["WriteTraceSpansInThisRegion"]
    error_message = "Without the permanent layer's outputs, the role gets no metrics or logs permission."
  }

  # Without the Gateway's outputs and the image, no listener, no target, and no read server.
  assert {
    condition = (
      length(aws_lb_listener.rancher_mcp) == 0
      && length(aws_bedrockagentcore_api_key_credential_provider.rancher_agent) == 0
      && length(aws_bedrockagentcore_gateway_target.k8s_read) == 0
      && length(data.aws_ecr_images.rancher_mcp) == 0
      && strcontains(nonsensitive(local.rancher_user_data), "readonly RANCHER_MCP_ENABLED='false'")
      && local.rancher_mcp_manifest == ""
    )
    error_message = "Before the permanent layer has the Gateway, the lab plans no target and no read server."
  }
}

# LC19 and the Gateway's k8s-read target (u1 PR 4, ADR-0002, ADR-0007), with the
# IDs AWS would give the parts they connect.
run "read_server_and_gateway_target_match_the_design" {
  command = plan

  override_resource {
    target          = aws_security_group.gateway_endpoint
    override_during = plan
    values = {
      id = "sg-0000000000gateway"
    }
  }

  override_resource {
    target          = aws_security_group.rancher_mcp_alb
    override_during = plan
    values = {
      id = "sg-00000000000mcpalb"
    }
  }

  override_resource {
    target          = aws_security_group.rancher
    override_during = plan
    values = {
      id = "sg-0000000000rancher"
    }
  }

  override_resource {
    target          = aws_lb.rancher_mcp
    override_during = plan
    values = {
      arn      = "arn:aws:elasticloadbalancing:us-east-1:123456789012:loadbalancer/app/sre-lab-rancher-mcp/0123456789abcdef"
      dns_name = "internal-sre-lab-rancher-mcp-123456789.us-east-1.elb.amazonaws.com"
    }
  }

  override_resource {
    target          = aws_secretsmanager_secret.rancher_agent_token
    override_during = plan
    values = {
      arn = "arn:aws:secretsmanager:us-east-1:123456789012:secret:sre-lab/rancher-agent-token-AbCdEf"
    }
  }

  override_resource {
    target          = aws_bedrockagentcore_api_key_credential_provider.rancher_agent
    override_during = plan
    values = {
      credential_provider_arn = "arn:aws:bedrock-agentcore:us-east-1:123456789012:token-vault/default/apikeycredentialprovider/sre-lab-rancher-agent"
    }
  }

  # SD-9, ADR-0002: the pinned tag's image, by digest, read-only, in TLS mode, on the node port.
  assert {
    condition = (
      local.rancher_mcp_image == "123456789012.dkr.ecr.us-east-1.amazonaws.com/sre-lab/rancher-ai-mcp@sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
      && strcontains(local.rancher_mcp_manifest, "image: ${local.rancher_mcp_image}")
      && strcontains(local.rancher_mcp_manifest, "args: [\"serve\", \"--read-only\", \"--port=9092\"]")
      && !strcontains(local.rancher_mcp_manifest, "--insecure")
      && strcontains(local.rancher_mcp_manifest, "nodePort: 30992")
      && strcontains(local.rancher_mcp_manifest, "readOnlyRootFilesystem: true")
      && strcontains(local.rancher_mcp_manifest, "runAsNonRoot: true")
      && output.rancher_mcp_image_digest == "sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
    )
    error_message = "The read server must run the pinned image by digest, read-only and in TLS mode, on node port 30992."
  }

  # The manifest's Kubernetes access mirrors the upstream chart: two settings, two secrets.
  assert {
    condition = (
      [for document in split("\n---\n", local.rancher_mcp_manifest) : yamldecode(document).kind] == [
        "Namespace", "ServiceAccount", "ClusterRole", "ClusterRoleBinding", "Role", "RoleBinding", "Deployment", "Service",
      ]
      && yamldecode(split("\n---\n", local.rancher_mcp_manifest)[2]).rules == [{
        apiGroups     = ["management.cattle.io"]
        resources     = ["settings"]
        resourceNames = ["internal-server-url", "internal-cacerts"]
        verbs         = ["get"]
      }]
      && yamldecode(split("\n---\n", local.rancher_mcp_manifest)[4]).rules[0].resourceNames == ["cattle-mcp-tls", "cattle-mcp-ca"]
    )
    error_message = "The read server may read two Rancher settings and manage its own two certificate secrets, and nothing else."
  }

  # The user data installs the ECR credential provider at its pinned SHA-256, and the manifest.
  assert {
    condition = alltrue([
      for expected in [
        "readonly RANCHER_MCP_ENABLED='true'",
        "readonly ECR_PROVIDER_VERSION='v1.31.7'",
        "7644623e4ec9ad443ab352a8a5800a5180ee28741288be805286ba72bb8e7164",
        "kind: CredentialProviderConfig",
        "printf '%s' '${base64encode(local.rancher_mcp_manifest)}' | base64 --decode > \"$BOOTSTRAP_DIR/rancher-mcp.yaml\"",
      ] : strcontains(nonsensitive(local.rancher_user_data), expected)
    ])
    error_message = "The user data must install the pinned credential provider and set the read server's manifest aside."
  }

  # The server reads Rancher's two settings once, at start, and accepts them empty:
  # K3s gets its manifest once, after K3s and Rancher are up and both settings hold a value.
  assert {
    condition = (
      length(regexall("\\$MANIFESTS/rancher-mcp\\.yaml", nonsensitive(local.rancher_user_data))) == 1
      && can(regex(
        "(?s)k3s-install\\.sh\" server\n.*setting_filled internal-server-url && setting_filled internal-cacerts\n.*wait_until 1800 \"[^\"]*\" rancher_settings_filled\n  install -m 0600 \"\\$BOOTSTRAP_DIR/rancher-mcp\\.yaml\" \"\\$MANIFESTS/rancher-mcp\\.yaml\"\n",
        nonsensitive(local.rancher_user_data),
      ))
    )
    error_message = "The user data must give K3s the read server's manifest only after Rancher fills internal-server-url and internal-cacerts."
  }

  # The host may pull from the read server's repository, and from no other.
  assert {
    condition = (
      { for s in data.aws_iam_policy_document.rancher_host_pull.statement : s.sid => s.actions } == {
        EcrSignIn              = toset(["ecr:GetAuthorizationToken"])
        PullTheReadServerImage = toset(["ecr:BatchGetImage", "ecr:GetDownloadUrlForLayer"])
      }
      && data.aws_iam_policy_document.rancher_host_pull.statement[1].resources == toset(["arn:aws:ecr:us-east-1:123456789012:repository/sre-lab/rancher-ai-mcp"])
    )
    error_message = "The Rancher host may pull the read server's image only."
  }

  # ADR-0002: an internal load balancer that keeps R_token; the Rancher ones keep dropping invalid headers.
  assert {
    condition = (
      aws_lb.rancher_mcp.internal
      && !aws_lb.rancher_mcp.drop_invalid_header_fields
      && alltrue([for balancer in aws_lb.rancher : balancer.drop_invalid_header_fields])
      && aws_lb_target_group.rancher_mcp.protocol == "HTTPS"
      && aws_lb_target_group.rancher_mcp.port == 30992
      && aws_lb_target_group.rancher_mcp.health_check[0].path == "/"
      && aws_lb_target_group.rancher_mcp.health_check[0].matcher == "200-499"
      && aws_lb_target_group_attachment.rancher_mcp.port == 30992
      && aws_lb_listener.rancher_mcp[0].ssl_policy == "ELBSecurityPolicy-TLS13-1-2-2021-06"
      && nonsensitive(aws_lb_listener.rancher_mcp[0].certificate_arn) == "arn:aws:acm:us-east-1:123456789012:certificate/11111111-1111-1111-1111-111111111111"
    )
    error_message = "The MCP load balancer must keep R_token, use the permanent layer's certificate, and reach the server on its node port."
  }

  # SD-7: the Gateway endpoint reaches the load balancer, and the load balancer the node port, and nothing else.
  assert {
    condition = (
      aws_security_group_rule.gateway_endpoint_to_rancher_mcp_alb.type == "egress"
      && aws_security_group_rule.gateway_endpoint_to_rancher_mcp_alb.security_group_id == "sg-0000000000gateway"
      && aws_security_group_rule.gateway_endpoint_to_rancher_mcp_alb.source_security_group_id == "sg-00000000000mcpalb"
      && aws_security_group_rule.rancher_mcp_alb_from_gateway_endpoint.type == "ingress"
      && aws_security_group_rule.rancher_mcp_alb_from_gateway_endpoint.security_group_id == "sg-00000000000mcpalb"
      && aws_security_group_rule.rancher_mcp_alb_from_gateway_endpoint.source_security_group_id == "sg-0000000000gateway"
      && aws_security_group_rule.rancher_mcp_alb_from_gateway_endpoint.from_port == 443
      && aws_security_group_rule.read_server_from_rancher_mcp_alb.security_group_id == "sg-0000000000rancher"
      && aws_security_group_rule.read_server_from_rancher_mcp_alb.source_security_group_id == "sg-00000000000mcpalb"
      && aws_security_group_rule.read_server_from_rancher_mcp_alb.from_port == 30992
      && aws_security_group_rule.read_server_from_rancher_mcp_alb.to_port == 30992
      && aws_security_group_rule.rancher_mcp_alb_to_read_server.source_security_group_id == "sg-0000000000rancher"
    )
    error_message = "Only the Gateway endpoint may reach the MCP load balancer, and only that load balancer the read server's port."
  }

  # SD-4, REQ-103.1: the token comes from its secret at call time, as the JSON key token.
  assert {
    condition = (
      aws_bedrockagentcore_api_key_credential_provider.rancher_agent[0].name == "sre-lab-rancher-agent"
      && aws_bedrockagentcore_api_key_credential_provider.rancher_agent[0].api_key_secret_source == "EXTERNAL"
      && aws_bedrockagentcore_api_key_credential_provider.rancher_agent[0].api_key_secret_config[0].secret_id == "arn:aws:secretsmanager:us-east-1:123456789012:secret:sre-lab/rancher-agent-token-AbCdEf"
      && aws_bedrockagentcore_api_key_credential_provider.rancher_agent[0].api_key_secret_config[0].json_key == "token"
      && aws_bedrockagentcore_api_key_credential_provider.rancher_agent[0].api_key == null
    )
    error_message = "The credential provider must read the token from sre-lab/rancher-agent-token, key token, and hold no copy."
  }

  # C9, ADR-0002: one target, one listing tool, the token in R_token, reached privately.
  assert {
    condition = (
      aws_bedrockagentcore_gateway_target.k8s_read[0].gateway_identifier == "sre-lab-tools-abcdefghij"
      && aws_bedrockagentcore_gateway_target.k8s_read[0].name == "k8s-read"
      && nonsensitive(aws_bedrockagentcore_gateway_target.k8s_read[0].target_configuration[0].mcp[0].mcp_server[0].endpoint) == "https://rancher-mcp.example.com/mcp"
      && [
        for tool in jsondecode(aws_bedrockagentcore_gateway_target.k8s_read[0].target_configuration[0].mcp[0].mcp_server[0].mcp_tool_schema[0].inline_payload[0].payload).tools : tool.name
      ] == ["listKubernetesResources"]
      && jsondecode(aws_bedrockagentcore_gateway_target.k8s_read[0].target_configuration[0].mcp[0].mcp_server[0].mcp_tool_schema[0].inline_payload[0].payload).tools[0].inputSchema.required == ["cluster", "namespace", "kind"]
      && aws_bedrockagentcore_gateway_target.k8s_read[0].credential_provider_configuration[0].api_key[0].provider_arn == "arn:aws:bedrock-agentcore:us-east-1:123456789012:token-vault/default/apikeycredentialprovider/sre-lab-rancher-agent"
      && aws_bedrockagentcore_gateway_target.k8s_read[0].credential_provider_configuration[0].api_key[0].credential_location == "HEADER"
      && aws_bedrockagentcore_gateway_target.k8s_read[0].credential_provider_configuration[0].api_key[0].credential_parameter_name == "R_token"
      && aws_bedrockagentcore_gateway_target.k8s_read[0].credential_provider_configuration[0].api_key[0].credential_prefix == null
      && aws_bedrockagentcore_gateway_target.k8s_read[0].private_endpoint[0].managed_vpc_resource[0].endpoint_ip_address_type == "IPV4"
      && aws_bedrockagentcore_gateway_target.k8s_read[0].private_endpoint[0].managed_vpc_resource[0].security_group_ids == toset(["sg-0000000000gateway"])
      && aws_bedrockagentcore_gateway_target.k8s_read[0].private_endpoint[0].managed_vpc_resource[0].routing_domain == "internal-sre-lab-rancher-mcp-123456789.us-east-1.elb.amazonaws.com"
    )
    error_message = "The k8s-read target must list one tool, send the token in R_token, and reach the server through the private endpoint."
  }

  # The runtime finds the cluster through this parameter, which configure_rancher.py fills.
  assert {
    condition = (
      aws_ssm_parameter.rancher_cluster_id.name == "/sre-lab/rancher-cluster-id"
      && aws_ssm_parameter.rancher_cluster_id.type == "String"
      && nonsensitive(aws_ssm_parameter.rancher_cluster_id.value) == "unset"
    )
    error_message = "The cluster ID parameter must start as unset, for configure_rancher.py to fill."
  }
}

run "x86_node_fallback_uses_the_x86_image" {
  command = plan

  variables {
    node_instance_type = "t3.large"
  }

  assert {
    condition     = aws_eks_node_group.default.ami_type == "AL2023_x86_64_STANDARD"
    error_message = "A t3 node group needs the x86 image."
  }
}

run "version_out_of_standard_support_is_refused" {
  command = plan

  variables {
    kubernetes_version = "1.33"
  }

  expect_failures = [aws_eks_cluster.lab]
}

run "open_allow_list_is_refused" {
  command = plan

  override_data {
    target = data.aws_ssm_parameter.allowlist_cidrs
    values = {
      value = "0.0.0.0/0"
    }
  }

  expect_failures = [
    aws_eks_cluster.lab,
    aws_security_group_rule.public_alb_https_from_allowlist,
  ]
}
