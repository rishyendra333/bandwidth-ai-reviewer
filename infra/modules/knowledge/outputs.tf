output "function_arns" {
  value = { for k, f in module.fn : k => f.arn }
}

output "function_names" {
  value = { for k, f in module.fn : k => f.function_name }
}

output "role_arns" {
  value = { for k, f in module.fn : k => f.role_arn }
}

output "async_dlq_name" {
  value = aws_sqs_queue.async_dlq.name
}
