# S3 backend with native lock files (Terraform >= 1.10). The state bucket is created once by hand (infra/README.md,
# "Bootstrap state"): versioning on, SSE-KMS, public access blocked. Validate offline with `terraform init -backend=false`.
terraform {
  backend "s3" {
    bucket       = "bwr-prod-tfstate-REPLACE_WITH_ACCOUNT_ID"
    key          = "bandwidth-reviewer/prod/terraform.tfstate"
    region       = "us-east-1"
    encrypt      = true
    use_lockfile = true
  }
}
