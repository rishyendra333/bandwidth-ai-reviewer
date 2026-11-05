variable "function_name" {
  description = "Full function name, e.g. bwr-dev-fetch. Also the IAM role name."
  type        = string
}

variable "description" {
  type    = string
  default = ""
}

variable "handler" {
  description = "Container CMD, e.g. bwr.aws.handlers.fetch.handler (docs/pipeline-contract.md)."
  type        = string
}

variable "image_uri" {
  description = "ECR image URI pinned by digest (<repo>@sha256:...)."
  type        = string
}

variable "architecture" {
  type    = string
  default = "x86_64"
}

variable "memory_mb" {
  type    = number
  default = 1024
}

variable "timeout_s" {
  type    = number
  default = 60
}

variable "ephemeral_storage_mb" {
  type    = number
  default = 512
}

variable "publish" {
  description = "Publish a version on every change (needed for aliases)."
  type        = bool
  default     = false
}

variable "reserved_concurrency" {
  description = "Reserved concurrency; -1 leaves the function unreserved."
  type        = number
  default     = -1
}

variable "environment" {
  type    = map(string)
  default = {}
}

variable "kms_key_arn" {
  description = "Customer key for environment variable encryption."
  type        = string
}

variable "log_group_name" {
  description = "Log group created by the data module (30-day retention, KMS)."
  type        = string
}

variable "log_group_arn" {
  type = string
}

variable "subnet_ids" {
  description = "Private subnets. Empty = outside the VPC."
  type        = list(string)
  default     = []
}

variable "security_group_ids" {
  type    = list(string)
  default = []
}

variable "policy_json" {
  description = "Extra IAM policy (JSON) merged into the role's inline policy."
  type        = string
  default     = ""
}

variable "account_id" {
  type = string
}

variable "permissions_boundary_arn" {
  type    = string
  default = null
}

variable "tags" {
  type    = map(string)
  default = {}
}
