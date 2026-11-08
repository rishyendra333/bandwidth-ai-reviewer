# Operations (spec 12): SNS alarm topic, platform alarms, the dashboard and the monthly budget.
# Per-agent error-rate and throttle alarms live in the agent module.
#
# Custom metrics come from Dispatcher, Post and Finalizer (PutMetricData, src/bwr/aws/metrics.py), namespace "BWR".
#   ReviewsRequested, ReviewsPosted, ReviewsFailed     (dimension Env)
#   AgentCostUsd, AgentFindings, AgentDropped          (dimensions Env, Agent)
#   IndexLagSeconds                                    (dimension Env; age of the oldest un-indexed default-branch push)
#   DismissWrongRate7d                                 (dimensions Env, Agent; percent, emitted daily by the learner)
# IndexLagSeconds and DismissWrongRate7d aren't published yet; their alarms treat missing data as OK.

data "aws_region" "current" {}

locals {
  prefix  = "bwr-${var.env}"
  region  = data.aws_region.current.region
  actions = [aws_sns_topic.alarms.arn]
  ns      = var.metric_namespace
}

resource "aws_sns_topic" "alarms" {
  name              = "${local.prefix}-alarms"
  kms_master_key_id = var.kms_key_arn
  tags              = var.tags
}

data "aws_iam_policy_document" "alarms" {
  statement {
    sid       = "CloudWatchAndBudgets"
    actions   = ["sns:Publish"]
    resources = [aws_sns_topic.alarms.arn]
    principals {
      type        = "Service"
      identifiers = ["cloudwatch.amazonaws.com", "budgets.amazonaws.com"]
    }
    condition {
      test     = "StringEquals"
      variable = "aws:SourceAccount"
      values   = [var.account_id]
    }
  }
}

resource "aws_sns_topic_policy" "alarms" {
  arn    = aws_sns_topic.alarms.arn
  policy = data.aws_iam_policy_document.alarms.json
}

resource "aws_sns_topic_subscription" "email" {
  for_each  = toset(var.alarm_emails)
  topic_arn = aws_sns_topic.alarms.arn
  protocol  = "email"
  endpoint  = each.value
}

# ---------------------------------------------------------------------------------------------------------------
# Alarms
# ---------------------------------------------------------------------------------------------------------------

resource "aws_cloudwatch_metric_alarm" "dlq_depth" {
  for_each            = toset(var.dlq_names)
  alarm_name          = "${each.value}-not-empty"
  alarm_description   = "Messages in ${each.value} (RUNBOOK: DLQ redrive)"
  namespace           = "AWS/SQS"
  metric_name         = "ApproximateNumberOfMessagesVisible"
  dimensions          = { QueueName = each.value }
  statistic           = "Maximum"
  period              = 300
  evaluation_periods  = 1
  threshold           = 0
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = local.actions
  ok_actions          = local.actions
  tags                = var.tags
}

resource "aws_cloudwatch_metric_alarm" "review_failure_rate" {
  alarm_name          = "${local.prefix}-review-failure-rate"
  alarm_description   = "Review executions failing, timing out or aborted above 5% over 1 hour"
  comparison_operator = "GreaterThanThreshold"
  threshold           = 5
  evaluation_periods  = 1
  treat_missing_data  = "notBreaching"
  alarm_actions       = local.actions
  ok_actions          = local.actions

  metric_query {
    id          = "rate"
    expression  = "IF(started > 0, 100 * (failed + timedout + aborted) / started, 0)"
    label       = "Failure rate (%)"
    return_data = true
  }

  dynamic "metric_query" {
    for_each = {
      started  = "ExecutionsStarted"
      failed   = "ExecutionsFailed"
      timedout = "ExecutionsTimedOut"
      aborted  = "ExecutionsAborted"
    }
    content {
      id = metric_query.key
      metric {
        namespace   = "AWS/States"
        metric_name = metric_query.value
        dimensions  = { StateMachineArn = var.state_machine_arn }
        period      = 3600
        stat        = "Sum"
      }
    }
  }

  tags = var.tags
}

resource "aws_cloudwatch_metric_alarm" "bedrock_throttling" {
  alarm_name          = "${local.prefix}-bedrock-throttling"
  alarm_description   = "Bedrock throttled model calls (RUNBOOK: Bedrock outage or throttling; check TPM quotas)"
  namespace           = "AWS/Bedrock"
  metric_name         = "InvocationThrottles"
  statistic           = "Sum"
  period              = 300
  evaluation_periods  = 3
  datapoints_to_alarm = 2
  threshold           = var.bedrock_throttle_threshold
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = local.actions
  ok_actions          = local.actions
  tags                = var.tags
}

resource "aws_cloudwatch_metric_alarm" "finalizer_fired" {
  alarm_name          = "${local.prefix}-finalizer-fired"
  alarm_description   = "The Finalizer ran more than 3 times in an hour (reviews ending FAILED / TIMED_OUT / ABORTED)"
  namespace           = "AWS/Lambda"
  metric_name         = "Invocations"
  dimensions          = { FunctionName = var.finalizer_function_name }
  statistic           = "Sum"
  period              = 3600
  evaluation_periods  = 1
  threshold           = 3
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = local.actions
  ok_actions          = local.actions
  tags                = var.tags
}

resource "aws_cloudwatch_metric_alarm" "index_lag" {
  alarm_name          = "${local.prefix}-index-lag"
  alarm_description   = "Default-branch index older than 1 hour (RUNBOOK: stuck index)"
  namespace           = local.ns
  metric_name         = "IndexLagSeconds"
  dimensions          = { Env = var.env }
  statistic           = "Maximum"
  period              = 300
  evaluation_periods  = 3
  threshold           = 3600
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = local.actions
  ok_actions          = local.actions
  tags                = var.tags
}

resource "aws_cloudwatch_metric_alarm" "dismiss_wrong" {
  for_each            = toset(var.agent_names)
  alarm_name          = "${local.prefix}-agent-${each.value}-dismiss-wrong"
  alarm_description   = "Agent ${each.value}: 'dismiss wrong' above 30% over the last week"
  namespace           = local.ns
  metric_name         = "DismissWrongRate7d"
  dimensions          = { Env = var.env, Agent = each.value }
  statistic           = "Maximum"
  period              = 86400
  evaluation_periods  = 1
  threshold           = 30
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = local.actions
  tags                = var.tags
}

# ---------------------------------------------------------------------------------------------------------------
# Budget: monthly cost, alerts at 80% actual and 100% forecast (daily cost spikes come from the AgentCostUsd metric)
# ---------------------------------------------------------------------------------------------------------------

resource "aws_budgets_budget" "monthly" {
  count = var.create_budget ? 1 : 0

  name         = "${local.prefix}-monthly"
  budget_type  = "COST"
  limit_amount = tostring(var.monthly_budget_usd)
  limit_unit   = "USD"
  time_unit    = "MONTHLY"

  cost_filter {
    name   = "TagKeyValue"
    values = [format("user:bwr:env$%s", var.env)] # tag bwr:env (provider default_tags), activated as a cost allocation tag
  }

  notification {
    comparison_operator       = "GREATER_THAN"
    threshold                 = 80
    threshold_type            = "PERCENTAGE"
    notification_type         = "ACTUAL"
    subscriber_sns_topic_arns = local.actions
  }

  notification {
    comparison_operator       = "GREATER_THAN"
    threshold                 = 100
    threshold_type            = "PERCENTAGE"
    notification_type         = "FORECASTED"
    subscriber_sns_topic_arns = local.actions
  }
}

resource "aws_cloudwatch_metric_alarm" "daily_cost" {
  alarm_name          = "${local.prefix}-daily-cost"
  alarm_description   = "Model cost today above the daily budget (RUNBOOK: cost spike)"
  namespace           = local.ns
  metric_name         = "AgentCostUsd"
  dimensions          = { Env = var.env }
  statistic           = "Sum"
  period              = 86400
  evaluation_periods  = 1
  threshold           = var.monthly_budget_usd / 30
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = local.actions
  tags                = var.tags
}

# ---------------------------------------------------------------------------------------------------------------
# Dashboard
# ---------------------------------------------------------------------------------------------------------------

locals {
  agent_fn = { for a in var.agent_names : a => "${local.prefix}-agent-${a}" }

  widgets = [
    {
      type = "metric", x = 0, y = 0, width = 12, height = 6
      properties = {
        title  = "Reviews requested / posted / failed"
        region = local.region
        stat   = "Sum"
        period = 3600
        metrics = [
          [local.ns, "ReviewsRequested", "Env", var.env],
          [local.ns, "ReviewsPosted", "Env", var.env],
          [local.ns, "ReviewsFailed", "Env", var.env],
          ["AWS/States", "ExecutionsFailed", "StateMachineArn", var.state_machine_arn],
          ["AWS/States", "ExecutionsTimedOut", "StateMachineArn", var.state_machine_arn],
        ]
      }
    },
    {
      type = "metric", x = 12, y = 0, width = 12, height = 6
      properties = {
        title  = "Review latency (p95, ms)"
        region = local.region
        stat   = "p95"
        period = 3600
        metrics = [
          ["AWS/States", "ExecutionTime", "StateMachineArn", var.state_machine_arn],
        ]
      }
    },
    {
      type = "metric", x = 0, y = 6, width = 12, height = 6
      properties = {
        title   = "Latency per step and agent (p95, ms)"
        region  = local.region
        stat    = "p95"
        period  = 3600
        metrics = [for f in concat(var.step_function_names, values(local.agent_fn)) : ["AWS/Lambda", "Duration", "FunctionName", f]]
      }
    },
    {
      type = "metric", x = 12, y = 6, width = 12, height = 6
      properties = {
        title   = "Agent errors"
        region  = local.region
        stat    = "Sum"
        period  = 3600
        metrics = [for a, f in local.agent_fn : ["AWS/Lambda", "Errors", "FunctionName", f]]
      }
    },
    {
      type = "metric", x = 0, y = 12, width = 12, height = 6
      properties = {
        title   = "Findings and drops per agent"
        region  = local.region
        stat    = "Sum"
        period  = 86400
        metrics = concat([for a in var.agent_names : [local.ns, "AgentFindings", "Env", var.env, "Agent", a]], [for a in var.agent_names : [local.ns, "AgentDropped", "Env", var.env, "Agent", a]])
      }
    },
    {
      type = "metric", x = 12, y = 12, width = 12, height = 6
      properties = {
        title   = "Cost per agent per day (USD)"
        region  = local.region
        stat    = "Sum"
        period  = 86400
        metrics = [for a in var.agent_names : [local.ns, "AgentCostUsd", "Env", var.env, "Agent", a]]
      }
    },
    {
      type = "metric", x = 0, y = 18, width = 8, height = 6
      properties = {
        title  = "Bedrock throttling"
        region = local.region
        stat   = "Sum"
        period = 300
        metrics = [
          ["AWS/Bedrock", "InvocationThrottles"],
          ["AWS/Bedrock", "InvocationClientErrors"],
        ]
      }
    },
    {
      type = "metric", x = 8, y = 18, width = 8, height = 6
      properties = {
        title   = "Index freshness (seconds behind)"
        region  = local.region
        stat    = "Maximum"
        period  = 300
        metrics = [[local.ns, "IndexLagSeconds", "Env", var.env]]
      }
    },
    {
      type = "metric", x = 16, y = 18, width = 8, height = 6
      properties = {
        title   = "Feedback: dismiss-wrong rate per agent (7 days, %)"
        region  = local.region
        stat    = "Maximum"
        period  = 86400
        metrics = [for a in var.agent_names : [local.ns, "DismissWrongRate7d", "Env", var.env, "Agent", a]]
      }
    },
  ]
}

resource "aws_cloudwatch_dashboard" "this" {
  dashboard_name = local.prefix
  dashboard_body = jsonencode({ widgets = local.widgets })
}
