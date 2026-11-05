output "function_name" {
  value = module.fn.function_name
}

output "live_alias_arn" {
  value = aws_lambda_alias.live.arn
}

output "shadow_alias_arn" {
  value = aws_lambda_alias.shadow.arn
}

output "latest_version" {
  value = module.fn.version
}

output "role_arn" {
  value = module.fn.role_arn
}
