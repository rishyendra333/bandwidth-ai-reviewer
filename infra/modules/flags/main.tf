# Runtime flags (spec 4.1 "Runtime flags", 5.2, 12 "Kill switches"): AppConfig application, environment and a
# freeform JSON configuration profile validated by infra/schemas/flags.schema.json.
#
# Terraform creates the containers and the *initial* flag document only. Both the hosted configuration version and
# its deployment ignore every later change, so `terraform apply` never reverts a kill switch someone flipped in the
# console or with `aws appconfig create-hosted-configuration-version`.

data "aws_caller_identity" "current" {}
data "aws_region" "current" {}
data "aws_partition" "current" {}

locals {
  prefix = "bwr-${var.env}"
}

resource "aws_appconfig_application" "this" {
  name        = local.prefix
  description = "Bandwidth Reviewer runtime flags (${var.env})"
  tags        = var.tags
}

resource "aws_appconfig_environment" "this" {
  application_id = aws_appconfig_application.this.id
  name           = var.env
  description    = "Bandwidth Reviewer ${var.env}"

  dynamic "monitor" {
    for_each = var.rollback_alarm_arn == "" ? [] : [1]
    content {
      alarm_arn      = var.rollback_alarm_arn
      alarm_role_arn = var.rollback_alarm_role_arn
    }
  }

  tags = var.tags
}

resource "aws_appconfig_configuration_profile" "flags" {
  application_id = aws_appconfig_application.this.id
  name           = "flags"
  description    = "Kill switches, paused orgs/agents, default agent set, shadow agents, quotas"
  location_uri   = "hosted"
  type           = "AWS.Freeform"

  validator {
    type    = "JSON_SCHEMA"
    content = file(var.schema_file)
  }

  tags = var.tags
}

resource "aws_appconfig_hosted_configuration_version" "initial" {
  application_id           = aws_appconfig_application.this.id
  configuration_profile_id = aws_appconfig_configuration_profile.flags.configuration_profile_id
  description              = "Initial flags from Terraform; later versions are created by operators"
  content_type             = "application/json"
  content                  = file(coalesce(var.initial_flags_file, "${path.module}/flags.default.json"))

  lifecycle {
    ignore_changes = all
  }
}

resource "aws_appconfig_deployment_strategy" "immediate" {
  name                           = "${local.prefix}-immediate"
  description                    = "Flags take effect in seconds (kill switches)"
  deployment_duration_in_minutes = 0
  final_bake_time_in_minutes     = 0
  growth_factor                  = 100
  growth_type                    = "LINEAR"
  replicate_to                   = "NONE"
  tags                           = var.tags
}

resource "aws_appconfig_deployment" "initial" {
  application_id           = aws_appconfig_application.this.id
  environment_id           = aws_appconfig_environment.this.environment_id
  configuration_profile_id = aws_appconfig_configuration_profile.flags.configuration_profile_id
  configuration_version    = aws_appconfig_hosted_configuration_version.initial.version_number
  deployment_strategy_id   = aws_appconfig_deployment_strategy.immediate.id
  description              = "Initial flag deployment"
  tags                     = var.tags

  lifecycle {
    ignore_changes = all
  }
}
