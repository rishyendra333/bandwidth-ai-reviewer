# dev: placeholders only, no secrets. The webhook secret and App private key never go in Terraform (infra/README.md).
env    = "dev"
region = "us-east-1"

# deploy.yml overrides image_uri and agent_images with -var-file=images.auto.tfvars.json (digests it just pushed).
image_uri    = "123456789012.dkr.ecr.us-east-1.amazonaws.com/bwr-dev@sha256:0000000000000000000000000000000000000000000000000000000000000000"
agent_images = {}

github_app_id         = "000000"
trigger               = "@bandwidth-reviewer-dev"
allowed_installations = []

# US geographic cross-Region inference profiles. Replace with the IDs enabled in the account (Bedrock console ->
# Cross-Region inference) and keep the foundation-model ARNs in sync with the Regions each profile routes to.
model_sonnet = "us.anthropic.claude-sonnet-4-5-20250929-v1:0"
model_haiku  = "us.anthropic.claude-haiku-4-5-20251001-v1:0"

bedrock_inference_profile_arns = [
  "arn:aws:bedrock:us-east-1:123456789012:inference-profile/us.anthropic.claude-sonnet-4-5-20250929-v1:0",
  "arn:aws:bedrock:us-east-1:123456789012:inference-profile/us.anthropic.claude-haiku-4-5-20251001-v1:0",
]
bedrock_foundation_model_arns = [
  "arn:aws:bedrock:us-east-1::foundation-model/anthropic.claude-sonnet-4-5-20250929-v1:0",
  "arn:aws:bedrock:us-east-2::foundation-model/anthropic.claude-sonnet-4-5-20250929-v1:0",
  "arn:aws:bedrock:us-west-2::foundation-model/anthropic.claude-sonnet-4-5-20250929-v1:0",
  "arn:aws:bedrock:us-east-1::foundation-model/anthropic.claude-haiku-4-5-20251001-v1:0",
  "arn:aws:bedrock:us-east-2::foundation-model/anthropic.claude-haiku-4-5-20251001-v1:0",
  "arn:aws:bedrock:us-west-2::foundation-model/anthropic.claude-haiku-4-5-20251001-v1:0",
]

vpc_cidr                           = "10.40.0.0/20"
dispatcher_provisioned_concurrency = 1
ingress_reserved_concurrency       = 10
monthly_budget_usd                 = 300
alarm_emails                       = []
