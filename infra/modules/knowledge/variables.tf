variable "env" {
  type = string
}

variable "image_uri" {
  type = string
}

variable "kms_key_arn" {
  type = string
}

variable "log_groups" {
  type = map(object({ name = string, arn = string }))
}

variable "common_environment" {
  type    = map(string)
  default = {}
}

variable "table_arn" {
  type = string
}

variable "runs_bucket" {
  type = string
}

variable "runs_bucket_arn" {
  type = string
}

variable "knowledge_bucket" {
  type = string
}

variable "knowledge_bucket_arn" {
  type = string
}

variable "prompts_bucket" {
  type = string
}

variable "bucket_arns" {
  description = "Every data bucket (purge deletes all versions of a repo's objects)."
  type        = list(string)
}

variable "broker_function_name" {
  type = string
}

variable "subnet_ids" {
  type = list(string)
}

variable "security_group_ids" {
  type = list(string)
}

variable "model_sonnet" {
  type = string
}

variable "model_haiku" {
  type = string
}

variable "bedrock_inference_profile_arns" {
  type = list(string)
}

variable "bedrock_foundation_model_arns" {
  type = list(string)
}

variable "learner_schedule" {
  type    = string
  default = "cron(0 6 ? * MON *)"
}

variable "cleanup_schedule" {
  type    = string
  default = "cron(0 3 * * ? *)"
}

variable "purge_schedule" {
  type    = string
  default = "cron(30 3 * * ? *)"
}

variable "tags" {
  type    = map(string)
  default = {}
}
