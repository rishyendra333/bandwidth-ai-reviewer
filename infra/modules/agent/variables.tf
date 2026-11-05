variable "env" {
  type = string
}

variable "manifest" {
  description = "yamldecode(agents/<name>/manifest.yaml). Uses name, version, summary, memory_mb, timeout_s."
  type        = any

  validation {
    condition     = can(regex("^[a-z][a-z0-9-]{1,30}$", var.manifest.name))
    error_message = "manifest.name must match ^[a-z][a-z0-9-]{1,30}$ (bwr.models.AgentManifest)."
  }

  validation {
    condition     = try(var.manifest.memory_mb, 1024) >= 128 && try(var.manifest.memory_mb, 1024) <= 10240
    error_message = "manifest.memory_mb must be between 128 and 10240."
  }

  validation {
    condition     = try(var.manifest.timeout_s, 300) >= 1 && try(var.manifest.timeout_s, 300) <= 900
    error_message = "manifest.timeout_s must be between 1 and 900."
  }
}

variable "image_uri" {
  description = "This agent's image, pinned by digest (agent_images[name] or the default image)."
  type        = string
}

variable "live_version" {
  description = "Published version the live alias points at. null = the newest version (same as shadow)."
  type        = string
  default     = null
}

variable "reserved_concurrency" {
  description = "Per-agent concurrency cap (spec 10, budget exhaustion). -1 = unreserved."
  type        = number
  default     = -1
}

variable "bedrock_inference_profile_arns" {
  description = "Inference profile ARNs this agent may invoke (e.g. arn:aws:bedrock:us-east-1:<acct>:inference-profile/us.anthropic...)."
  type        = list(string)
}

variable "bedrock_foundation_model_arns" {
  description = "Foundation-model ARNs in every Region the profiles route to (arn:aws:bedrock:<region>::foundation-model/<id>)."
  type        = list(string)
}

variable "model_sonnet" {
  type = string
}

variable "model_haiku" {
  type = string
}

variable "appconfig_profile_resource_arn" {
  type    = string
  default = ""
}

variable "subnet_ids" {
  type = list(string)
}

variable "security_group_ids" {
  type = list(string)
}

variable "kms_key_arn" {
  type = string
}

variable "log_group" {
  type = object({ name = string, arn = string })
}

variable "common_environment" {
  type    = map(string)
  default = {}
}

variable "alarm_topic_arns" {
  type    = list(string)
  default = []
}

variable "error_rate_threshold_pct" {
  type    = number
  default = 10
}

variable "tags" {
  type    = map(string)
  default = {}
}
