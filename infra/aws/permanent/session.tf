# The agent runtime (LC6): AgentCore Runtime runs the skeleton session, one per
# incident (REQ-034, REQ-050, REQ-104, REQ-106; PD-2, PD-5). Code: agents/session/
# and agents/investigator/. The pinned provider (6.73.0) has code_configuration,
# so the runtime is deployed as code from S3, not as an image in ECR
# (infrastructure-specification.md, LC6).
#
# `make package` builds build/lambda/runtime-<source hash>.zip with the
# functions' package (functions.tf). The apply uploads it under that name, points
# the runtime at the new object, and only then removes the old one. Like the
# functions, CI plans without the file.

locals {
  # Runtime names take letters, digits and underscores. AgentCore names the
  # runtime's ID, its workload identity and its log group after it.
  runtime_name = "sre_lab_session"
  # BR5.9: the profile and the foundation model it routes to, in each us- Region.
  skeleton_profile_arn = "arn:${local.partition}:bedrock:${local.region}:${local.account_id}:inference-profile/${var.skeleton_model_id}"
  skeleton_model_arns  = "arn:${local.partition}:bedrock:us-*::foundation-model/${trimprefix(var.skeleton_model_id, "us.")}"
  # Written by tools/lab/configure_rancher.py on each rebuild, in the parameter
  # infra/aws/lab creates; read by the runtime at each session.
  rancher_cluster_id_parameter = "/sre-lab/rancher-cluster-id"
  # The ARN prefix of the runtime's log groups: its ID begins with its name.
  runtime_log_groups = "arn:${local.partition}:logs:${local.region}:${local.account_id}:log-group:/aws/bedrock-agentcore/runtimes/${local.runtime_name}-"
}

# The runtime's code. Private, encrypted, TLS only; named with a random suffix,
# since bucket names are global and public.
resource "aws_s3_bucket" "agent_code" {
  bucket_prefix = "sre-lab-agent-code-"
}

resource "aws_s3_bucket_public_access_block" "agent_code" {
  bucket                  = aws_s3_bucket.agent_code.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_ownership_controls" "agent_code" {
  bucket = aws_s3_bucket.agent_code.id

  rule {
    object_ownership = "BucketOwnerEnforced"
  }
}

resource "aws_s3_bucket_server_side_encryption_configuration" "agent_code" {
  bucket = aws_s3_bucket.agent_code.id

  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256"
    }
  }
}

data "aws_iam_policy_document" "agent_code" {
  statement {
    sid       = "DenyWithoutTls"
    effect    = "Deny"
    actions   = ["s3:*"]
    resources = [aws_s3_bucket.agent_code.arn, "${aws_s3_bucket.agent_code.arn}/*"]

    principals {
      type        = "*"
      identifiers = ["*"]
    }

    condition {
      test     = "Bool"
      variable = "aws:SecureTransport"
      values   = ["false"]
    }
  }
}

resource "aws_s3_bucket_policy" "agent_code" {
  bucket = aws_s3_bucket.agent_code.id
  policy = data.aws_iam_policy_document.agent_code.json

  depends_on = [aws_s3_bucket_public_access_block.agent_code]
}

resource "aws_s3_object" "runtime_package" {
  bucket       = aws_s3_bucket.agent_code.id
  key          = "runtime/${basename(local.runtime_package)}"
  source       = local.runtime_package
  content_type = "application/zip"

  lifecycle {
    create_before_destroy = true
  }

  depends_on = [aws_s3_bucket_server_side_encryption_configuration.agent_code]
}

data "aws_iam_policy_document" "runtime_trust" {
  statement {
    actions = ["sts:AssumeRole"]

    principals {
      type        = "Service"
      identifiers = ["bedrock-agentcore.amazonaws.com"]
    }

    # Confused-deputy protection, as AgentCore documents it: this account's AgentCore.
    condition {
      test     = "StringEquals"
      variable = "aws:SourceAccount"
      values   = [local.account_id]
    }

    condition {
      test     = "ArnLike"
      variable = "aws:SourceArn"
      values   = ["${local.agentcore_arn_prefix}:*"]
    }
  }
}

resource "aws_iam_role" "runtime" {
  name               = "sre-lab-agent-runtime"
  description        = "Agent runtime (LC6): the skeleton session's model, Gateway, ledger and telemetry."
  assume_role_policy = data.aws_iam_policy_document.runtime_trust.json
}

# SD-1: the model, the Gateway, the incident table and the cluster ID, each by
# name; the runtime's code; and its own logs, traces and metrics.
data "aws_iam_policy_document" "runtime" {
  statement {
    sid       = "SkeletonModelProfile"
    actions   = ["bedrock:InvokeModel", "bedrock:InvokeModelWithResponseStream"]
    resources = [local.skeleton_profile_arn]
  }

  # The profile routes each call to the model in one of its Regions, and only
  # calls through the profile may reach the model.
  statement {
    sid       = "SkeletonModelThroughTheProfile"
    actions   = ["bedrock:InvokeModel", "bedrock:InvokeModelWithResponseStream"]
    resources = [local.skeleton_model_arns]

    condition {
      test     = "StringEquals"
      variable = "bedrock:InferenceProfileArn"
      values   = [local.skeleton_profile_arn]
    }
  }

  statement {
    sid       = "Gateway"
    actions   = ["bedrock-agentcore:InvokeGateway"]
    resources = [aws_bedrockagentcore_gateway.tools.gateway_arn]
  }

  # The ledger's reads and its transactions of Update entries (ADR-007).
  statement {
    sid       = "IncidentTable"
    actions   = ["dynamodb:GetItem", "dynamodb:UpdateItem"]
    resources = [aws_dynamodb_table.incidents.arn]
  }

  statement {
    sid       = "ClusterIdParameter"
    actions   = ["ssm:GetParameter"]
    resources = ["arn:${local.partition}:ssm:${local.region}:${local.account_id}:parameter${local.rancher_cluster_id_parameter}"]
  }

  # The runtime's package; AgentCore reads it with this role as well as yours.
  statement {
    sid       = "CodePackage"
    actions   = ["s3:GetObject"]
    resources = ["${aws_s3_bucket.agent_code.arn}/runtime/*"]
  }

  # AgentCore's own token for the runtime's workload identity, which it names
  # after the runtime. The ForUserId form stays out, as AWS advises.
  statement {
    sid     = "OwnWorkloadAccessToken"
    actions = ["bedrock-agentcore:GetWorkloadAccessToken", "bedrock-agentcore:GetWorkloadAccessTokenForJWT"]
    resources = [
      "${local.agentcore_arn_prefix}:workload-identity-directory/default",
      "${local.agentcore_arn_prefix}:workload-identity-directory/default/workload-identity/${local.runtime_name}-*",
    ]
  }

  # Spans for AgentCore Observability (REQ-104). X-Ray grants span writes on "*"
  # only, so the statement is held to this Region, as the Collector's is.
  statement {
    sid = "TraceSpansInThisRegion"
    actions = [
      "xray:PutTraceSegments",
      "xray:PutTelemetryRecords",
      "xray:GetSamplingRules",
      "xray:GetSamplingTargets",
    ]
    resources = ["*"]

    condition {
      test     = "StringEquals"
      variable = "aws:RequestedRegion"
      values   = [local.region]
    }
  }

  # OD-3: the session's metrics, and AgentCore's own, in their namespaces only.
  statement {
    sid       = "OwnMetrics"
    actions   = ["cloudwatch:PutMetricData"]
    resources = ["*"]

    condition {
      test     = "StringEquals"
      variable = "cloudwatch:namespace"
      values   = ["SreLab/Skeleton", "bedrock-agentcore"]
    }
  }

  # The runtime's own log groups, which AgentCore names after its ID, as
  # AgentCore documents the execution role. PutResourcePolicy lets X-Ray deliver
  # the session's spans to the runtime's own log group (stream spans).
  statement {
    sid       = "OwnLogGroups"
    actions   = ["logs:CreateLogGroup", "logs:DescribeLogStreams", "logs:PutResourcePolicy"]
    resources = ["${local.runtime_log_groups}*"]
  }

  statement {
    sid       = "OwnLogStreams"
    actions   = ["logs:CreateLogStream", "logs:PutLogEvents"]
    resources = ["${local.runtime_log_groups}*:log-stream:*"]
  }

  statement {
    sid       = "DescribeLogGroups"
    actions   = ["logs:DescribeLogGroups"]
    resources = ["arn:${local.partition}:logs:${local.region}:${local.account_id}:log-group:*"]
  }
}

resource "aws_iam_role_policy" "runtime" {
  name   = "skeleton-session"
  role   = aws_iam_role.runtime.id
  policy = data.aws_iam_policy_document.runtime.json
}

resource "aws_bedrockagentcore_agent_runtime" "session" {
  agent_runtime_name = local.runtime_name
  description        = "SkeletonSession (LC6): one read-only pod listing through the Gateway per incident."
  role_arn           = aws_iam_role.runtime.arn

  agent_runtime_artifact {
    code_configuration {
      # AgentCore starts main.py under OpenTelemetry's instrumentation, which
      # sends the session's spans to AgentCore Observability (REQ-104).
      entry_point = ["opentelemetry-instrument", "main.py"]
      runtime     = "PYTHON_3_13"

      code {
        s3 {
          bucket = aws_s3_object.runtime_package.bucket
          prefix = aws_s3_object.runtime_package.key
        }
      }
    }
  }

  # PD-2: the runtime calls only AWS endpoints, so it needs no VPC.
  network_configuration {
    network_mode = "PUBLIC"
  }

  protocol_configuration {
    server_protocol = "HTTP"
  }

  # PD-5: a session ends its own work within 3 minutes. AgentCore then keeps it
  # 2 idle minutes, for a repeated start of the same incident, and stops every
  # session after 15 minutes whatever it is doing.
  lifecycle_configuration = [{
    idle_runtime_session_timeout = 120
    max_lifetime                 = 900
  }]

  environment_variables = {
    AWS_REGION                   = local.region
    INCIDENT_TABLE_NAME          = aws_dynamodb_table.incidents.name
    GATEWAY_URL                  = aws_bedrockagentcore_gateway.tools.gateway_url
    GATEWAY_TOOL_NAME            = local.gateway_tool_name
    RANCHER_CLUSTER_ID_PARAMETER = local.rancher_cluster_id_parameter
    SKELETON_MODEL_ID            = var.skeleton_model_id
  }

  depends_on = [aws_iam_role_policy.runtime]
}

# OD-2: the runtime's logs, its spans among them, kept 14 days. AgentCore writes
# each endpoint's logs to /aws/bedrock-agentcore/runtimes/<runtime ID>-<endpoint>,
# and sessions use DEFAULT. The starter waits for this group, so no session
# starts before it exists. AgentCore may also create the group itself when it
# creates the runtime; the apply then stops here, and you import the group
# (docs/runbooks/phase-1-skeleton.md, step 14).
resource "aws_cloudwatch_log_group" "runtime" {
  name              = "/aws/bedrock-agentcore/runtimes/${aws_bedrockagentcore_agent_runtime.session.agent_runtime_id}-DEFAULT"
  retention_in_days = 14
}
