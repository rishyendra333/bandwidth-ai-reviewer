# prod: placeholders only, no secrets. The webhook secret and App private key never go in Terraform (infra/README.md).
env    = "prod"
region = "us-east-1"

# deploy.yml overrides image_uri and agent_images with -var-file=images.auto.tfvars.json (digests promoted from dev).
image_uri    = "123456789012.dkr.ecr.us-east-1.amazonaws.com/bwr-prod@sha256:0000000000000000000000000000000000000000000000000000000000000000"
agent_images = {}

# Promotion / rollback: pin an agent's live alias to a published version (the shadow alias always runs the newest).
agent_live_versions = {}

github_app_id         = "000000"
trigger               = "@bandwidth-reviewer"
allowed_installations = []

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

# Sizing case: 5 agents x 5 concurrent reviews (spec 4.1). Raise the account's Lambda concurrency first.
agent_reserved_concurrency = {}

vpc_cidr                           = "10.41.0.0/20"
dispatcher_provisioned_concurrency = 1
ingress_reserved_concurrency       = 20
monthly_budget_usd                 = 1500
alarm_emails                       = []
