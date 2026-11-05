# Data stores (spec 4.1, 4.4, 10): the customer KMS key, S3 buckets for run data, knowledge and prompt logs,
# the DynamoDB single table, the ECR repository and one log group per function.

data "aws_caller_identity" "current" {}
data "aws_region" "current" {}
data "aws_partition" "current" {}

locals {
  account_id = data.aws_caller_identity.current.account_id
  region     = data.aws_region.current.region
  partition  = data.aws_partition.current.partition
  prefix     = "bwr-${var.env}"

  buckets = {
    runs      = "${local.prefix}-runs-${local.account_id}"
    knowledge = "${local.prefix}-knowledge-${local.account_id}"
    prompts   = "${local.prefix}-prompts-${local.account_id}"
  }

  break_glass_role_arns = concat(
    ["arn:${local.partition}:iam::${local.account_id}:role/${local.prefix}-break-glass"],
    var.prompt_reader_role_arns,
  )
}

# ---------------------------------------------------------------------------------------------------------------
# KMS: one customer key for data at rest (S3, DynamoDB, SQS, SNS, Logs, Secrets Manager, Lambda env, Step Functions).
# The GitHub App signing key is separate (github module).
# ---------------------------------------------------------------------------------------------------------------

data "aws_iam_policy_document" "data_key" {
  #checkov:skip=CKV_AWS_111:Key policy: "*" means this key; the account-root statement is the standard KMS default that delegates to IAM
  #checkov:skip=CKV_AWS_356:Key policy: resource "*" is the only valid value in a KMS key policy (it means this key)
  #checkov:skip=CKV_AWS_109:Key policy: the account-root statement is the standard KMS default that delegates to IAM
  statement {
    sid       = "AccountAdmin"
    actions   = ["kms:*"]
    resources = ["*"]
    principals {
      type        = "AWS"
      identifiers = ["arn:${local.partition}:iam::${local.account_id}:root"]
    }
  }

  statement {
    sid       = "CloudWatchLogs"
    actions   = ["kms:Encrypt*", "kms:Decrypt*", "kms:ReEncrypt*", "kms:GenerateDataKey*", "kms:Describe*"]
    resources = ["*"]
    principals {
      type        = "Service"
      identifiers = ["logs.${local.region}.amazonaws.com"]
    }
    condition {
      test     = "ArnLike"
      variable = "kms:EncryptionContext:aws:logs:arn"
      values   = ["arn:${local.partition}:logs:${local.region}:${local.account_id}:log-group:*"]
    }
  }

  statement {
    sid       = "AlarmsAndBudgetsToEncryptedSns"
    actions   = ["kms:Decrypt", "kms:GenerateDataKey*"]
    resources = ["*"]
    principals {
      type        = "Service"
      identifiers = ["cloudwatch.amazonaws.com", "budgets.amazonaws.com", "events.amazonaws.com", "scheduler.amazonaws.com"]
    }
    condition {
      test     = "StringEquals"
      variable = "aws:SourceAccount"
      values   = [local.account_id]
    }
  }
}

resource "aws_kms_key" "data" {
  description             = "${local.prefix} data at rest"
  enable_key_rotation     = true
  deletion_window_in_days = 30
  policy                  = data.aws_iam_policy_document.data_key.json
  tags                    = var.tags
}

resource "aws_kms_alias" "data" {
  name          = "alias/${local.prefix}-data"
  target_key_id = aws_kms_key.data.key_id
}

# ---------------------------------------------------------------------------------------------------------------
# S3
# ---------------------------------------------------------------------------------------------------------------

resource "aws_s3_bucket" "this" {
  #checkov:skip=CKV_AWS_18:Server access logging is replaced by CloudTrail data events (organization trail); an access-log bucket would itself hold object keys that name repos
  #checkov:skip=CKV_AWS_144:Cross-region replication would copy customer code out of the Region; data is short-lived (7-30 days) and rebuildable
  #checkov:skip=CKV2_AWS_62:No event notifications are needed; the pipeline is orchestrated by Step Functions
  #checkov:skip=CKV2_AWS_6:False positive with for_each: every bucket gets aws_s3_bucket_public_access_block.this[each.key]
  #checkov:skip=CKV2_AWS_61:False positive with for_each: runs uses aws_s3_bucket_lifecycle_configuration.runs, the others .short[each.key]
  #checkov:skip=CKV_AWS_145:False positive with for_each: every bucket gets SSE-KMS with the customer key in aws_s3_bucket_server_side_encryption_configuration.this
  #checkov:skip=CKV_AWS_21:False positive with for_each: every bucket gets aws_s3_bucket_versioning.this[each.key]
  for_each      = local.buckets
  bucket        = each.value
  force_destroy = var.env != "prod"
  tags          = merge(var.tags, { "bwr:store" = each.key })
}

resource "aws_s3_bucket_ownership_controls" "this" {
  for_each = aws_s3_bucket.this
  bucket   = each.value.id
  rule {
    object_ownership = "BucketOwnerEnforced"
  }
}

resource "aws_s3_bucket_public_access_block" "this" {
  for_each                = aws_s3_bucket.this
  bucket                  = each.value.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_versioning" "this" {
  for_each = aws_s3_bucket.this
  bucket   = each.value.id
  versioning_configuration {
    status = "Enabled"
  }
}

resource "aws_s3_bucket_server_side_encryption_configuration" "this" {
  for_each = aws_s3_bucket.this
  bucket   = each.value.id
  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm     = "aws:kms"
      kms_master_key_id = aws_kms_key.data.arn
    }
    bucket_key_enabled = true
  }
}

# Lifecycle (spec 4.4 and 10). S3 applies the shortest expiration when rules overlap, so the tag rule shortens
# run bundles (which hold code) to 7 days inside the 30-day runs/ prefix.
resource "aws_s3_bucket_lifecycle_configuration" "runs" {
  bucket = aws_s3_bucket.this["runs"].id

  rule {
    id     = "raw-trees-7d"
    status = "Enabled"
    filter {
      prefix = "raw/"
    }
    expiration {
      days = 7
    }
  }

  rule {
    id     = "trees-7d"
    status = "Enabled"
    filter {
      prefix = "trees/"
    }
    expiration {
      days = 7
    }
  }

  rule {
    id     = "bundles-7d"
    status = "Enabled"
    filter {
      and {
        prefix = "runs/"
        tags   = { "bwr-retention" = "7d" }
      }
    }
    expiration {
      days = 7
    }
  }

  rule {
    id     = "agent-outputs-reviews-30d"
    status = "Enabled"
    filter {
      prefix = "runs/"
    }
    expiration {
      days = 30
    }
  }

  rule {
    id     = "noncurrent-and-uploads"
    status = "Enabled"
    filter {}
    noncurrent_version_expiration {
      noncurrent_days = 1
    }
    abort_incomplete_multipart_upload {
      days_after_initiation = 1
    }
    expiration {
      expired_object_delete_marker = true
    }
  }

  depends_on = [aws_s3_bucket_versioning.this]
}

resource "aws_s3_bucket_lifecycle_configuration" "short" {
  for_each = { for k, v in aws_s3_bucket.this : k => v if k != "runs" }
  bucket   = each.value.id

  rule {
    id     = "expire-30d"
    status = "Enabled"
    filter {}
    expiration {
      days = 30
    }
    noncurrent_version_expiration {
      noncurrent_days = 1
    }
    abort_incomplete_multipart_upload {
      days_after_initiation = 1
    }
  }

  depends_on = [aws_s3_bucket_versioning.this]
}

data "aws_iam_policy_document" "bucket" {
  for_each = aws_s3_bucket.this

  statement {
    sid     = "DenyInsecureTransport"
    effect  = "Deny"
    actions = ["s3:*"]
    resources = [
      each.value.arn,
      "${each.value.arn}/*",
    ]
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

  statement {
    sid       = "DenyOtherAccounts"
    effect    = "Deny"
    actions   = ["s3:*"]
    resources = [each.value.arn, "${each.value.arn}/*"]
    principals {
      type        = "*"
      identifiers = ["*"]
    }
    condition {
      test     = "StringNotEquals"
      variable = "aws:PrincipalAccount"
      values   = [local.account_id]
    }
  }

  # Prompt logs are break-glass only (spec 10, "Operator access"). Prepare signs PUT URLs; nobody else reads.
  dynamic "statement" {
    for_each = each.key == "prompts" ? [1] : []
    content {
      sid       = "BreakGlassReadOnly"
      effect    = "Deny"
      actions   = ["s3:GetObject", "s3:GetObjectVersion"]
      resources = ["${each.value.arn}/*"]
      principals {
        type        = "*"
        identifiers = ["*"]
      }
      condition {
        test     = "ArnNotLike"
        variable = "aws:PrincipalArn"
        values   = local.break_glass_role_arns
      }
    }
  }
}

resource "aws_s3_bucket_policy" "this" {
  for_each = aws_s3_bucket.this
  bucket   = each.value.id
  policy   = data.aws_iam_policy_document.bucket[each.key].json

  depends_on = [aws_s3_bucket_public_access_block.this]
}

# ---------------------------------------------------------------------------------------------------------------
# DynamoDB single table (docs/pipeline-contract.md: pk / sk, TTL attribute ttl)
# ---------------------------------------------------------------------------------------------------------------

resource "aws_dynamodb_table" "this" {
  name                        = "${local.prefix}-state"
  billing_mode                = "PAY_PER_REQUEST"
  hash_key                    = "pk"
  range_key                   = "sk"
  deletion_protection_enabled = var.env == "prod"

  attribute {
    name = "pk"
    type = "S"
  }

  attribute {
    name = "sk"
    type = "S"
  }

  ttl {
    attribute_name = "ttl"
    enabled        = true
  }

  point_in_time_recovery {
    enabled = true
  }

  server_side_encryption {
    enabled     = true
    kms_key_arn = aws_kms_key.data.arn
  }

  tags = var.tags
}

# ---------------------------------------------------------------------------------------------------------------
# ECR: one repository per environment; immutable tags, scan on push (spec 4.1 "Images")
# ---------------------------------------------------------------------------------------------------------------

resource "aws_ecr_repository" "images" {
  name                 = local.prefix
  image_tag_mutability = "IMMUTABLE"

  image_scanning_configuration {
    scan_on_push = true
  }

  encryption_configuration {
    encryption_type = "KMS"
    kms_key         = aws_kms_key.data.arn
  }

  tags = var.tags
}

resource "aws_ecr_lifecycle_policy" "images" {
  repository = aws_ecr_repository.images.name
  policy = jsonencode({
    rules = [{
      rulePriority = 1
      description  = "Expire untagged images after 14 days (tagged agent/platform releases are kept for rollback)"
      selection = {
        tagStatus   = "untagged"
        countType   = "sinceImagePushed"
        countUnit   = "days"
        countNumber = 14
      }
      action = { type = "expire" }
    }]
  })
}

# ---------------------------------------------------------------------------------------------------------------
# Log groups: one per function, 30-day retention, KMS (spec 4.1 "Observability", spec 10 data stores)
# ---------------------------------------------------------------------------------------------------------------

resource "aws_cloudwatch_log_group" "functions" {
  #checkov:skip=CKV_AWS_338:Spec 10 fixes CloudWatch Logs retention at 30 days (logs hold no code; shorter is the privacy goal)
  for_each          = toset(var.function_names)
  name              = "/aws/lambda/${local.prefix}-${each.value}"
  retention_in_days = 30
  kms_key_id        = aws_kms_key.data.arn
  tags              = var.tags
}
