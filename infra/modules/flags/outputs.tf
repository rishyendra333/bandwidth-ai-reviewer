output "application_id" {
  value = aws_appconfig_application.this.id
}

output "application_name" {
  value = aws_appconfig_application.this.name
}

output "environment_id" {
  value = aws_appconfig_environment.this.environment_id
}

output "environment_name" {
  value = aws_appconfig_environment.this.name
}

output "profile_id" {
  value = aws_appconfig_configuration_profile.flags.configuration_profile_id
}

output "profile_name" {
  value = aws_appconfig_configuration_profile.flags.name
}

output "read_resource_arn" {
  description = "Resource ARN for appconfig:StartConfigurationSession / GetLatestConfiguration on this profile."
  value       = "arn:${data.aws_partition.current.partition}:appconfig:${data.aws_region.current.region}:${data.aws_caller_identity.current.account_id}:application/${aws_appconfig_application.this.id}/environment/${aws_appconfig_environment.this.environment_id}/configuration/${aws_appconfig_configuration_profile.flags.configuration_profile_id}"
}
