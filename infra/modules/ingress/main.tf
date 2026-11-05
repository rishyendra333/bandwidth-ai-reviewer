# Webhook ingress (spec 4, 4.1, 4.3 steps 1-2).
#
# API Gateway HTTP API (POST /webhook, route throttling) -> Ingress λ (reserved concurrency; verifies the signature,
# routes, records the delivery) -> two SQS queues with DLQs:
#   commands -> Dispatcher λ (alias `live`, provisioned concurrency 1) -> StartExecution
#   events   -> Events λ (push -> Index, PR closed / thread resolved -> feedback, installation -> setup / purge)
# All three functions run outside the VPC; none of them parses code.

data "aws_caller_identity" "current" {}
data "aws_region" "current" {}
data "aws_partition" "current" {}

locals {
  account_id = data.aws_caller_identity.current.account_id
  region     = data.aws_region.current.region
  partition  = data.aws_partition.current.partition
  prefix     = "bwr-${var.env}"

  broker_alias_arn = { for c in ["dispatcher", "events"] :
  c => "arn:${local.partition}:lambda:${local.region}:${local.account_id}:function:${var.broker_function_name}:${c}" }

  queues = {
    commands = { visibility = 6 * var.dispatcher_timeout_s, retention = 345600 }
    events   = { visibility = 6 * var.events_timeout_s, retention = 345600 }
  }
}

# ---------------------------------------------------------------------------------------------------------------
# Queues
# ---------------------------------------------------------------------------------------------------------------

resource "aws_sqs_queue" "dlq" {
  for_each                  = local.queues
  name                      = "${local.prefix}-${each.key}-dlq"
  message_retention_seconds = 1209600
  kms_master_key_id         = var.kms_key_arn
  tags                      = var.tags
}

resource "aws_sqs_queue" "this" {
  for_each                   = local.queues
  name                       = "${local.prefix}-${each.key}"
  visibility_timeout_seconds = each.value.visibility
  message_retention_seconds  = each.value.retention
  kms_master_key_id          = var.kms_key_arn
  redrive_policy = jsonencode({
    deadLetterTargetArn = aws_sqs_queue.dlq[each.key].arn
    maxReceiveCount     = 5
  })
  tags = var.tags
}

resource "aws_sqs_queue_redrive_allow_policy" "dlq" {
  for_each  = local.queues
  queue_url = aws_sqs_queue.dlq[each.key].id
  redrive_allow_policy = jsonencode({
    redrivePermission = "byQueue"
    sourceQueueArns   = [aws_sqs_queue.this[each.key].arn]
  })
}

data "aws_iam_policy_document" "queue" {
  for_each = merge(
    { for k, q in aws_sqs_queue.this : k => q.arn },
    { for k, q in aws_sqs_queue.dlq : "${k}-dlq" => q.arn },
  )

  statement {
    sid       = "DenyInsecureTransport"
    effect    = "Deny"
    actions   = ["sqs:*"]
    resources = [each.value]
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

resource "aws_sqs_queue_policy" "this" {
  for_each  = aws_sqs_queue.this
  queue_url = each.value.id
  policy    = data.aws_iam_policy_document.queue[each.key].json
}

resource "aws_sqs_queue_policy" "dlq" {
  for_each  = aws_sqs_queue.dlq
  queue_url = each.value.id
  policy    = data.aws_iam_policy_document.queue["${each.key}-dlq"].json
}

# ---------------------------------------------------------------------------------------------------------------
# Shared policy pieces
# ---------------------------------------------------------------------------------------------------------------

data "aws_iam_policy_document" "kms_and_table" {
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

data "aws_iam_policy_document" "appconfig" {
  statement {
    sid       = "ReadFlags"
    actions   = ["appconfig:StartConfigurationSession", "appconfig:GetLatestConfiguration"]
    resources = [var.appconfig_profile_resource_arn]
  }
}

# ---------------------------------------------------------------------------------------------------------------
# Ingress λ
# ---------------------------------------------------------------------------------------------------------------

data "aws_iam_policy_document" "ingress" {
  source_policy_documents = [data.aws_iam_policy_document.kms_and_table.json]

  statement {
    sid       = "WebhookSecret"
    actions   = ["secretsmanager:GetSecretValue"]
    resources = [var.webhook_secret_arn]
  }
  statement {
    sid       = "Enqueue"
    actions   = ["sqs:SendMessage"]
    resources = [for q in aws_sqs_queue.this : q.arn]
  }
}

module "ingress" {
  source = "../function"

  function_name        = "${local.prefix}-ingress"
  description          = "Verifies GitHub webhook signatures and enqueues deliveries"
  handler              = "bwr.aws.handlers.ingress.handler"
  image_uri            = var.image_uri
  memory_mb            = 512
  timeout_s            = 10
  reserved_concurrency = var.ingress_reserved_concurrency
  kms_key_arn          = var.kms_key_arn
  log_group_name       = var.log_groups["ingress"].name
  log_group_arn        = var.log_groups["ingress"].arn
  account_id           = local.account_id
  environment = merge(var.common_environment, {
    BWR_COMMANDS_QUEUE_URL = aws_sqs_queue.this["commands"].url
    BWR_EVENTS_QUEUE_URL   = aws_sqs_queue.this["events"].url
    BWR_WEBHOOK_SECRET_ARN = var.webhook_secret_arn
  })
  policy_json = data.aws_iam_policy_document.ingress.json
  tags        = var.tags
}

# ---------------------------------------------------------------------------------------------------------------
# Dispatcher λ (commands queue; alias `live` with provisioned concurrency 1)
# ---------------------------------------------------------------------------------------------------------------

data "aws_iam_policy_document" "dispatcher" {
  source_policy_documents = [data.aws_iam_policy_document.kms_and_table.json, data.aws_iam_policy_document.appconfig.json]

  statement {
    sid       = "ConsumeCommands"
    actions   = ["sqs:ReceiveMessage", "sqs:DeleteMessage", "sqs:GetQueueAttributes", "sqs:ChangeMessageVisibility"]
    resources = [aws_sqs_queue.this["commands"].arn]
  }
  statement {
    sid       = "StartReview"
    actions   = ["states:StartExecution"]
    resources = [var.state_machine_arn]
  }
  statement {
    sid       = "OwnBrokerAlias"
    actions   = ["lambda:InvokeFunction"]
    resources = [local.broker_alias_arn["dispatcher"]]
  }
  statement {
    sid       = "LearnCommand"
    actions   = ["lambda:InvokeFunction"]
    resources = [var.learner_function_arn]
  }
}

module "dispatcher" {
  source = "../function"

  function_name  = "${local.prefix}-dispatcher"
  description    = "Parses commands, claims the run, posts the status comment, starts the review"
  handler        = "bwr.aws.handlers.dispatcher.handler"
  image_uri      = var.dispatcher_image_uri != "" ? var.dispatcher_image_uri : var.image_uri
  memory_mb      = 1024
  timeout_s      = var.dispatcher_timeout_s
  publish        = true
  kms_key_arn    = var.kms_key_arn
  log_group_name = var.log_groups["dispatcher"].name
  log_group_arn  = var.log_groups["dispatcher"].arn
  account_id     = local.account_id
  environment = merge(var.common_environment, {
    BWR_STATE_MACHINE_ARN     = var.state_machine_arn
    BWR_TOKEN_BROKER_FUNCTION = var.broker_function_name
    BWR_TOKEN_BROKER_ALIAS    = "dispatcher"
    BWR_LEARNER_FUNCTION      = var.learner_function_arn
  })
  policy_json = data.aws_iam_policy_document.dispatcher.json
  tags        = var.tags
}

resource "aws_lambda_alias" "dispatcher_live" {
  name             = "live"
  function_name    = module.dispatcher.function_name
  function_version = module.dispatcher.version
}

resource "aws_lambda_provisioned_concurrency_config" "dispatcher" {
  count                             = var.dispatcher_provisioned_concurrency > 0 ? 1 : 0
  function_name                     = module.dispatcher.function_name
  qualifier                         = aws_lambda_alias.dispatcher_live.name
  provisioned_concurrent_executions = var.dispatcher_provisioned_concurrency
}

resource "aws_lambda_event_source_mapping" "commands" {
  event_source_arn        = aws_sqs_queue.this["commands"].arn
  function_name           = aws_lambda_alias.dispatcher_live.arn
  batch_size              = 1
  function_response_types = ["ReportBatchItemFailures"]
  scaling_config {
    maximum_concurrency = 10
  }
}

# ---------------------------------------------------------------------------------------------------------------
# Events λ (events queue)
# ---------------------------------------------------------------------------------------------------------------

data "aws_iam_policy_document" "events" {
  source_policy_documents = [data.aws_iam_policy_document.kms_and_table.json]

  statement {
    sid       = "ConsumeEvents"
    actions   = ["sqs:ReceiveMessage", "sqs:DeleteMessage", "sqs:GetQueueAttributes", "sqs:ChangeMessageVisibility"]
    resources = [aws_sqs_queue.this["events"].arn]
  }
  statement {
    sid       = "OwnBrokerAlias"
    actions   = ["lambda:InvokeFunction"]
    resources = [local.broker_alias_arn["events"]]
  }
  statement {
    sid       = "IndexAndPurge"
    actions   = ["lambda:InvokeFunction"]
    resources = [var.index_function_arn, var.purge_function_arn]
  }
  statement {
    # Index runs in the VPC and can't reach GitHub, so Events stages the default-branch tree for it.
    sid       = "StageRawTreeForIndex"
    actions   = ["s3:PutObject", "s3:PutObjectTagging"]
    resources = ["${var.runs_bucket_arn}/raw/*"]
  }
}

module "events" {
  source = "../function"

  function_name  = "${local.prefix}-events"
  description    = "Non-command webhook events: indexing, feedback, installation setup and purge"
  handler        = "bwr.aws.handlers.events.handler"
  image_uri      = var.image_uri
  memory_mb      = 1024
  timeout_s      = var.events_timeout_s
  kms_key_arn    = var.kms_key_arn
  log_group_name = var.log_groups["events"].name
  log_group_arn  = var.log_groups["events"].arn
  account_id     = local.account_id
  environment = merge(var.common_environment, {
    BWR_TOKEN_BROKER_FUNCTION = var.broker_function_name
    BWR_TOKEN_BROKER_ALIAS    = "events"
    BWR_RUNS_BUCKET           = var.runs_bucket
    BWR_INDEX_FUNCTION        = var.index_function_arn
    BWR_PURGE_FUNCTION        = var.purge_function_arn
  })
  policy_json = data.aws_iam_policy_document.events.json
  tags        = var.tags
}

resource "aws_lambda_event_source_mapping" "events" {
  event_source_arn        = aws_sqs_queue.this["events"].arn
  function_name           = module.events.arn
  batch_size              = 10
  function_response_types = ["ReportBatchItemFailures"]
  scaling_config {
    maximum_concurrency = 5
  }
}

# ---------------------------------------------------------------------------------------------------------------
# API Gateway HTTP API: POST /webhook
# ---------------------------------------------------------------------------------------------------------------

resource "aws_apigatewayv2_api" "this" {
  name          = "${local.prefix}-webhook"
  protocol_type = "HTTP"
  description   = "GitHub App webhook endpoint"
  tags          = var.tags
}

resource "aws_apigatewayv2_integration" "ingress" {
  api_id                 = aws_apigatewayv2_api.this.id
  integration_type       = "AWS_PROXY"
  integration_uri        = module.ingress.arn
  payload_format_version = "2.0"
  timeout_milliseconds   = 10000
}

resource "aws_apigatewayv2_route" "webhook" {
  #checkov:skip=CKV_AWS_309:GitHub cannot present IAM/JWT credentials; every request is authenticated by the X-Hub-Signature-256 HMAC check in the Ingress Lambda before anything else (spec 4.3)
  api_id    = aws_apigatewayv2_api.this.id
  route_key = "POST /webhook"
  target    = "integrations/${aws_apigatewayv2_integration.ingress.id}"
}

resource "aws_cloudwatch_log_group" "api" {
  #checkov:skip=CKV_AWS_338:Spec 10 fixes CloudWatch Logs retention at 30 days
  name              = "/bwr/${var.env}/api-access"
  retention_in_days = 30
  kms_key_id        = var.kms_key_arn
  tags              = var.tags
}

resource "aws_apigatewayv2_stage" "default" {
  api_id      = aws_apigatewayv2_api.this.id
  name        = "$default"
  auto_deploy = true

  default_route_settings {
    throttling_burst_limit = var.api_burst_limit
    throttling_rate_limit  = var.api_rate_limit
  }

  route_settings {
    route_key              = aws_apigatewayv2_route.webhook.route_key
    throttling_burst_limit = var.api_burst_limit
    throttling_rate_limit  = var.api_rate_limit
  }

  access_log_settings {
    destination_arn = aws_cloudwatch_log_group.api.arn
    format = jsonencode({
      requestId = "$context.requestId"
      ip        = "$context.identity.sourceIp"
      time      = "$context.requestTime"
      route     = "$context.routeKey"
      status    = "$context.status"
      latency   = "$context.responseLatency"
      error     = "$context.integrationErrorMessage"
    })
  }

  tags = var.tags
}

resource "aws_lambda_permission" "api" {
  statement_id  = "AllowApiGatewayWebhook"
  action        = "lambda:InvokeFunction"
  function_name = module.ingress.function_name
  principal     = "apigateway.amazonaws.com"
  source_arn    = "${aws_apigatewayv2_api.this.execution_arn}/*/POST/webhook"
}
