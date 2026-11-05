# One review agent (spec 4.1 "Compute", 5.1, appendix C.2): its own function, version, `live` and `shadow`
# aliases, IAM role and alarms, all driven by agents/<name>/manifest.yaml.
#
# - Runs in the VPC (it parses untrusted PR code).
# - IAM: Bedrock invoke on the configured inference profiles and the foundation models they route to. Nothing else:
#   no S3 (the bundle and output move through Prepare's presigned URLs), no DynamoDB, no GitHub.
# - Release: every image change publishes a version. `shadow` follows the newest version; `live` stays on
#   var.live_version when set (promotion = set it to the shadow version; rollback = set it back).

data "aws_caller_identity" "current" {}

locals {
  name     = var.manifest.name
  short    = "agent-${local.name}"
  fn_name  = "bwr-${var.env}-${local.short}"
  memory   = try(var.manifest.memory_mb, 1024)
  timeout  = try(var.manifest.timeout_s, 300)
  bedrock  = concat(var.bedrock_inference_profile_arns, var.bedrock_foundation_model_arns)
  has_flag = var.appconfig_profile_resource_arn != ""
}

data "aws_iam_policy_document" "agent" {
  statement {
    sid = "BedrockOnlyConfiguredModels"
    # The Converse API is authorized as bedrock:InvokeModel (ConverseStream as InvokeModelWithResponseStream);
    # bedrock:Converse is listed for policy readers and tools that expect it.
    actions = [
      "bedrock:InvokeModel",
      "bedrock:InvokeModelWithResponseStream",
      "bedrock:Converse",
    ]
    resources = local.bedrock
  }

  # Read through the AppConfig Lambda extension (kill switch / pause per agent).
  dynamic "statement" {
    for_each = local.has_flag ? [1] : []
    content {
      sid       = "ReadFlags"
      actions   = ["appconfig:StartConfigurationSession", "appconfig:GetLatestConfiguration"]
      resources = [var.appconfig_profile_resource_arn]
    }
  }
}

module "fn" {
  source = "../function"

  function_name        = local.fn_name
  description          = "Review agent ${local.name} ${var.manifest.version}: ${substr(try(var.manifest.summary, ""), 0, 200)}"
  handler              = "bwr.aws.handlers.agent.handler"
  image_uri            = var.image_uri
  memory_mb            = local.memory
  timeout_s            = local.timeout
  ephemeral_storage_mb = 4096
  publish              = true
  reserved_concurrency = var.reserved_concurrency
  kms_key_arn          = var.kms_key_arn
  log_group_name       = var.log_group.name
  log_group_arn        = var.log_group.arn
  account_id           = data.aws_caller_identity.current.account_id
  subnet_ids           = var.subnet_ids
  security_group_ids   = var.security_group_ids
  environment = merge(var.common_environment, {
    AGENT_NAME        = local.name
    BWR_AGENT_VERSION = var.manifest.version
    BWR_MODEL_SONNET  = var.model_sonnet
    BWR_MODEL_HAIKU   = var.model_haiku
  })
  policy_json = data.aws_iam_policy_document.agent.json
  tags        = merge(var.tags, { "bwr:agent" = local.name, "bwr:agent-version" = var.manifest.version })
}

resource "aws_lambda_alias" "shadow" {
  name             = "shadow"
  description      = "Newest published version of ${local.name}; output stored, never posted"
  function_name    = module.fn.function_name
  function_version = module.fn.version
}

resource "aws_lambda_alias" "live" {
  name             = "live"
  description      = "Version of ${local.name} that posts reviews"
  function_name    = module.fn.function_name
  function_version = coalesce(var.live_version, module.fn.version)
}

# ---------------------------------------------------------------------------------------------------------------
# Alarms (spec 12): error rate above 10% over 1 hour, and any throttling.
# ---------------------------------------------------------------------------------------------------------------

resource "aws_cloudwatch_metric_alarm" "error_rate" {
  alarm_name          = "${local.fn_name}-error-rate"
  alarm_description   = "Agent ${local.name}: errors above ${var.error_rate_threshold_pct}% of invocations over 1 hour"
  comparison_operator = "GreaterThanThreshold"
  threshold           = var.error_rate_threshold_pct
  evaluation_periods  = 1
  treat_missing_data  = "notBreaching"
  alarm_actions       = var.alarm_topic_arns
  ok_actions          = var.alarm_topic_arns

  metric_query {
    id          = "rate"
    expression  = "IF(invocations > 0, 100 * errors / invocations, 0)"
    label       = "Error rate (%)"
    return_data = true
  }

  metric_query {
    id = "errors"
    metric {
      namespace   = "AWS/Lambda"
      metric_name = "Errors"
      dimensions  = { FunctionName = module.fn.function_name }
      period      = 3600
      stat        = "Sum"
    }
  }

  metric_query {
    id = "invocations"
    metric {
      namespace   = "AWS/Lambda"
      metric_name = "Invocations"
      dimensions  = { FunctionName = module.fn.function_name }
      period      = 3600
      stat        = "Sum"
    }
  }

  tags = var.tags
}

resource "aws_cloudwatch_metric_alarm" "throttles" {
  alarm_name          = "${local.fn_name}-throttles"
  alarm_description   = "Agent ${local.name}: Lambda throttled (reserved or account concurrency exhausted)"
  namespace           = "AWS/Lambda"
  metric_name         = "Throttles"
  dimensions          = { FunctionName = module.fn.function_name }
  statistic           = "Sum"
  period              = 300
  evaluation_periods  = 1
  threshold           = 0
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = var.alarm_topic_arns
  ok_actions          = var.alarm_topic_arns
  tags                = var.tags
}
