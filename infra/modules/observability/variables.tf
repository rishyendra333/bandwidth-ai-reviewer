variable "env" {
  type = string
}

variable "account_id" {
  type = string
}

variable "kms_key_arn" {
  description = "Data key; its policy lets CloudWatch and Budgets publish to the encrypted topic."
  type        = string
}

variable "metric_namespace" {
  type    = string
  default = "BWR"
}

variable "alarm_emails" {
  description = "Optional email subscribers (each must confirm)."
  type        = list(string)
  default     = []
}

variable "dlq_names" {
  type = list(string)
}

variable "state_machine_arn" {
  type = string
}

variable "finalizer_function_name" {
  type = string
}

variable "step_function_names" {
  description = "Pipeline function names for the latency widget."
  type        = list(string)
  default     = []
}

variable "agent_names" {
  type = list(string)
}

variable "bedrock_throttle_threshold" {
  description = "InvocationThrottles per 5 minutes before alarming (the SDK retries with jitter, so a few are normal)."
  type        = number
  default     = 5
}

variable "monthly_budget_usd" {
  type = number
}

variable "tags" {
  type    = map(string)
  default = {}
}

variable "create_budget" {
  description = "Create the AWS Budgets monthly budget. AWS Budgets is a global service called in us-east-1; accounts limited to one other Region can't create it (the daily cost alarm still works)."
  type        = bool
  default     = true
}
