variable "env" {
  type = string
}

variable "schema_file" {
  description = "JSON Schema (draft-04) for the flag document."
  type        = string
}

variable "initial_flags_file" {
  description = "Flag document deployed once at creation; never re-applied. Empty = flags.default.json."
  type        = string
  default     = ""
}

variable "rollback_alarm_arn" {
  description = "Optional CloudWatch alarm that rolls back a flag deployment."
  type        = string
  default     = ""
}

variable "rollback_alarm_role_arn" {
  type    = string
  default = null
}

variable "tags" {
  type    = map(string)
  default = {}
}
