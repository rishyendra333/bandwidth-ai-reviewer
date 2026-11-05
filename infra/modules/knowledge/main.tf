# Code knowledge (spec 6, 7.3, 10): Index λ (in the VPC; builds graphs and profiles from the raw tree Events staged),
# Learner λ (weekly conventions learner, and the `learn` command), Purge λ (nightly cleanup and uninstall purge),
# and the EventBridge Scheduler schedules.

data "aws_caller_identity" "current" {}
data "aws_region" "current" {}
data "aws_partition" "current" {}

locals {
  account_id = data.aws_caller_identity.current.account_id
  region     = data.aws_region.current.region
  partition  = data.aws_partition.current.partition
  prefix     = "bwr-${var.env}"

  learner_broker_alias_arn = "arn:${local.partition}:lambda:${local.region}:${local.account_id}:function:${var.broker_function_name}:learner"
  bedrock                  = concat(var.bedrock_inference_profile_arns, var.bedrock_foundation_model_arns)
}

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

data "aws_iam_policy_document" "index" {
  source_policy_documents = [data.aws_iam_policy_document.table_and_key.json]
  statement {
    sid       = "ReadRawTree"
    actions   = ["s3:GetObject"]
    resources = ["${var.runs_bucket_arn}/raw/*"]
  }
  statement {
    sid       = "WriteKnowledge"
    actions   = ["s3:GetObject", "s3:PutObject"]
    resources = ["${var.knowledge_bucket_arn}/*"]
  }
  statement {
    sid       = "Bedrock"
    actions   = ["bedrock:InvokeModel", "bedrock:Converse"]
    resources = local.bedrock
  }
}

data "aws_iam_policy_document" "learner" {
  source_policy_documents = [data.aws_iam_policy_document.table_and_key.json]
  statement {
    sid       = "Knowledge"
    actions   = ["s3:GetObject", "s3:PutObject"]
    resources = ["${var.knowledge_bucket_arn}/*"]
  }
  statement {
    sid       = "Bedrock"
    actions   = ["bedrock:InvokeModel", "bedrock:Converse"]
    resources = local.bedrock
  }
  statement {
    sid       = "OwnBrokerAlias"
    actions   = ["lambda:InvokeFunction"]
    resources = [local.learner_broker_alias_arn]
  }
}

data "aws_iam_policy_document" "purge" {
  statement {
    sid       = "ListAndDeleteAllVersions"
    actions   = ["s3:ListBucket", "s3:ListBucketVersions"]
    resources = var.bucket_arns
  }
  statement {
    sid       = "DeleteObjects"
    actions   = ["s3:DeleteObject", "s3:DeleteObjectVersion"]
    resources = [for b in var.bucket_arns : "${b}/*"]
  }
  statement {
    sid       = "DeleteItems"
    actions   = ["dynamodb:GetItem", "dynamodb:PutItem", "dynamodb:UpdateItem", "dynamodb:DeleteItem", "dynamodb:Query", "dynamodb:Scan", "dynamodb:BatchWriteItem", "dynamodb:ConditionCheckItem"]
    resources = [var.table_arn]
  }
  statement {
    sid       = "DataKey"
    actions   = ["kms:Decrypt"]
    resources = [var.kms_key_arn]
  }
}

locals {
  functions = {
    index = {
      description = "Builds the merge-base code graph and repo profile (in the VPC)"
      memory      = 3008
      timeout     = 900
      storage     = 4096
      in_vpc      = true
      policy      = data.aws_iam_policy_document.index.json
      env = {
        BWR_RUNS_BUCKET      = var.runs_bucket
        BWR_KNOWLEDGE_BUCKET = var.knowledge_bucket
        BWR_MODEL_SONNET     = var.model_sonnet
        BWR_MODEL_HAIKU      = var.model_haiku
      }
    }
    learner = {
      description = "Learns conventions from review history (weekly, and the learn command)"
      memory      = 1024
      timeout     = 900
      storage     = 1024
      in_vpc      = false
      policy      = data.aws_iam_policy_document.learner.json
      env = {
        BWR_KNOWLEDGE_BUCKET      = var.knowledge_bucket
        BWR_MODEL_SONNET          = var.model_sonnet
        BWR_MODEL_HAIKU           = var.model_haiku
        BWR_TOKEN_BROKER_FUNCTION = var.broker_function_name
        BWR_TOKEN_BROKER_ALIAS    = "learner"
      }
    }
    purge = {
      description = "Nightly cleanup and uninstall purge: all S3 versions and DynamoDB items of a repo"
      memory      = 512
      timeout     = 900
      storage     = 512
      in_vpc      = false
      policy      = data.aws_iam_policy_document.purge.json
      env = {
        BWR_RUNS_BUCKET      = var.runs_bucket
        BWR_KNOWLEDGE_BUCKET = var.knowledge_bucket
        BWR_PROMPTS_BUCKET   = var.prompts_bucket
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
  subnet_ids           = each.value.in_vpc ? var.subnet_ids : []
  security_group_ids   = each.value.in_vpc ? var.security_group_ids : []
  environment          = merge(var.common_environment, each.value.env)
  policy_json          = each.value.policy
  tags                 = var.tags
}

# Async invocations (Events -> Index/Purge, Dispatcher -> Learner, Scheduler) land failures in a DLQ.
resource "aws_sqs_queue" "async_dlq" {
  name                      = "${local.prefix}-knowledge-async-dlq"
  message_retention_seconds = 1209600
  kms_master_key_id         = var.kms_key_arn
  tags                      = var.tags
}

resource "aws_lambda_function_event_invoke_config" "async" {
  for_each                     = module.fn
  function_name                = each.value.function_name
  maximum_retry_attempts       = 2
  maximum_event_age_in_seconds = 3600
  destination_config {
    on_failure {
      destination = aws_sqs_queue.async_dlq.arn
    }
  }
}

data "aws_iam_policy_document" "async_dlq_send" {
  statement {
    actions   = ["sqs:SendMessage"]
    resources = [aws_sqs_queue.async_dlq.arn]
  }
}

resource "aws_iam_role_policy" "async_dlq_send" {
  for_each = module.fn
  name     = "async-failure-destination"
  role     = each.value.role_name
  policy   = data.aws_iam_policy_document.async_dlq_send.json
}

# ---------------------------------------------------------------------------------------------------------------
# Schedules (EventBridge Scheduler)
# ---------------------------------------------------------------------------------------------------------------

data "aws_iam_policy_document" "scheduler_assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["scheduler.amazonaws.com"]
    }
    condition {
      test     = "StringEquals"
      variable = "aws:SourceAccount"
      values   = [local.account_id]
    }
  }
}

resource "aws_iam_role" "scheduler" {
  name               = "${local.prefix}-scheduler"
  assume_role_policy = data.aws_iam_policy_document.scheduler_assume.json
  tags               = var.tags
}

data "aws_iam_policy_document" "scheduler" {
  statement {
    actions   = ["lambda:InvokeFunction"]
    resources = [module.fn["learner"].arn, module.fn["purge"].arn]
  }
  statement {
    actions   = ["kms:Decrypt"]
    resources = [var.kms_key_arn]
  }
}

resource "aws_iam_role_policy" "scheduler" {
  name   = "invoke-knowledge"
  role   = aws_iam_role.scheduler.id
  policy = data.aws_iam_policy_document.scheduler.json
}

resource "aws_scheduler_schedule_group" "this" {
  name = local.prefix
  tags = var.tags
}

resource "aws_scheduler_schedule" "this" {
  for_each = {
    learner-weekly  = { expr = var.learner_schedule, fn = "learner", input = { action = "learn_all" } }
    cleanup-nightly = { expr = var.cleanup_schedule, fn = "purge", input = { action = "cleanup" } }
    purge-nightly   = { expr = var.purge_schedule, fn = "purge", input = { action = "purge_uninstalled" } }
  }

  name                         = "${local.prefix}-${each.key}"
  group_name                   = aws_scheduler_schedule_group.this.name
  schedule_expression          = each.value.expr
  schedule_expression_timezone = "UTC"
  kms_key_arn                  = var.kms_key_arn

  flexible_time_window {
    mode                      = "FLEXIBLE"
    maximum_window_in_minutes = 30
  }

  target {
    arn      = module.fn[each.value.fn].arn
    role_arn = aws_iam_role.scheduler.arn
    input    = jsonencode(each.value.input)

    retry_policy {
      maximum_retry_attempts       = 2
      maximum_event_age_in_seconds = 3600
    }

    dead_letter_config {
      arn = aws_sqs_queue.async_dlq.arn
    }
  }
}

data "aws_iam_policy_document" "async_dlq" {
  statement {
    sid       = "SchedulerDeadLetters"
    actions   = ["sqs:SendMessage"]
    resources = [aws_sqs_queue.async_dlq.arn]
    principals {
      type        = "Service"
      identifiers = ["scheduler.amazonaws.com"]
    }
    condition {
      test     = "StringEquals"
      variable = "aws:SourceAccount"
      values   = [local.account_id]
    }
  }
  statement {
    sid       = "DenyInsecureTransport"
    effect    = "Deny"
    actions   = ["sqs:*"]
    resources = [aws_sqs_queue.async_dlq.arn]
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

resource "aws_sqs_queue_policy" "async_dlq" {
  queue_url = aws_sqs_queue.async_dlq.id
  policy    = data.aws_iam_policy_document.async_dlq.json
}
