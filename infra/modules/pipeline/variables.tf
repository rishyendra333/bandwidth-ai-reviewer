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

variable "prompts_bucket_arn" {
  type = string
}

variable "broker_function_name" {
  type = string
}

variable "appconfig_profile_resource_arn" {
  type = string
}

variable "subnet_ids" {
  description = "Private subnets for Prepare and Aggregate."
  type        = list(string)
}

variable "security_group_ids" {
  type = list(string)
}

variable "agent_functions_json" {
  description = "BWR_AGENT_FUNCTIONS for Prepare: JSON {\"<agent>\": live alias ARN, \"<agent>:shadow\": shadow alias ARN}."
  type        = string
}

variable "agent_alias_arns" {
  description = "Every agent alias ARN (live and shadow) the state machine may invoke from the Map."
  type        = list(string)
}

variable "max_concurrency" {
  description = "Map MaxConcurrency (spec sizing: 5 agents)."
  type        = number
  default     = 5
}

variable "agent_task_timeout_s" {
  description = "Map Agent task TimeoutSeconds: the agent's 300 s budget plus headroom for cold start and upload."
  type        = number
  default     = 330
}

variable "execution_timeout_s" {
  type    = number
  default = 1800
}

variable "fetch_timeout_s" {
  type    = number
  default = 120
}

variable "prepare_timeout_s" {
  type    = number
  default = 180
}

variable "progress_timeout_s" {
  type    = number
  default = 30
}

variable "aggregate_timeout_s" {
  type    = number
  default = 60
}

variable "post_timeout_s" {
  type    = number
  default = 60
}

variable "tags" {
  type    = map(string)
  default = {}
}
