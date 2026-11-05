variable "env" {
  description = "dev or prod"
  type        = string
}

variable "function_names" {
  description = "Short names of every Lambda function (fetch, agent-security, ...); one log group each."
  type        = list(string)
}

variable "prompt_reader_role_arns" {
  description = "Extra break-glass roles allowed to read prompt logs (the bwr-<env>-break-glass role is always allowed)."
  type        = list(string)
  default     = []
}

variable "tags" {
  type    = map(string)
  default = {}
}
