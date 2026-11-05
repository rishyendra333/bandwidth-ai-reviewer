# GitHub App

`manifest.json` defines the Bandwidth Reviewer GitHub App with exactly the permissions and events in spec section 4.2.
There are two Apps, one per environment (spec 12):

| Environment | App name | Trigger | Webhook URL |
| --- | --- | --- | --- |
| dev | `bandwidth-reviewer-dev` | `@bandwidth-reviewer-dev` | `terraform -chdir=infra/envs/dev output -raw webhook_url` |
| prod | `bandwidth-reviewer` | `@bandwidth-reviewer` | `terraform -chdir=infra/envs/prod output -raw webhook_url` |

## What the App can do

Permissions (the whole App; an org grants all of them or none):

| Permission | Access | Why |
| --- | --- | --- |
| Contents | read | Fetch base, head and merge-base git objects; config from the default branch |
| Pull requests | write | Post reviews, resolve the bot's own threads |
| Issues | write | The status comment and command replies (PR conversation comments are issue comments) |
| Checks | write | The check run with progress, re-run and retry buttons |
| Actions | read | Coverage artifacts for the tests agent |
| Metadata | read | Required by GitHub |

No `contents: write`: the bot never writes to a repository. Each token the broker mints is narrower still: scoped to
the PR's repository and to the caller's permissions (spec 4.2, "Token scopes per caller").

Webhook events: `issue_comment`, `pull_request_review`, `pull_request_review_comment`, `pull_request_review_thread`,
`check_run`, `pull_request`, `push`. GitHub delivers `installation` and `installation_repositories` to every App
without a subscription (they are not selectable in a manifest), and the Ingress function routes them to the events
queue for setup, the allowlist and purge.

The App is private (`"public": false`): only the owning org can install it. The installation-ID allowlist
(`allowed_installations` in `infra/envs/<env>/terraform.tfvars`) is the second check.

## Create the App from the manifest (org owner)

Do this after the first `terraform apply` of the environment, so the webhook URL exists.

1. Copy `manifest.json` to a scratch file and edit it:
   - `name`: `bandwidth-reviewer-dev` for dev, `bandwidth-reviewer` for prod.
   - `hook_attributes.url`: the environment's `webhook_url` output.
   - `url` / `redirect_url`: this repository's URL.
2. Open the manifest flow for the organization. Save this as a local HTML file, paste the edited JSON into the
   `value`, open it in a browser while signed in as an org owner, and submit:

   ```html
   <form action="https://github.com/organizations/<ORG>/settings/apps/new?state=bwr" method="post">
     <input type="hidden" name="manifest" value='PASTE THE EDITED manifest.json HERE'>
     <input type="submit" value="Create the Bandwidth Reviewer App">
   </form>
   ```

   (GitHub Enterprise Server: use `https://<host>/organizations/<ORG>/settings/apps/new`.)
3. GitHub shows the App and redirects to `redirect_url?code=<code>&state=bwr`. Within one hour, exchange the code
   once, from a trusted machine:

   ```sh
   curl -sS -X POST https://api.github.com/app-manifests/<code>/conversions > app.json   # keep this file private
   ```

   It holds the App ID, the private key (`pem`) and the webhook secret. **Never commit it, paste it into a PR, or put
   it in Terraform.**
4. Hand the values to AWS (details in `infra/README.md`):
   - `id` → `github_app_id` in `infra/envs/<env>/terraform.tfvars` (an ID, not a secret), then apply.
   - `pem` → imported into the KMS key from `terraform output github_app_key_id` ("Import the App key").
   - `webhook_secret` → the Secrets Manager secret from `terraform output webhook_secret_arn`, as
     `{"current": "<webhook_secret>", "previous": ""}` ("Set the webhook secret").
5. Shred `app.json` and any copy of the `.pem` (`shred -u` or your OS equivalent).
6. In the App's settings, confirm the webhook is active and the URL is right; then install the App on the sandbox
   repos (dev) or the Bandwidth repos (prod), and add the installation ID to `allowed_installations`.

## Changing permissions or events

Edit `manifest.json` in a PR (CODEOWNERS requires a platform review), then make the same change in the App's settings
for each environment. Orgs must accept new permissions before they take effect. Keep spec section 4.2 in sync.
