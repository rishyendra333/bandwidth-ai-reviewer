output "broker_function_name" {
  value = module.broker.function_name
}

output "broker_alias_arns" {
  value = { for k, a in aws_lambda_alias.caller : k => a.arn }
}

output "app_key_id" {
  value = aws_kms_external_key.app.id
}

output "app_key_arn" {
  value = aws_kms_external_key.app.arn
}

output "webhook_secret_arn" {
  value = aws_secretsmanager_secret.webhook.arn
}
