variable "env" {
  type = string
}

variable "image_uri" {
  type = string
}

variable "dispatcher_image_uri" {
  description = "Optional slim image for the Dispatcher (spec 4.3 latency note). Empty = the shared image."
  type        = string
  default     = ""
}

variable "kms_key_arn" {
  type = string
}

variable "log_groups" {
  description = "Short function name => {name, arn} from the data module."
  type        = map(object({ name = string, arn = string }))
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

variable "webhook_secret_arn" {
  type = string
}

variable "broker_function_name" {
  type = string
}

variable "state_machine_arn" {
  type = string
}

variable "appconfig_profile_resource_arn" {
  description = "ARN pattern covering the AppConfig application/environment/profile the dispatcher reads."
  type        = string
}

variable "learner_function_arn" {
  type = string
}

variable "index_function_arn" {
  type = string
}

variable "purge_function_arn" {
  type = string
}

variable "ingress_reserved_concurrency" {
  type    = number
  default = 20
}

variable "dispatcher_provisioned_concurrency" {
  description = "Spec 4.3: 1. Set 0 in accounts that cannot provision concurrency."
  type        = number
  default     = 1
}

variable "dispatcher_timeout_s" {
  type    = number
  default = 30
}

variable "events_timeout_s" {
  type    = number
  default = 120
}

variable "api_rate_limit" {
  description = "Steady-state requests per second on POST /webhook."
  type        = number
  default     = 50
}

variable "api_burst_limit" {
  type    = number
  default = 100
}

variable "tags" {
  type    = map(string)
  default = {}
}
