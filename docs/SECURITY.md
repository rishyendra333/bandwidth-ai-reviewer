# Security and data handling

For Bandwidth's security and compliance review. The design is [production-spec.md](production-spec.md) section 10. This page says where each control is implemented, so a reviewer can check it.

## What the bot can do

- **GitHub:** read code, write PR comments, reviews and check runs. It has no `contents: write`, so it never pushes, approves, blocks or merges. The App's permissions are in [`github-app/manifest.json`](../github-app/manifest.json).
- **AWS:** call Bedrock models in Bandwidth's own account. No code or prompt leaves that account, and no third-party review service is involved.

## Threats and controls

| Threat | Control | Where |
| --- | --- | --- |
| Running PR code | **Never checked out, installed, built or run.** Files are read from git objects only: symlinks and submodules aren't readable, and checkout filters, hooks and LFS never run. HCL is parsed, never run; modules are never downloaded | `src/bwr/bundle.py`, `agents/blast-radius/blast_radius/gitio.py`, `agents/infra/` |
| Agents reaching the internet | **Private subnets with no NAT and no internet gateway.** The only routes out are VPC endpoints for S3, DynamoDB, Bedrock and X-Ray. Endpoint policies are pinned to our account, buckets and table. Route 53 DNS Firewall allows only those names | `infra/modules/network/` |
| Agents holding credentials | **No GitHub tokens and no S3 permissions.** Agents read the bundle and write their output only through this run's presigned URLs, which last 15 minutes | `infra/modules/agent/`, `src/bwr/aws/handlers/agent.py` |
| Prompt injection: leaking code | **Each run is isolated.** Tool paths are normalized and must name a file in the reviewed commit. `/tmp` is wiped at the start and end of each run. Each run's bundle has its own URLs | `src/bwr/sdk/tools.py`, `src/bwr/bundle.py` |
| Prompt injection: silencing findings | **Rules can't be dropped by the model.** Deterministic findings can only be demoted, and the summary counts demotions. An ignore marker counts only if it already existed at the merge base. PR authors can't dismiss security findings on their own PR | `src/bwr/sdk/__init__.py` (`judge`), `src/bwr/findings/pipeline.py`, `src/bwr/aws/handlers/dispatcher.py` |
| Prompt injection: payloads and spam | **Fixes and comments are linted and sanitized.** Payload lint applies to suggestions and generated tests: no URLs, new imports, shell or exec calls, encoded blobs or secrets. Comments are rendered from structured fields, with @mentions, issue references, bare URLs, images and HTML defused | `src/bwr/findings/lint.py`, `src/bwr/findings/sanitize.py` |
| Secrets in code | **No secret is ever repeated in full.** Detected secrets are masked before any text reaches a model. Comments name only the type and the first 4 characters | `src/bwr/sdk/masking.py` |
| Budget exhaustion | **Spend is bounded.** Write access is required to trigger a review. Quotas apply per user, repo and org. Agents have concurrency limits and turn, token and time budgets. Regexes are linear-time (RE2) or pattern-checked | `src/bwr/aws/handlers/dispatcher.py`, manifests, `src/bwr/sdk/tools.py` |
| GitHub credentials | **The App key lives in KMS** as an imported, sign-only key. Only the token broker can call `kms:Sign`. Each caller invokes its own broker alias, and the token's scope comes from that alias, never from the request. Tokens are scoped to one repo and the fewest permissions. They're never in Step Functions state, logs, X-Ray or model input | `infra/modules/github/`, `src/bwr/aws/handlers/token_broker.py` |
| Unwanted installs | **Private App plus an allowlist** of installation IDs | `src/bwr/aws/handlers/ingress.py` |
| Webhook endpoint | **The signature is checked first,** in constant time, against the current and previous secret. API Gateway throttles the route, and Ingress has reserved concurrency | `src/bwr/github/webhook.py`, `infra/modules/ingress/` |
| CI/CD and Terraform | **Pipelines are locked down.** Actions are pinned to commit SHAs. OIDC roles pin `sub`, and the plan role is read-only. Fork PRs are never planned. A prod apply needs an environment approval. CODEOWNERS covers manifests, prompts, infra and the findings pipeline. No secrets in state | `.github/workflows/`, `.github/CODEOWNERS` |
| Supply chain | **Dependencies and images are pinned.** The uv lockfile has hashes, and the base image is pinned by digest. Grammars are fetched at image build, never at runtime. ECR tags are immutable and images are scanned on push | `uv.lock`, `Dockerfile`, `infra/modules/data/` |

## Where data lives

| Store | Contains code? | Retention |
| --- | --- | --- |
| Raw trees and run bundles (S3) | Yes | 7 days; noncurrent versions 1 day |
| Agent outputs and rendered reviews (S3) | Snippets in findings | 30 days |
| Prompt logs (S3, only with `log_prompts: true`) | Yes | 30 days, break-glass role only |
| Knowledge: graphs and profiles (S3) | Symbols and snippets | 30 days after creation |
| CloudWatch Logs | No: no code or findings are logged | 30 days |
| Step Functions history | No: IDs and S3 keys only | 90 days (fixed by AWS) |
| DynamoDB | No: IDs, fingerprints, counts | Item TTLs; point-in-time recovery 35 days |
| Bedrock model invocation logging | Would contain prompts | An account-level setting: **must be off or metadata-only**. `bwr doctor --live` checks it |

**Uninstalling** runs the purge function. It deletes every version of the repo's S3 objects and its DynamoDB items within 7 days.

## Before production

1. Bandwidth's compliance review of sending source code to Bedrock in their own account (spec section 14, question 5).
2. Bedrock model invocation logging is off, or metadata-only, in the account and Region.
3. The App key is imported into KMS, following [`infra/README.md`](../infra/README.md), and the PEM is deleted.
4. Tests show that outbound HTTP and DNS lookups fail from an agent function (deployment checklist in `RUNBOOK.md`).
