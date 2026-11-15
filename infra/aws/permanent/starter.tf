# The session starter (LC5): reads the session-start queue (LC4) and starts one
# agent runtime session per incident (REQ-034, BR4.4 to BR4.6, PD-1, SC-3).
# Code: agents/starter/.

# SD-1: the queue through its event source mapping, which needs all four SQS
# actions; reads of the incident table only (BR4.4); and starting sessions on the
# agent runtime's DEFAULT endpoint, and nothing else.
resource "aws_iam_role" "starter" {
  name               = "sre-lab-session-starter"
  description        = "Session starter (LC5): read the session-start queue, check the incident, start the agent runtime."
  assume_role_policy = data.aws_iam_policy_document.lambda_trust.json
}

data "aws_iam_policy_document" "starter" {
  statement {
    sid = "SessionStartQueue"
    actions = [
      "sqs:ReceiveMessage",
      "sqs:DeleteMessage",
      "sqs:ChangeMessageVisibility",
      "sqs:GetQueueAttributes",
    ]
    resources = [aws_sqs_queue.session_starts.arn]
  }

  statement {
    sid       = "IncidentTable"
    actions   = ["dynamodb:GetItem"]
    resources = [aws_dynamodb_table.incidents.arn]
  }

  statement {
    sid     = "AgentRuntime"
    actions = ["bedrock-agentcore:InvokeAgentRuntime"]
    resources = [
      aws_bedrockagentcore_agent_runtime.session.agent_runtime_arn,
      "${aws_bedrockagentcore_agent_runtime.session.agent_runtime_arn}/runtime-endpoint/DEFAULT",
    ]
  }

  statement {
    sid       = "OwnLogs"
    actions   = ["logs:CreateLogStream", "logs:PutLogEvents"]
    resources = ["${aws_cloudwatch_log_group.starter.arn}:*"]
  }
}

resource "aws_iam_role_policy" "starter" {
  name   = "session-starter"
  role   = aws_iam_role.starter.id
  policy = data.aws_iam_policy_document.starter.json
}

resource "aws_cloudwatch_log_group" "starter" {
  name              = "/aws/lambda/sre-lab-session-starter"
  retention_in_days = 14
}

resource "aws_lambda_function" "starter" {
  function_name    = "sre-lab-session-starter"
  description      = "SessionStarter (LC5): session starts from the queue into agent runtime sessions."
  role             = aws_iam_role.starter.arn
  runtime          = "python3.13"
  architectures    = ["arm64"]
  handler          = "agents.starter.handler.handler"
  filename         = local.functions_package
  source_code_hash = local.package_source_hash
  memory_size      = 256
  # Below the queue's 30-second visibility timeout, as Lambda requires; the
  # runtime call itself is held to 20 seconds (RD-3, agents/aws.py).
  timeout = 25
  # SC-1: 5 starts at once clear a storm of about 15 services well within the
  # 120 seconds of REQ-120.2.
  reserved_concurrent_executions = 5

  environment {
    variables = {
      INCIDENT_TABLE_NAME = aws_dynamodb_table.incidents.name
      AGENT_RUNTIME_ARN   = aws_bedrockagentcore_agent_runtime.session.agent_runtime_arn
    }
  }

  # No session may start before the runtime's log group, with its retention, exists.
  depends_on = [
    aws_cloudwatch_log_group.starter,
    aws_iam_role_policy.starter,
    aws_cloudwatch_log_group.runtime,
  ]
}

# SC-3, BR4.5: one start per invocation. The function reports a refused start as
# a batch item failure, which the queue receives again after 30 seconds, 3 times
# in all, then redrives to the dead-letter queue. The mapping never runs more
# than the function's reserved 5 at once, so no start is throttled into a retry
# (scalability-design.md asked for 3 only while the account's limit was 10).
resource "aws_lambda_event_source_mapping" "starter" {
  event_source_arn        = aws_sqs_queue.session_starts.arn
  function_name           = aws_lambda_function.starter.arn
  batch_size              = 1
  function_response_types = ["ReportBatchItemFailures"]

  scaling_config {
    maximum_concurrency = 5
  }
}
