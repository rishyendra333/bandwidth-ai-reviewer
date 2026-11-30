# infra/: guide for AI assistants

Terraform for the whole AWS side. Read the root [AGENTS.md](../AGENTS.md) and [README.md](README.md) here first.
This folder, `.github/workflows/`, `Dockerfile` and `github-app/` are CODEOWNERS-protected.

## Layout

| Path | What |
| --- | --- |
| `modules/network` | VPC with no NAT and no internet gateway; endpoints for S3, DynamoDB, Bedrock, X-Ray; DNS Firewall |
| `modules/ingress` | API Gateway HTTP API and the ingress function |
| `modules/github` | KMS key for the App (imported, sign-only), token broker and its per-caller aliases |
| `modules/pipeline` | SQS queues, dispatcher, Step Functions state machine, the platform functions |
| `modules/agent` | One agent Lambda with `live` and `shadow` aliases, sized from its `manifest.yaml` |
| `modules/function` | Shared Lambda building block |
| `modules/knowledge`, `modules/data` | S3 buckets, DynamoDB table, ECR |
| `modules/observability` | Alarms, dashboard, SNS topic, budget |
| `modules/flags` | AppConfig runtime flags (kill switch, paused/shadow agents, quotas, default agents) |
| `envs/dev`, `envs/prod` | The two environments. Each creates one agent module per `agents/*/manifest.yaml` |
| `schemas/` | JSON Schemas for manifests and flags |

## Rules

- **Never run `terraform apply`, `destroy`, `import` or state commands, or AWS CLI writes, unless the user asks for
  that exact step.** Real deploys go through `.github/workflows/deploy.yml` (prod needs an approval) or, for a demo,
  `scripts/demo-aws.sh`.
- Safe to run any time, offline:
  ```bash
  terraform -chdir=infra fmt -check -recursive
  terraform -chdir=infra/envs/dev init -backend=false && terraform -chdir=infra/envs/dev validate
  terraform -chdir=infra/envs/dev test      # plan against a mocked provider
  ```
- Don't hard-code agents. They come from the manifests. A new agent needs no Terraform change.
- Keep agent functions inside the VPC with no route out. Don't add a NAT gateway, internet gateway or a public
  endpoint for them.
- No secrets in Terraform or state. The App key is imported into KMS by hand (README section 3); the webhook secret
  is set in Secrets Manager by hand (section 4).
- Pin everything: provider versions, actions by commit SHA, base images by digest.
- Keep dev and prod in step. A change to one env usually needs the same change in the other.
