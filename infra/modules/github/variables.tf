variable "env" {
  type = string
}

variable "broker_function_name" {
  description = "Known up front so callers can reference <name>:<alias> without a dependency cycle."
  type        = string
}

variable "image_uri" {
  type = string
}

variable "app_id" {
  description = "GitHub App ID (not a secret)."
  type        = string
}

variable "callers" {
  description = "Broker alias name => the IAM role ARNs allowed to invoke it (dispatcher, events, fetch, progress, post, learner)."
  type        = map(list(string))

  validation {
    condition     = alltrue([for k in keys(var.callers) : contains(["dispatcher", "events", "fetch", "progress", "post", "learner"], k)])
    error_message = "Broker aliases are fixed by spec 4.2: dispatcher, events, fetch, progress, post, learner."
  }
}

variable "key_admin_role_arns" {
  description = "Roles allowed to import App key material. Empty = the account root (break-glass)."
  type        = list(string)
  default     = []
}

variable "kms_key_arn" {
  description = "Data key (Lambda env vars, secret encryption)."
  type        = string
}

variable "log_group" {
  type = object({ name = string, arn = string })
}

variable "common_environment" {
  type    = map(string)
  default = {}
}

variable "tags" {
  type    = map(string)
  default = {}
}
