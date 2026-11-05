output "webhook_url" {
  description = "Set this as the GitHub App's webhook URL."
  value       = module.ingress.webhook_url
}

output "state_machine_arn" {
  value = module.pipeline.state_machine_arn
}

output "ecr_repository_url" {
  value = module.data.ecr_repository_url
}

output "webhook_secret_arn" {
  description = "Set its value once: {\"current\": \"...\", \"previous\": \"\"} (infra/README.md)."
  value       = module.github.webhook_secret_arn
}

output "github_app_key_id" {
  description = "Import the App private key into this KMS key (infra/README.md)."
  value       = module.github.app_key_id
}

output "agent_aliases" {
  value = { for k, m in module.agent : k => { live = m.live_alias_arn, shadow = m.shadow_alias_arn, latest_version = m.latest_version } }
}

output "appconfig" {
  value = {
    application = module.flags.application_id
    environment = module.flags.environment_id
    profile     = module.flags.profile_id
  }
}

output "alarm_topic_arn" {
  value = module.observability.alarm_topic_arn
}

output "dashboard" {
  value = module.observability.dashboard_name
}
