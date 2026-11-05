# Infrastructure (Terraform)

Everything the Bandwidth Reviewer runs on in AWS: spec section 4 (architecture), 4.5 (this layout), 10 (security
controls) and 12 (operations). The interface with the Python handlers is
[`docs/pipeline-contract.md`](../docs/pipeline-contract.md): function names, handlers, VPC placement, environment
variables, S3 keys and the state machine's input and outputs.

```text
infra/
  modules/
    function/        # internal helper: one Lambda from the shared image + its own least-privilege role
    network/         # VPC (no NAT, no IGW), S3/DynamoDB gateway + bedrock-runtime/X-Ray/AppConfig interface endpoints,
                     # endpoint policies, security groups, DNS Firewall, flow logs
    ingress/         # HTTP API POST /webhook (throttled), Ingress λ (reserved concurrency), command + event queues and DLQs,
                     # Dispatcher λ (alias live, provisioned concurrency 1), Events λ
    github/          # Token broker λ + one alias per caller, imported sign-only App key (KMS), webhook secret container
    pipeline/        # Step Functions (pipeline.asl.json), Fetch/Prepare/Progress/Aggregate/Post/Finalizer, EventBridge rule
    agent/           # one agent: function, live/shadow aliases, Bedrock-only role, VPC, alarms
    knowledge/       # Index, Learner, Purge, Scheduler schedules (weekly learner, nightly cleanup and purge)
    data/            # KMS data key, S3 (runs/knowledge/prompts), DynamoDB, ECR, log groups (30 days)
    observability/   # SNS, alarms, dashboard, monthly budget
    flags/           # AppConfig application, environment, profile + validator (never the flag values after creation)
  envs/{dev,prod}/   # main.tf (identical), variables.tf, outputs.tf, backend.tf, terraform.tfvars, tests/
  schemas/           # flags.schema.json (AppConfig validator, draft-04), manifest.schema.json (agents/*/manifest.yaml)
```

`envs/<env>/main.tf` reads `agents/*/manifest.yaml` with `fileset` + `yamldecode` and creates one `agent` module per
manifest, keyed by the manifest's `name`. Adding an agent folder adds its function, aliases, log group, alarms, IAM
role and its entry in `BWR_AGENTS_DIR` / `BWR_AGENT_FUNCTIONS` on the next apply. No Terraform edit is needed.

Requirements: Terraform >= 1.11, AWS provider ~> 6.0 (locked in `.terraform.lock.hcl`), AWS CLI v2, Docker with
buildx, OpenSSL 3 (for the key import).

## Validate offline (no AWS account needed)

```sh
terraform -chdir=infra fmt -check -recursive
for env in dev prod; do
  terraform -chdir=infra/envs/$env init -backend=false
  terraform -chdir=infra/envs/$env validate
  terraform -chdir=infra/envs/$env test        # full plan against a mocked AWS provider
done
uvx checkov -d infra --framework terraform --quiet
```

Without a local Terraform: `docker run --rm -v "$PWD":/w -w /w/infra/envs/dev hashicorp/terraform:1.11 validate`.
CI runs all of this on every PR (`.github/workflows/terraform.yml`) and a real `plan` only for PRs from branches in
this repository.

## 1. Bootstrap state (once per environment / account)

The S3 backend uses native lock files (`use_lockfile = true`, no DynamoDB lock table). Create the state bucket by
hand, with an admin role, in the account and Region of the environment:

```sh
ENV=dev REGION=us-east-1 ACCOUNT=$(aws sts get-caller-identity --query Account --output text)
BUCKET=bwr-$ENV-tfstate-$ACCOUNT
aws s3api create-bucket --bucket $BUCKET --region $REGION   # outside us-east-1 add --create-bucket-configuration LocationConstraint=$REGION
aws s3api put-bucket-versioning --bucket $BUCKET --versioning-configuration Status=Enabled
aws s3api put-bucket-encryption --bucket $BUCKET \
  --server-side-encryption-configuration '{"Rules":[{"ApplyServerSideEncryptionByDefault":{"SSEAlgorithm":"aws:kms"},"BucketKeyEnabled":true}]}'
aws s3api put-public-access-block --bucket $BUCKET \
  --public-access-block-configuration BlockPublicAcls=true,IgnorePublicAcls=true,BlockPublicPolicy=true,RestrictPublicBuckets=true
```

Put the bucket name in `envs/$ENV/backend.tf` (or pass `-backend-config="bucket=$BUCKET"`, as CI does).

**CI roles** (GitHub OIDC provider `token.actions.githubusercontent.com`, audience `sts.amazonaws.com`), created
with the state bucket, outside this configuration:

| Role | Trust `sub` | Permissions |
| --- | --- | --- |
| plan (per env) | `repo:<org>/<repo>:pull_request` | `ReadOnlyAccess` + `s3:GetObject`/`ListBucket` on the state bucket. No lock writes (`plan -lock=false`) |
| deploy dev | `repo:<org>/<repo>:environment:dev` | Apply this configuration; ECR push to `bwr-dev`; state bucket read/write |
| deploy prod | `repo:<org>/<repo>:environment:prod` | Same in prod, plus pull from the dev ECR repository (repository policy) |

Set the repository variables listed at the top of `.github/workflows/terraform.yml` and `deploy.yml`. In the GitHub
`prod` environment, add required reviewers and restrict it to `main`.

**Account checks before the first apply** (spec 4.1, "Quotas and account settings to check on day 1"):
Bedrock model access for both models and the Anthropic first-use form; Bedrock tokens-per-minute (5 agents x 5
concurrent reviews); Lambda concurrent executions (new accounts start near 10, which fails reserved/provisioned
concurrency at apply; set `dispatcher_provisioned_concurrency = 0` and `agent_reserved_concurrency = {}` until the
quota is raised); Bedrock model invocation logging off or metadata-only; the `bwr:env` tag activated as a cost
allocation tag (the budget filters on it).

## 2. First apply (dev)

Lambda functions need an image that already exists, and the image needs the ECR repository, so the first apply is
two steps:

```sh
cd infra/envs/dev
terraform init
terraform apply -target=module.data.aws_ecr_repository.images -target=module.data.aws_kms_key.data

REPO=$(terraform output -raw ecr_repository_url)        # or read it from the apply output
aws ecr get-login-password | docker login --username AWS --password-stdin ${REPO%%/*}
docker buildx build ../../.. --platform linux/amd64 --provenance=false --tag $REPO:platform-bootstrap --push
DIGEST=$(aws ecr describe-images --repository-name ${REPO##*/} --image-ids imageTag=platform-bootstrap \
  --query 'imageDetails[0].imageDigest' --output text)
echo "{\"image_uri\": \"$REPO@$DIGEST\"}" > images.auto.tfvars.json

terraform apply
```

After that, merges to `main` deploy dev through `deploy.yml`.

## 3. Import the GitHub App key into KMS

Terraform created `aws_kms_external_key.app` (RSA_2048, SIGN_VERIFY, origin EXTERNAL) with no key material. Only
the token broker role can call `kms:Sign` on it; the key policy denies `kms:Sign` to everyone else. An admin imports
the App's private key once, from a trusted machine, using the `.pem` from the App manifest conversion
(`github-app/README.md`). The key never enters Terraform state, CI, or a Lambda environment.

```sh
KEY_ID=$(terraform -chdir=infra/envs/dev output -raw github_app_key_id)
umask 077; mkdir -p keyimport && cd keyimport

# 1. The App key as DER PKCS#8 (what KMS expects for asymmetric material)
openssl pkcs8 -topk8 -inform PEM -outform DER -nocrypt -in ../app.pem -out key.der

# 2. Wrapping key and import token. RSA private keys are too large for plain RSA-OAEP, so use RSA_AES_KEY_WRAP_SHA_256.
aws kms get-parameters-for-import --key-id "$KEY_ID" \
  --wrapping-algorithm RSA_AES_KEY_WRAP_SHA_256 --wrapping-key-spec RSA_4096 > params.json
python3 -c 'import json,base64; p=json.load(open("params.json")); open("wrap.der","wb").write(base64.b64decode(p["PublicKey"])); open("token.bin","wb").write(base64.b64decode(p["ImportToken"]))'

# 3. Wrap: AES-256 key wraps the key material (AES-KWP), RSA-OAEP-SHA256 wraps the AES key; concatenate.
openssl rand -out aes.bin 32
openssl enc -id-aes256-wrap-pad -K "$(xxd -p -c 64 aes.bin)" -iv A65959A6 -in key.der -out material.wrapped
openssl pkeyutl -encrypt -in aes.bin -out aes.wrapped -inkey wrap.der -keyform DER -pubin \
  -pkeyopt rsa_padding_mode:oaep -pkeyopt rsa_oaep_md:sha256 -pkeyopt rsa_mgf1_md:sha256
cat aes.wrapped material.wrapped > wrapped.bin

# 4. Import (the import token is valid for 24 hours)
aws kms import-key-material --key-id "$KEY_ID" --encrypted-key-material fileb://wrapped.bin \
  --import-token fileb://token.bin --expiration-model KEY_MATERIAL_DOES_NOT_EXPIRE

# 5. Check: the KMS public key matches the App key
aws kms get-public-key --key-id "$KEY_ID" --query PublicKey --output text | base64 -d | openssl pkey -pubin -inform DER -outform PEM > kms.pub
openssl pkey -in ../app.pem -pubout | diff - kms.pub && echo "imported key matches"

cd .. && shred -u keyimport/* app.pem 2>/dev/null || rm -P keyimport/* app.pem; rmdir keyimport
```

**Rotation** (RUNBOOK "App key rotation"): generate a new private key in the App settings, create a new key with
`terraform apply -replace=module.github.aws_kms_external_key.app` in a maintenance window (or add a second key and
move the alias), import as above, then delete the old private key in GitHub.

## 4. Set the webhook secret

Terraform created the Secrets Manager secret container only. Set its value once (no Terraform, no shell history):

```sh
SECRET=$(terraform -chdir=infra/envs/dev output -raw webhook_secret_arn)
read -rs WEBHOOK_SECRET   # paste the App's webhook secret
aws secretsmanager put-secret-value --secret-id "$SECRET" \
  --secret-string "$(printf '{"current":"%s","previous":""}' "$WEBHOOK_SECRET")"
unset WEBHOOK_SECRET
```

**Rotation without downtime**: put `{"current": "<new>", "previous": "<old>"}`, change the secret in the App's
settings, watch for signature failures, then put `{"current": "<new>", "previous": ""}`. Ingress accepts either value.

## 5. Point the App at the webhook

`terraform output -raw webhook_url` → the App's webhook URL (`github-app/README.md`). Add the installation ID to
`allowed_installations` and apply.

## 6. Runtime flags (AppConfig)

Terraform creates the AppConfig application, environment and the `flags` profile with a JSON Schema validator
(`schemas/flags.schema.json`), and deploys `modules/flags/flags.default.json` once. After that, `apply` never touches
flag values (`ignore_changes = all`). Change flags with a new hosted version and a deployment:

```sh
APP=$(terraform output -json appconfig | jq -r .application)
ENVID=$(terraform output -json appconfig | jq -r .environment)
PROFILE=$(terraform output -json appconfig | jq -r .profile)
V=$(aws appconfig create-hosted-configuration-version --application-id $APP --configuration-profile-id $PROFILE \
  --content-type application/json --content fileb://flags.json /dev/null --query VersionNumber --output text)
aws appconfig start-deployment --application-id $APP --environment-id $ENVID --configuration-profile-id $PROFILE \
  --configuration-version $V --deployment-strategy-id $(aws appconfig list-deployment-strategies \
  --query "Items[?Name=='bwr-dev-immediate'].Id" --output text)
```

The handlers read flags through the AppConfig Lambda extension; `deploy.yml` bakes it into the image when the
`APPCONFIG_EXTENSION_LAYER_ARN` variable is set. Without it, handlers fall back to the defaults in `bwr.aws.flags`.

## 7. Promote to prod

`deploy.yml` applies dev on every merge to `main`, then waits for approval on the `prod` environment. On approval it
copies the exact image digests from the dev ECR repository to prod (`skopeo copy --preserve-digests`, verified),
and applies `infra/envs/prod` with them.

**Agent releases inside prod** (spec 5.2, 11.6): every image change publishes a new version of each changed agent.
The `shadow` alias always points at the newest version and `live` at `agent_live_versions[<agent>]` when set:

1. Before releasing an agent, pin `live` to its current version in `envs/prod/terraform.tfvars`
   (`agent_live_versions = { security = "7" }`; the current version is in `terraform output agent_aliases`).
2. Merge the agent change; prod gets a new version on `shadow`. Turn on `shadow_agents` for it in AppConfig.
3. When the `release` gate passes, promote: set `agent_live_versions.security` to the shadow version (or remove the
   entry to follow the newest). **Rollback** = set it back to the previous version; no image rebuild.

## Things Terraform deliberately doesn't do

- Store secrets: no webhook secret value, no App key material, no tokens. State is encrypted and holds none.
- Revert flags: AppConfig values belong to operators.
- Create the state bucket or the CI roles (chicken and egg; section 1).
- Turn off Bedrock model invocation logging (account/Region setting; `bwr doctor` checks it).
