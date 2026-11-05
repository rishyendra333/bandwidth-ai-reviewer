# The review pipeline (spec 4, 4.3 steps 3-8): Step Functions Standard over Fetch -> Prepare -> Map(Agent, Progress)
# -> Aggregate -> Post, plus the Finalizer for executions that FAILED, TIMED_OUT or were ABORTED.

data "aws_caller_identity" "current" {}
data "aws_region" "current" {}
data "aws_partition" "current" {}

locals {
  account_id = data.aws_caller_identity.current.account_id
  region     = data.aws_region.current.region
  partition  = data.aws_partition.current.partition
  prefix     = "bwr-${var.env}"

  state_machine_name = "${local.prefix}-review"
  # Built from the name (not the resource) so the Finalizer's policy and the EventBridge rule don't depend on the
  # state machine, which depends on the functions.
  state_machine_arn = "arn:${local.partition}:states:${local.region}:${local.account_id}:stateMachine:${local.state_machine_name}"
  execution_arns    = "arn:${local.partition}:states:${local.region}:${local.account_id}:execution:${local.state_machine_name}:*"

  broker_alias_arn = { for c in ["fetch", "progress", "post"] :
  c => "arn:${local.partition}:lambda:${local.region}:${local.account_id}:function:${var.broker_function_name}:${c}" }

  vpc = {
    subnet_ids         = var.subnet_ids
    security_group_ids = var.security_group_ids
  }
}

# ---------------------------------------------------------------------------------------------------------------
# Policies
# ---------------------------------------------------------------------------------------------------------------

data "aws_iam_policy_document" "table_and_key" {
  statement {
    sid       = "Table"
    actions   = ["dynamodb:GetItem", "dynamodb:PutItem", "dynamodb:UpdateItem", "dynamodb:DeleteItem", "dynamodb:Query", "dynamodb:Scan", "dynamodb:BatchWriteItem", "dynamodb:ConditionCheckItem"]
    resources = [var.table_arn]
  }
  statement {
    sid       = "DataKey"
    actions   = ["kms:Decrypt", "kms:GenerateDataKey"]
    resources = [var.kms_key_arn]
  }
}

data "aws_iam_policy_document" "fetch" {
  source_policy_documents = [data.aws_iam_policy_document.table_and_key.json]
  statement {
    sid       = "RawTree"
    actions   = ["s3:PutObject", "s3:GetObject", "s3:PutObjectTagging"]
    resources = ["${var.runs_bucket_arn}/raw/*"]
  }
  statement {
    sid       = "RawTreeExists"
    actions   = ["s3:ListBucket"]
    resources = [var.runs_bucket_arn]
    condition {
      test     = "StringLike"
      variable = "s3:prefix"
      values   = ["raw/*"]
    }
  }
  statement {
    sid       = "OwnBrokerAlias"
    actions   = ["lambda:InvokeFunction"]
    resources = [local.broker_alias_arn["fetch"]]
  }
}

data "aws_iam_policy_document" "prepare" {
  source_policy_documents = [data.aws_iam_policy_document.table_and_key.json]
  statement {
    # Prepare signs the agents' presigned GET (bundle, tree) and PUT (agent output, prompt log) URLs, so its role
    # is the one S3 checks when an agent uses them.
    sid     = "RunData"
    actions = ["s3:GetObject", "s3:PutObject", "s3:PutObjectTagging"]
    resources = [
      "${var.runs_bucket_arn}/raw/*",
      "${var.runs_bucket_arn}/trees/*",
      "${var.runs_bucket_arn}/runs/*",
    ]
  }
  statement {
    sid       = "ListRunData"
    actions   = ["s3:ListBucket"]
    resources = [var.runs_bucket_arn]
  }
  statement {
    sid       = "Knowledge"
    actions   = ["s3:GetObject"]
    resources = ["${var.knowledge_bucket_arn}/*"]
  }
  statement {
    sid       = "PromptLogPutUrls"
    actions   = ["s3:PutObject"]
    resources = ["${var.prompts_bucket_arn}/*"]
  }
  statement {
    sid       = "ReadFlags"
    actions   = ["appconfig:StartConfigurationSession", "appconfig:GetLatestConfiguration"]
    resources = [var.appconfig_profile_resource_arn]
  }
}

data "aws_iam_policy_document" "progress" {
  source_policy_documents = [data.aws_iam_policy_document.table_and_key.json]
  statement {
    sid       = "OwnBrokerAlias"
    actions   = ["lambda:InvokeFunction"]
    resources = [local.broker_alias_arn["progress"]]
  }
}

data "aws_iam_policy_document" "aggregate" {
  source_policy_documents = [data.aws_iam_policy_document.table_and_key.json]
  statement {
    sid       = "ReadAgentOutputsWriteReview"
    actions   = ["s3:GetObject", "s3:PutObject"]
    resources = ["${var.runs_bucket_arn}/runs/*"]
  }
}

data "aws_iam_policy_document" "post" {
  source_policy_documents = [data.aws_iam_policy_document.table_and_key.json]
  statement {
    sid       = "ReadReview"
    actions   = ["s3:GetObject"]
    resources = ["${var.runs_bucket_arn}/runs/*"]
  }
  statement {
    sid       = "OwnBrokerAlias"
    actions   = ["lambda:InvokeFunction"]
    resources = [local.broker_alias_arn["post"]]
  }
}

data "aws_iam_policy_document" "finalizer" {
  source_policy_documents = [data.aws_iam_policy_document.table_and_key.json]
  statement {
    sid       = "ReadExecutionInput"
    actions   = ["states:DescribeExecution"]
    resources = [local.execution_arns]
  }
  statement {
    sid       = "ProgressBrokerAlias"
    actions   = ["lambda:InvokeFunction"]
    resources = [local.broker_alias_arn["progress"]]
  }
}

# ---------------------------------------------------------------------------------------------------------------
# Functions (contract table: handler, VPC placement, broker alias)
# ---------------------------------------------------------------------------------------------------------------

locals {
  functions = {
    fetch = {
      description = "Fetches PR metadata and git objects into S3 (outside the VPC; never parses code)"
      memory      = 2048
      timeout     = var.fetch_timeout_s
      storage     = 4096
      in_vpc      = false
      policy      = data.aws_iam_policy_document.fetch.json
      env = {
        BWR_RUNS_BUCKET           = var.runs_bucket
        BWR_TOKEN_BROKER_FUNCTION = var.broker_function_name
        BWR_TOKEN_BROKER_ALIAS    = "fetch"
      }
    }
    prepare = {
      description = "Builds the run bundle and one Map item per agent (in the VPC)"
      memory      = 3008
      timeout     = var.prepare_timeout_s
      storage     = 4096
      in_vpc      = true
      policy      = data.aws_iam_policy_document.prepare.json
      env = {
        BWR_RUNS_BUCKET      = var.runs_bucket
        BWR_KNOWLEDGE_BUCKET = var.knowledge_bucket
        BWR_PROMPTS_BUCKET   = var.prompts_bucket
        BWR_AGENT_FUNCTIONS  = var.agent_functions_json
      }
    }
    progress = {
      description = "Sequence-numbered status comment and check run updates"
      memory      = 512
      timeout     = var.progress_timeout_s
      storage     = 512
      in_vpc      = false
      policy      = data.aws_iam_policy_document.progress.json
      env = {
        BWR_TOKEN_BROKER_FUNCTION = var.broker_function_name
        BWR_TOKEN_BROKER_ALIAS    = "progress"
      }
    }
    aggregate = {
      description = "Findings pipeline and review rendering (in the VPC)"
      memory      = 2048
      timeout     = var.aggregate_timeout_s
      storage     = 1024
      in_vpc      = true
      policy      = data.aws_iam_policy_document.aggregate.json
      env = {
        BWR_RUNS_BUCKET = var.runs_bucket
      }
    }
    post = {
      description = "Posts the review, completes the check, resolves fixed threads"
      memory      = 1024
      timeout     = var.post_timeout_s
      storage     = 512
      in_vpc      = false
      policy      = data.aws_iam_policy_document.post.json
      env = {
        BWR_RUNS_BUCKET           = var.runs_bucket
        BWR_TOKEN_BROKER_FUNCTION = var.broker_function_name
        BWR_TOKEN_BROKER_ALIAS    = "post"
      }
    }
    finalizer = {
      description = "Terminal status for FAILED / TIMED_OUT / ABORTED executions; frees the claim"
      memory      = 512
      timeout     = 60
      storage     = 512
      in_vpc      = false
      policy      = data.aws_iam_policy_document.finalizer.json
      env = {
        BWR_STATE_MACHINE_ARN     = local.state_machine_arn
        BWR_TOKEN_BROKER_FUNCTION = var.broker_function_name
        BWR_TOKEN_BROKER_ALIAS    = "progress"
      }
    }
  }
}

module "fn" {
  source   = "../function"
  for_each = local.functions

  function_name        = "${local.prefix}-${each.key}"
  description          = each.value.description
  handler              = "bwr.aws.handlers.${each.key}.handler"
  image_uri            = var.image_uri
  memory_mb            = each.value.memory
  timeout_s            = each.value.timeout
  ephemeral_storage_mb = each.value.storage
  kms_key_arn          = var.kms_key_arn
  log_group_name       = var.log_groups[each.key].name
  log_group_arn        = var.log_groups[each.key].arn
  account_id           = local.account_id
  subnet_ids           = each.value.in_vpc ? local.vpc.subnet_ids : []
  security_group_ids   = each.value.in_vpc ? local.vpc.security_group_ids : []
  environment          = merge(var.common_environment, each.value.env)
  policy_json          = each.value.policy
  tags                 = var.tags
}

# ---------------------------------------------------------------------------------------------------------------
# State machine
# ---------------------------------------------------------------------------------------------------------------

data "aws_iam_policy_document" "sfn_assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["states.amazonaws.com"]
    }
    condition {
      test     = "StringEquals"
      variable = "aws:SourceAccount"
      values   = [local.account_id]
    }
    condition {
      test     = "ArnLike"
      variable = "aws:SourceArn"
      values   = [local.state_machine_arn]
    }
  }
}

resource "aws_iam_role" "sfn" {
  name               = "${local.prefix}-review-sfn"
  assume_role_policy = data.aws_iam_policy_document.sfn_assume.json
  tags               = var.tags
}

data "aws_iam_policy_document" "sfn" {
  statement {
    sid     = "InvokePipelineFunctions"
    actions = ["lambda:InvokeFunction"]
    # Unqualified and qualified ARNs of the pipeline functions, plus exactly the agent aliases (live and shadow).
    resources = concat(
      [for k in ["fetch", "prepare", "progress", "aggregate", "post"] : module.fn[k].arn],
      [for k in ["fetch", "prepare", "progress", "aggregate", "post"] : "${module.fn[k].arn}:*"],
      var.agent_alias_arns,
    )
  }
  statement {
    sid = "XRay"
    actions = [
      "xray:PutTraceSegments",
      "xray:PutTelemetryRecords",
      "xray:GetSamplingRules",
      "xray:GetSamplingTargets",
    ]
    resources = ["*"]
  }
  statement {
    # Vended log delivery for Step Functions requires these account-level actions on "*".
    sid = "Logs"
    actions = [
      "logs:CreateLogDelivery",
      "logs:GetLogDelivery",
      "logs:UpdateLogDelivery",
      "logs:DeleteLogDelivery",
      "logs:ListLogDeliveries",
      "logs:PutResourcePolicy",
      "logs:DescribeResourcePolicies",
      "logs:DescribeLogGroups",
    ]
    resources = ["*"]
  }
  statement {
    sid       = "StateEncryption"
    actions   = ["kms:Decrypt", "kms:GenerateDataKey"]
    resources = [var.kms_key_arn]
    condition {
      test     = "StringEquals"
      variable = "kms:EncryptionContext:aws:states:stateMachineArn"
      values   = [local.state_machine_arn]
    }
  }
}

resource "aws_iam_role_policy" "sfn" {
  name   = "review-sfn"
  role   = aws_iam_role.sfn.id
  policy = data.aws_iam_policy_document.sfn.json
}

resource "aws_cloudwatch_log_group" "sfn" {
  #checkov:skip=CKV_AWS_338:Spec 10 fixes CloudWatch Logs retention at 30 days
  name              = "/aws/vendedlogs/states/${local.state_machine_name}"
  retention_in_days = 30
  kms_key_id        = var.kms_key_arn
  tags              = var.tags
}

resource "aws_sfn_state_machine" "review" {
  #checkov:skip=CKV_AWS_285:Logging is on at ERROR without execution data on purpose: state carries 15-minute presigned S3 URLs, which must not be copied into logs; full history stays in Step Functions (90 days)
  name     = local.state_machine_name
  type     = "STANDARD"
  role_arn = aws_iam_role.sfn.arn

  definition = templatefile("${path.module}/pipeline.asl.json", {
    fetch_arn           = module.fn["fetch"].arn
    prepare_arn         = module.fn["prepare"].arn
    progress_arn        = module.fn["progress"].arn
    aggregate_arn       = module.fn["aggregate"].arn
    post_arn            = module.fn["post"].arn
    max_concurrency     = var.max_concurrency
    execution_timeout_s = var.execution_timeout_s
    fetch_timeout_s     = var.fetch_timeout_s + 30
    prepare_timeout_s   = var.prepare_timeout_s + 30
    agent_timeout_s     = var.agent_task_timeout_s
    progress_timeout_s  = var.progress_timeout_s + 10
    aggregate_timeout_s = var.aggregate_timeout_s + 30
    post_timeout_s      = var.post_timeout_s + 30
  })

  logging_configuration {
    log_destination        = "${aws_cloudwatch_log_group.sfn.arn}:*"
    include_execution_data = false # state holds no secrets, but keep payloads out of logs anyway
    level                  = "ERROR"
  }

  tracing_configuration {
    enabled = true
  }

  encryption_configuration {
    type                              = "CUSTOMER_MANAGED_KMS_KEY"
    kms_key_id                        = var.kms_key_arn
    kms_data_key_reuse_period_seconds = 300
  }

  tags = var.tags

  depends_on = [aws_iam_role_policy.sfn]
}

# ---------------------------------------------------------------------------------------------------------------
# Finalizer: EventBridge rule on execution status change (FAILED, TIMED_OUT, ABORTED)
# ---------------------------------------------------------------------------------------------------------------

resource "aws_cloudwatch_event_rule" "execution_failed" {
  name        = "${local.prefix}-review-terminal-failure"
  description = "Review executions that FAILED, TIMED_OUT or were ABORTED -> Finalizer"
  event_pattern = jsonencode({
    source        = ["aws.states"]
    "detail-type" = ["Step Functions Execution Status Change"]
    detail = {
      status          = ["FAILED", "TIMED_OUT", "ABORTED"]
      stateMachineArn = [local.state_machine_arn]
    }
  })
  tags = var.tags
}

resource "aws_sqs_queue" "finalizer_dlq" {
  name                      = "${local.prefix}-finalizer-dlq"
  message_retention_seconds = 1209600
  kms_master_key_id         = var.kms_key_arn
  tags                      = var.tags
}

data "aws_iam_policy_document" "finalizer_dlq" {
  statement {
    sid       = "EventBridgeDeadLetters"
    actions   = ["sqs:SendMessage"]
    resources = [aws_sqs_queue.finalizer_dlq.arn]
    principals {
      type        = "Service"
      identifiers = ["events.amazonaws.com"]
    }
    condition {
      test     = "ArnEquals"
      variable = "aws:SourceArn"
      values   = [aws_cloudwatch_event_rule.execution_failed.arn]
    }
  }
  statement {
    sid       = "DenyInsecureTransport"
    effect    = "Deny"
    actions   = ["sqs:*"]
    resources = [aws_sqs_queue.finalizer_dlq.arn]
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

resource "aws_sqs_queue_policy" "finalizer_dlq" {
  queue_url = aws_sqs_queue.finalizer_dlq.id
  policy    = data.aws_iam_policy_document.finalizer_dlq.json
}

resource "aws_cloudwatch_event_target" "finalizer" {
  rule = aws_cloudwatch_event_rule.execution_failed.name
  arn  = module.fn["finalizer"].arn

  retry_policy {
    maximum_event_age_in_seconds = 3600
    maximum_retry_attempts       = 10
  }

  dead_letter_config {
    arn = aws_sqs_queue.finalizer_dlq.arn
  }
}

resource "aws_lambda_permission" "finalizer" {
  statement_id  = "AllowEventBridgeFinalizer"
  action        = "lambda:InvokeFunction"
  function_name = module.fn["finalizer"].function_name
  principal     = "events.amazonaws.com"
  source_arn    = aws_cloudwatch_event_rule.execution_failed.arn
}
