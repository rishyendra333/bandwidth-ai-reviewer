# Install

What a Bandwidth org admin and the platform team do to go from these repos to `@bandwidth-reviewer review` working on a repo. **Do dev first,** with the `bandwidth-reviewer-dev` App, the `@bandwidth-reviewer-dev` trigger and sandbox repos. Then repeat for prod.

## What the App can see and do

| Permission | Why |
| --- | --- |
| Contents: read | Fetch the PR's commits as git objects. Nothing is checked out, built or run |
| Pull requests: write | Post the review, reply in threads, resolve the bot's own threads |
| Issues: write | Post and edit the status comment under the trigger |
| Checks: write | The check run, with Re-run and "Retry failed agents" buttons. Never `failure` |
| Actions: read | CI coverage artifacts, for the tests agent |
| Metadata: read | Required by GitHub |

There's no `contents: write`: the bot never pushes, approves or merges. **Code goes only to Bandwidth's AWS account,** and to Bedrock in that account. In repos that require resolved conversations, bot threads count; the bot resolves its own threads when the code is fixed.

## Steps

1. **Answer the day-1 questions** in [production-spec.md](production-spec.md) section 14: account and Region, approved Bedrock models and quotas, invocation logging, github.com or GHES, and the owning team.
2. **Create the App** from [`github-app/manifest.json`](../github-app/manifest.json), following [`github-app/README.md`](../github-app/README.md). Make it private, installable only in Bandwidth's org. Download the private key once; it's imported into KMS in step 4, then deleted.
3. **Deploy the infrastructure:** state bootstrap, then the first targeted apply (ECR and keys), push the image, then the full apply. Follow [`infra/README.md`](../infra/README.md) sections 1–2. Set these in `terraform.tfvars`:
   - `allowed_installations`
   - `trigger`
   - the Bedrock model or inference-profile ARNs
   - the budget amount
4. **Import the App key into KMS** (`infra/README.md` section 3), then delete the PEM. Terraform never sees the key.
5. **Set the webhook secret** in Secrets Manager (section 4). Point the App's webhook at the `webhook_url` output (section 5).
6. **Review the runtime flags** in AppConfig (section 6). Check the default agent set (`"all"`: every agent that applies), the quotas and the kill switch.
7. **Install the App** on a sandbox repo. Add the installation ID to `allowed_installations` and apply again; installations not on the list are rejected.
8. **Smoke test** on the sandbox: open a PR and comment `@bandwidth-reviewer-dev review all`. Within 5 seconds you should see the status comment, then a review in a few minutes. Then work through [RUNBOOK.md](RUNBOOK.md), "After every deploy".
9. **Optional per-repo config:** `.github/bandwidth-reviewer.yml` on the default branch (spec section 9). Run `@bandwidth-reviewer learn` to propose `conventions.md`.
10. **Prod:** repeat steps 2–8 with `infra/envs/prod`. The prod apply runs behind the `environment: prod` approval in `deploy.yml`.
