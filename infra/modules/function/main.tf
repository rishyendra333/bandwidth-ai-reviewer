# One Lambda function from the shared container image, with its own least-privilege role.
#
# Internal helper used by the ingress, github, pipeline, agent and knowledge modules, so every function gets the same
# baseline: JSON logs into the log group the data module created (30-day retention, KMS), X-Ray active tracing,
# environment variables encrypted with the customer key, optional VPC placement, and a role that can write only its
# own log group plus whatever `policy_json` grants.

data "aws_partition" "current" {}

locals {
  in_vpc = length(var.subnet_ids) > 0
}

data "aws_iam_policy_document" "assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["lambda.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "this" {
  name                 = var.function_name
  assume_role_policy   = data.aws_iam_policy_document.assume.json
  permissions_boundary = var.permissions_boundary_arn
  tags                 = var.tags
}

data "aws_iam_policy_document" "base" {
  statement {
    sid       = "OwnLogGroup"
    actions   = ["logs:CreateLogStream", "logs:PutLogEvents"]
    resources = ["${var.log_group_arn}:*"]
  }

  statement {
    sid       = "XRay"
    actions   = ["xray:PutTraceSegments", "xray:PutTelemetryRecords"]
    resources = ["*"] # X-Ray has no resource-level permissions
  }

  dynamic "statement" {
    # Functions outside the VPC publish the custom metrics the alarms watch (ReviewsRequested, AgentCostUsd, ...).
    # Functions inside the VPC can't reach CloudWatch's API, so they don't get it. Only the BWR namespace.
    for_each = local.in_vpc ? [] : [1]
    content {
      sid       = "PutOwnMetrics"
      actions   = ["cloudwatch:PutMetricData"]
      resources = ["*"] # PutMetricData has no resource-level permissions; the namespace condition scopes it
      condition {
        test     = "StringEquals"
        variable = "cloudwatch:namespace"
        values   = ["BWR"]
      }
    }
  }

  dynamic "statement" {
    for_each = local.in_vpc ? [1] : []
    content {
      # Same actions as AWSLambdaVPCAccessExecutionRole. EC2 network-interface actions have no resource scoping
      # for Describe*; Create/Delete are limited to this account's subnets and security groups.
      sid       = "VpcEniDescribe"
      actions   = ["ec2:DescribeNetworkInterfaces", "ec2:DescribeSubnets", "ec2:DescribeSecurityGroups"]
      resources = ["*"]
    }
  }

  dynamic "statement" {
    for_each = local.in_vpc ? [1] : []
    content {
      sid = "VpcEniManage"
      actions = [
        "ec2:CreateNetworkInterface",
        "ec2:DeleteNetworkInterface",
        "ec2:AssignPrivateIpAddresses",
        "ec2:UnassignPrivateIpAddresses",
      ]
      resources = ["*"]
      condition {
        test     = "StringEquals"
        variable = "aws:ResourceAccount"
        values   = [var.account_id]
      }
    }
  }
}

data "aws_iam_policy_document" "combined" {
  source_policy_documents = compact([data.aws_iam_policy_document.base.json, var.policy_json])
}

resource "aws_iam_role_policy" "this" {
  name   = "${var.function_name}-policy"
  role   = aws_iam_role.this.id
  policy = data.aws_iam_policy_document.combined.json
}

resource "aws_lambda_function" "this" {
  #checkov:skip=CKV_AWS_272:Code signing is not supported for container-image functions; images are pinned by digest from an immutable, scanned ECR repository
  #checkov:skip=CKV_AWS_116:Invoked synchronously (Step Functions, API Gateway) or through SQS event source mappings with their own DLQs; async callers (EventBridge, Scheduler) configure DLQs on the target
  #checkov:skip=CKV_AWS_117:GitHub-facing functions (ingress, dispatcher, events, fetch, progress, post, finalizer, token broker, learner, purge) run outside the VPC by design (spec 4); code-parsing functions set subnet_ids
  #checkov:skip=CKV_AWS_115:Reserved concurrency is set per function through reserved_concurrency where the spec requires it; new accounts often cannot reserve concurrency for every function
  function_name = var.function_name
  description   = var.description
  role          = aws_iam_role.this.arn
  package_type  = "Image"
  image_uri     = var.image_uri
  architectures = [var.architecture]
  memory_size   = var.memory_mb
  timeout       = var.timeout_s
  publish       = var.publish
  kms_key_arn   = var.kms_key_arn

  reserved_concurrent_executions = var.reserved_concurrency

  image_config {
    command = [var.handler]
  }

  ephemeral_storage {
    size = var.ephemeral_storage_mb
  }

  environment {
    variables = var.environment
  }

  tracing_config {
    mode = "Active"
  }

  logging_config {
    log_format            = "JSON"
    log_group             = var.log_group_name
    application_log_level = "INFO"
    system_log_level      = "WARN"
  }

  dynamic "vpc_config" {
    for_each = local.in_vpc ? [1] : []
    content {
      subnet_ids         = var.subnet_ids
      security_group_ids = var.security_group_ids
    }
  }

  tags = var.tags

  depends_on = [aws_iam_role_policy.this]
}
