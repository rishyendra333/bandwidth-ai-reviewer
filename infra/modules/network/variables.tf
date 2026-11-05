variable "env" {
  type = string
}

variable "cidr_block" {
  type    = string
  default = "10.40.0.0/20"
}

variable "bucket_arns" {
  description = "Our S3 buckets; the S3 gateway endpoint policy allows nothing else."
  type        = list(string)
}

variable "table_arn" {
  description = "Our DynamoDB table; the DynamoDB gateway endpoint policy allows nothing else."
  type        = string
}

variable "kms_key_arn" {
  description = "Customer key for the flow-log group."
  type        = string
}

variable "enable_appconfig_endpoint" {
  description = "Interface endpoint for appconfigdata so the AppConfig extension works inside the VPC (prepare, agents)."
  type        = bool
  default     = true
}

variable "tags" {
  type    = map(string)
  default = {}
}
