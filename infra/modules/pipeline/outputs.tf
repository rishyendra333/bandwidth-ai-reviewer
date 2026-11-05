output "state_machine_arn" {
  value = aws_sfn_state_machine.review.arn
}

output "state_machine_name" {
  value = aws_sfn_state_machine.review.name
}

output "finalizer_dlq_name" {
  value = aws_sqs_queue.finalizer_dlq.name
}

output "role_arns" {
  value = { for k, f in module.fn : k => f.role_arn }
}

output "function_names" {
  value = { for k, f in module.fn : k => f.function_name }
}
