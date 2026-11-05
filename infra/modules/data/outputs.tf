output "kms_key_arn" {
  value = aws_kms_key.data.arn
}

output "runs_bucket" {
  value = aws_s3_bucket.this["runs"].id
}

output "runs_bucket_arn" {
  value = aws_s3_bucket.this["runs"].arn
}

output "knowledge_bucket" {
  value = aws_s3_bucket.this["knowledge"].id
}

output "knowledge_bucket_arn" {
  value = aws_s3_bucket.this["knowledge"].arn
}

output "prompts_bucket" {
  value = aws_s3_bucket.this["prompts"].id
}

output "prompts_bucket_arn" {
  value = aws_s3_bucket.this["prompts"].arn
}

output "bucket_arns" {
  value = [for b in aws_s3_bucket.this : b.arn]
}

output "table_name" {
  value = aws_dynamodb_table.this.name
}

output "table_arn" {
  value = aws_dynamodb_table.this.arn
}

output "ecr_repository_url" {
  value = aws_ecr_repository.images.repository_url
}

output "log_groups" {
  description = "Short function name => {name, arn}."
  value       = { for k, g in aws_cloudwatch_log_group.functions : k => { name = g.name, arn = g.arn } }
}
