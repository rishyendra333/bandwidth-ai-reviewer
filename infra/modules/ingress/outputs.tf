output "webhook_url" {
  value = "${aws_apigatewayv2_stage.default.invoke_url}webhook"
}

output "api_id" {
  value = aws_apigatewayv2_api.this.id
}

output "queue_arns" {
  value = { for k, q in aws_sqs_queue.this : k => q.arn }
}

output "dlq_names" {
  value = { for k, q in aws_sqs_queue.dlq : k => q.name }
}

output "role_arns" {
  value = {
    ingress    = module.ingress.role_arn
    dispatcher = module.dispatcher.role_arn
    events     = module.events.role_arn
  }
}

output "function_names" {
  value = {
    ingress    = module.ingress.function_name
    dispatcher = module.dispatcher.function_name
    events     = module.events.function_name
  }
}
