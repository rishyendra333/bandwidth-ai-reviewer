variable "env" {
  description = "dev or prod"
  type        = string

  validation {
    condition     = contains(["dev", "prod"], var.env)
    error_message = "env must be dev or prod."
  }
}

variable "region" {
  type = string
}

variable "image_uri" {
  description = "Default image for every function, pinned by digest: <account>.dkr.ecr.<region>.amazonaws.com/bwr-<env>@sha256:<digest>. deploy.yml passes it."
  type        = string

  validation {
    condition     = can(regex("@sha256:[0-9a-f]{64}$", var.image_uri))
    error_message = "image_uri must be pinned by digest (@sha256:...), never by tag."
  }
}

variable "agent_images" {
  description = "Agent name => image pinned by digest. Agents missing here use image_uri. deploy.yml records one digest per agent version."
  type        = map(string)
  default     = {}

  validation {
    condition     = alltrue([for v in values(var.agent_images) : can(regex("@sha256:[0-9a-f]{64}$", v))])
    error_message = "agent_images values must be pinned by digest."
  }
}

variable "dispatcher_image_uri" {
  description = "Optional slim image for the Dispatcher. Empty = image_uri."
  type        = string
  default     = ""
}

variable "agent_live_versions" {
  description = "Agent name => published Lambda version for the live alias (promotion / rollback). Missing = newest version."
  type        = map(string)
  default     = {}
}

variable "agent_reserved_concurrency" {
  description = "Agent name => reserved concurrency. Missing = unreserved (new accounts often can't reserve)."
  type        = map(number)
  default     = {}
}

variable "github_app_id" {
  description = "GitHub App ID (public identifier, not a secret)."
  type        = string
}

variable "github_api_url" {
  type    = string
  default = "https://api.github.com"
}

variable "trigger" {
  description = "@bandwidth-reviewer (prod) or @bandwidth-reviewer-dev."
  type        = string
}

variable "allowed_installations" {
  description = "GitHub App installation IDs allowed to use the bot; anything else is rejected."
  type        = list(string)
  default     = []
}

variable "model_sonnet" {
  description = "Bedrock inference-profile ID for the Sonnet-class model."
  type        = string
}

variable "model_haiku" {
  description = "Bedrock inference-profile ID for the Haiku-class model."
  type        = string
}

variable "bedrock_inference_profile_arns" {
  description = "Inference-profile ARNs the agents, index and learner may invoke."
  type        = list(string)
}

variable "bedrock_foundation_model_arns" {
  description = "Foundation-model ARNs in every Region the inference profiles route to (spec 4.1)."
  type        = list(string)
}

variable "key_admin_role_arns" {
  description = "Roles allowed to import the GitHub App key material into KMS."
  type        = list(string)
  default     = []
}

variable "prompt_reader_role_arns" {
  description = "Break-glass roles allowed to read prompt logs, in addition to bwr-<env>-break-glass."
  type        = list(string)
  default     = []
}

variable "vpc_cidr" {
  type    = string
  default = "10.40.0.0/20"
}

variable "max_agent_concurrency" {
  type    = number
  default = 5
}

variable "ingress_reserved_concurrency" {
  type    = number
  default = 20
}

variable "dispatcher_provisioned_concurrency" {
  type    = number
  default = 1
}

variable "api_rate_limit" {
  type    = number
  default = 50
}

variable "api_burst_limit" {
  type    = number
  default = 100
}

variable "alarm_emails" {
  type    = list(string)
  default = []
}

variable "monthly_budget_usd" {
  type = number
}

variable "initial_flags_file" {
  description = "Flag document deployed once when AppConfig is created (for example a demo with lower quotas). Empty = modules/flags/flags.default.json."
  type        = string
  default     = ""
}

variable "create_budget" {
  description = "Create the AWS Budgets monthly budget (needs access to us-east-1, where AWS Budgets lives)."
  type        = bool
  default     = true
}
