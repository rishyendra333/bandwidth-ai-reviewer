# Bandwidth Reviewer: one environment. infra/envs/dev and infra/envs/prod hold the same main.tf; they differ only in
# backend.tf and terraform.tfvars. Keep the two files identical (CI diffs them).

terraform {
  required_version = ">= 1.11"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.0"
    }
  }
}

provider "aws" {
  region = var.region

  default_tags {
    tags = {
      "bwr:env"     = var.env
      "bwr:app"     = "bandwidth-reviewer"
      "bwr:managed" = "terraform"
    }
  }
}

data "aws_caller_identity" "current" {}
data "aws_partition" "current" {}

locals {
  prefix = "bwr-${var.env}"

  # One module instance per agents/*/manifest.yaml, keyed by the manifest's name (not the folder).
  agents_dir = "${path.root}/../../../agents"
  agents = { for f in fileset(local.agents_dir, "*/manifest.yaml") :
    yamldecode(file("${local.agents_dir}/${f}")).name => yamldecode(file("${local.agents_dir}/${f}"))
  }

  platform_functions = [
    "ingress", "dispatcher", "events", "token-broker",
    "fetch", "prepare", "progress", "aggregate", "post", "finalizer",
    "index", "learner", "purge",
  ]
  function_names = concat(local.platform_functions, [for a in keys(local.agents) : "agent-${a}"])

  broker_function_name = "${local.prefix}-token-broker"

  common_environment = {
    BWR_ENV                            = var.env
    BWR_TABLE                          = module.data.table_name
    BWR_AGENTS_DIR                     = "/var/task/agents"
    BWR_GITHUB_API                     = var.github_api_url
    BWR_TRIGGER                        = var.trigger
    BWR_ALLOWED_INSTALLATIONS          = join(",", var.allowed_installations)
    BWR_APPCONFIG_APPLICATION          = module.flags.application_name
    BWR_APPCONFIG_ENVIRONMENT          = module.flags.environment_name
    BWR_APPCONFIG_PROFILE              = module.flags.profile_name
    AWS_S3_US_EAST_1_REGIONAL_ENDPOINT = "regional" # presigned URLs use s3.<region>.amazonaws.com (DNS Firewall allowlist)
    POWERTOOLS_SERVICE_NAME            = "bandwidth-reviewer"
    POWERTOOLS_METRICS_NAMESPACE       = "BWR"
    # X-Ray must never capture responses that carry installation tokens (spec 4.1 "Observability").
    POWERTOOLS_TRACER_CAPTURE_RESPONSE = "false"
  }

  agent_functions = merge(
    { for k, m in module.agent : k => m.live_alias_arn },
    { for k, m in module.agent : "${k}:shadow" => m.shadow_alias_arn },
  )
}

module "data" {
  source = "../../modules/data"

  env                     = var.env
  function_names          = local.function_names
  prompt_reader_role_arns = var.prompt_reader_role_arns
}

module "network" {
  source = "../../modules/network"

  env         = var.env
  cidr_block  = var.vpc_cidr
  bucket_arns = module.data.bucket_arns
  table_arn   = module.data.table_arn
  kms_key_arn = module.data.kms_key_arn
}

module "flags" {
  source = "../../modules/flags"

  env                = var.env
  schema_file        = "${path.root}/../../schemas/flags.schema.json"
  initial_flags_file = var.initial_flags_file
}

module "observability" {
  source = "../../modules/observability"

  env                     = var.env
  account_id              = data.aws_caller_identity.current.account_id
  kms_key_arn             = module.data.kms_key_arn
  alarm_emails            = var.alarm_emails
  dlq_names               = concat(values(module.ingress.dlq_names), [module.pipeline.finalizer_dlq_name, module.knowledge.async_dlq_name])
  state_machine_arn       = module.pipeline.state_machine_arn
  finalizer_function_name = module.pipeline.function_names["finalizer"]
  step_function_names     = [for k in ["fetch", "prepare", "aggregate", "post"] : module.pipeline.function_names[k]]
  agent_names             = keys(local.agents)
  monthly_budget_usd      = var.monthly_budget_usd
  create_budget           = var.create_budget
}

module "agent" {
  source   = "../../modules/agent"
  for_each = local.agents # keyed by agent name ("blast-radius"), not folder

  env                            = var.env
  manifest                       = each.value
  image_uri                      = lookup(var.agent_images, each.key, var.image_uri) # each agent pinned to its own digest
  live_version                   = lookup(var.agent_live_versions, each.key, null)
  reserved_concurrency           = lookup(var.agent_reserved_concurrency, each.key, -1)
  bedrock_inference_profile_arns = var.bedrock_inference_profile_arns
  bedrock_foundation_model_arns  = var.bedrock_foundation_model_arns
  model_sonnet                   = var.model_sonnet
  model_haiku                    = var.model_haiku
  appconfig_profile_resource_arn = module.flags.read_resource_arn
  subnet_ids                     = module.network.private_subnet_ids
  security_group_ids             = [module.network.lambda_security_group_id]
  kms_key_arn                    = module.data.kms_key_arn
  log_group                      = module.data.log_groups["agent-${each.key}"]
  common_environment             = local.common_environment
  alarm_topic_arns               = [module.observability.alarm_topic_arn]
}

module "pipeline" {
  source = "../../modules/pipeline"

  env                            = var.env
  image_uri                      = var.image_uri
  kms_key_arn                    = module.data.kms_key_arn
  log_groups                     = module.data.log_groups
  common_environment             = local.common_environment
  table_arn                      = module.data.table_arn
  runs_bucket                    = module.data.runs_bucket
  runs_bucket_arn                = module.data.runs_bucket_arn
  knowledge_bucket               = module.data.knowledge_bucket
  knowledge_bucket_arn           = module.data.knowledge_bucket_arn
  prompts_bucket                 = module.data.prompts_bucket
  prompts_bucket_arn             = module.data.prompts_bucket_arn
  broker_function_name           = local.broker_function_name
  appconfig_profile_resource_arn = module.flags.read_resource_arn
  subnet_ids                     = module.network.private_subnet_ids
  security_group_ids             = [module.network.lambda_security_group_id]
  agent_functions_json           = jsonencode(local.agent_functions)
  agent_alias_arns               = values(local.agent_functions)
  max_concurrency                = var.max_agent_concurrency
}

module "knowledge" {
  source = "../../modules/knowledge"

  env                            = var.env
  image_uri                      = var.image_uri
  kms_key_arn                    = module.data.kms_key_arn
  log_groups                     = module.data.log_groups
  common_environment             = local.common_environment
  table_arn                      = module.data.table_arn
  runs_bucket                    = module.data.runs_bucket
  runs_bucket_arn                = module.data.runs_bucket_arn
  knowledge_bucket               = module.data.knowledge_bucket
  knowledge_bucket_arn           = module.data.knowledge_bucket_arn
  prompts_bucket                 = module.data.prompts_bucket
  bucket_arns                    = module.data.bucket_arns
  broker_function_name           = local.broker_function_name
  subnet_ids                     = module.network.private_subnet_ids
  security_group_ids             = [module.network.lambda_security_group_id]
  model_sonnet                   = var.model_sonnet
  model_haiku                    = var.model_haiku
  bedrock_inference_profile_arns = var.bedrock_inference_profile_arns
  bedrock_foundation_model_arns  = var.bedrock_foundation_model_arns
}

module "ingress" {
  source = "../../modules/ingress"

  env                                = var.env
  image_uri                          = var.image_uri
  dispatcher_image_uri               = var.dispatcher_image_uri
  kms_key_arn                        = module.data.kms_key_arn
  log_groups                         = module.data.log_groups
  common_environment                 = local.common_environment
  table_arn                          = module.data.table_arn
  runs_bucket                        = module.data.runs_bucket
  runs_bucket_arn                    = module.data.runs_bucket_arn
  webhook_secret_arn                 = module.github.webhook_secret_arn
  broker_function_name               = local.broker_function_name
  state_machine_arn                  = module.pipeline.state_machine_arn
  appconfig_profile_resource_arn     = module.flags.read_resource_arn
  learner_function_arn               = module.knowledge.function_arns["learner"]
  index_function_arn                 = module.knowledge.function_arns["index"]
  purge_function_arn                 = module.knowledge.function_arns["purge"]
  ingress_reserved_concurrency       = var.ingress_reserved_concurrency
  dispatcher_provisioned_concurrency = var.dispatcher_provisioned_concurrency
  api_rate_limit                     = var.api_rate_limit
  api_burst_limit                    = var.api_burst_limit
}

module "github" {
  source = "../../modules/github"

  env                  = var.env
  broker_function_name = local.broker_function_name
  image_uri            = var.image_uri
  app_id               = var.github_app_id
  key_admin_role_arns  = var.key_admin_role_arns
  kms_key_arn          = module.data.kms_key_arn
  log_group            = module.data.log_groups["token-broker"]
  common_environment   = local.common_environment

  # Spec 4.2: one alias per caller; each alias's resource policy allows only the roles listed here. The Finalizer
  # uses the `progress` alias (docs/pipeline-contract.md).
  callers = {
    dispatcher = [module.ingress.role_arns["dispatcher"]]
    events     = [module.ingress.role_arns["events"]]
    fetch      = [module.pipeline.role_arns["fetch"]]
    progress   = [module.pipeline.role_arns["progress"], module.pipeline.role_arns["finalizer"]]
    post       = [module.pipeline.role_arns["post"]]
    learner    = [module.knowledge.role_arns["learner"]]
  }
}
