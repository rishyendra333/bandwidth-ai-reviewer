# GitHub credentials (spec 4.1, 4.2, 10).
#
# - The App private key lives in KMS as an imported (EXTERNAL) RSA_2048 SIGN_VERIFY key. Terraform creates the key
#   shell only; an admin imports the key material once (infra/README.md). Terraform never sees the key.
# - Only the token broker role may call kms:Sign on it (explicit deny for everyone else).
# - The broker has one alias per caller. Each alias's resource policy allows only that caller's role, and the broker
#   derives the token scope from the alias it was invoked through (context.invoked_function_arn), never the request.
# - The webhook secret is a Secrets Manager container with no value in Terraform state.

data "aws_caller_identity" "current" {}
data "aws_partition" "current" {}

locals {
  account_id = data.aws_caller_identity.current.account_id
  partition  = data.aws_partition.current.partition
  prefix     = "bwr-${var.env}"
  root_arn   = "arn:${local.partition}:iam::${local.account_id}:root"
}

# ---------------------------------------------------------------------------------------------------------------
# Token broker function (outside the VPC; talks to GitHub)
# ---------------------------------------------------------------------------------------------------------------

module "broker" {
  source = "../function"

  function_name  = var.broker_function_name
  description    = "Mints repo-scoped GitHub installation tokens; scope comes from the invoked alias"
  handler        = "bwr.aws.handlers.token_broker.handler"
  image_uri      = var.image_uri
  memory_mb      = 512
  timeout_s      = 15
  publish        = true
  kms_key_arn    = var.kms_key_arn
  log_group_name = var.log_group.name
  log_group_arn  = var.log_group.arn
  account_id     = local.account_id
  environment = merge(var.common_environment, {
    BWR_APP_ID     = var.app_id
    BWR_APP_KEY_ID = aws_kms_external_key.app.id
  })
  policy_json = data.aws_iam_policy_document.broker.json
  tags        = var.tags
}

data "aws_iam_policy_document" "broker" {
  statement {
    sid       = "SignWithAppKey"
    actions   = ["kms:Sign", "kms:DescribeKey", "kms:GetPublicKey"]
    resources = [aws_kms_external_key.app.arn]
  }
}

resource "aws_lambda_alias" "caller" {
  for_each         = var.callers
  name             = each.key
  description      = "Token broker entry point for ${each.key}; scope fixed by this alias"
  function_name    = module.broker.function_name
  function_version = module.broker.version
}

locals {
  # (alias, role) pairs. A permission names one principal, so an alias with two callers (progress: the Progress
  # and Finalizer functions) gets two statements.
  caller_grants = merge([
    for alias, roles in var.callers : { for i, role in roles : "${alias}-${i}" => { alias = alias, role = role } }
  ]...)
}

resource "aws_lambda_permission" "caller" {
  for_each      = local.caller_grants
  statement_id  = "AllowCaller-${each.key}"
  action        = "lambda:InvokeFunction"
  function_name = module.broker.function_name
  qualifier     = aws_lambda_alias.caller[each.value.alias].name
  principal     = each.value.role
}

# ---------------------------------------------------------------------------------------------------------------
# GitHub App private key: imported, sign-only
# ---------------------------------------------------------------------------------------------------------------

data "aws_iam_policy_document" "app_key" {
  #checkov:skip=CKV_AWS_111:Key policy: "*" means this key; administration excludes kms:Sign, which is denied to everyone but the broker
  #checkov:skip=CKV_AWS_356:Key policy: resource "*" is the only valid value in a KMS key policy (it means this key)
  #checkov:skip=CKV_AWS_109:Key policy: key administration by the account root is required to manage the key; it cannot sign
  # Administer the key, but not use it. kms:* is deliberately not granted, so IAM policies in this account cannot
  # grant kms:Sign to anything except the broker.
  statement {
    sid = "KeyAdministration"
    actions = [
      "kms:Describe*",
      "kms:Get*",
      "kms:List*",
      "kms:Create*",
      "kms:Put*",
      "kms:Update*",
      "kms:Revoke*",
      "kms:Disable*",
      "kms:Enable*",
      "kms:TagResource",
      "kms:UntagResource",
      "kms:ScheduleKeyDeletion",
      "kms:CancelKeyDeletion",
    ]
    resources = ["*"]
    principals {
      type        = "AWS"
      identifiers = [local.root_arn]
    }
  }

  statement {
    sid       = "ImportKeyMaterial"
    actions   = ["kms:GetParametersForImport", "kms:ImportKeyMaterial", "kms:DeleteImportedKeyMaterial"]
    resources = ["*"]
    principals {
      type        = "AWS"
      identifiers = length(var.key_admin_role_arns) > 0 ? var.key_admin_role_arns : [local.root_arn]
    }
  }

  statement {
    sid       = "BrokerSigns"
    actions   = ["kms:Sign", "kms:DescribeKey", "kms:GetPublicKey"]
    resources = ["*"]
    principals {
      type        = "AWS"
      identifiers = [module.broker.role_arn]
    }
  }

  statement {
    sid       = "OnlyTheBrokerSigns"
    effect    = "Deny"
    actions   = ["kms:Sign"]
    resources = ["*"]
    principals {
      type        = "AWS"
      identifiers = ["*"]
    }
    condition {
      test     = "ArnNotEquals"
      variable = "aws:PrincipalArn"
      values   = [module.broker.role_arn]
    }
  }
}

resource "aws_kms_external_key" "app" {
  description             = "${local.prefix} GitHub App private key (imported, sign-only)"
  key_spec                = "RSA_2048"
  key_usage               = "SIGN_VERIFY"
  deletion_window_in_days = 30
  policy                  = data.aws_iam_policy_document.app_key.json
  tags                    = var.tags
  # key_material_base64 is never set: the admin imports the material out of band (infra/README.md), so the key
  # never appears in Terraform state or plans.
}

resource "aws_kms_alias" "app" {
  name          = "alias/${local.prefix}-github-app"
  target_key_id = aws_kms_external_key.app.id
}

# ---------------------------------------------------------------------------------------------------------------
# Webhook secret container (value set by an admin: {"current": "...", "previous": "..."})
# ---------------------------------------------------------------------------------------------------------------

resource "aws_secretsmanager_secret" "webhook" {
  #checkov:skip=CKV2_AWS_57:The webhook secret is rotated by hand in GitHub and Secrets Manager together (two values during rotation, RUNBOOK); a rotation Lambda cannot change GitHub's copy
  name                    = "${local.prefix}/github/webhook-secret"
  description             = "GitHub webhook secret: JSON {\"current\": \"...\", \"previous\": \"...\"}. Set by an admin; never in Terraform."
  kms_key_id              = var.kms_key_arn
  recovery_window_in_days = var.env == "prod" ? 30 : 7
  tags                    = var.tags
}
