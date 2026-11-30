#!/bin/bash
# Deploys the Bandwidth Reviewer to your own AWS account for a demo, one step at a time. Guide: docs/DEMO-SETUP.md.
#
#   ./scripts/demo-aws.sh <step> [arguments]
#
# Steps, in order: setup, login, prepare, deploy, make-app, finish-app, allow, prs. Then: status, reset-pr, teardown.
#
# What it touches on your Mac: only the folder ~/bwr-demo (Terraform, your AWS key for this demo, Terraform's working
# files, the App's secrets while they're being handed to AWS). Your normal AWS settings (~/.aws), Homebrew and the repo's
# files are left alone. Two small exceptions: Docker remembers a login to your AWS image registry (teardown logs it out),
# and teardown re-enables the GitHub Actions stand-in in the demo repo.

set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DEV="$REPO_DIR/infra/envs/dev"
DEMO="${BWR_DEMO_DIR:-$HOME/bwr-demo}"
REGION="${BWR_DEMO_REGION:-us-west-2}"   # UNC student accounts may only use us-west-2
TF_VERSION="1.17.1"
DEMO_REPO="${BWR_DEMO_REPO:-rishyendra333/blast-radius-demo}"   # e.g. BWR_DEMO_REPO=owner/name for reset-pr elsewhere
PRODUCT_URL="https://github.com/rishyendra333/bandwidth-ai-reviewer"
HAIKU="us.anthropic.claude-haiku-4-5-20251001-v1:0"
# The model for the careful steps (judging and checking findings). Normally Sonnet; Sonnet needs a one-time AWS
# Marketplace sign-up that UNC's account policy blocks, so the demo uses Haiku for everything unless you set
# BWR_DEMO_SMART_MODEL (for example us.anthropic.claude-sonnet-4-5-20250929-v1:0 once an admin has enabled it).
SONNET="${BWR_DEMO_SMART_MODEL:-$HAIKU}"

# Keep everything inside ~/bwr-demo: AWS CLI and Terraform both read these.
export AWS_CONFIG_FILE="$DEMO/aws/config"
export AWS_SHARED_CREDENTIALS_FILE="$DEMO/aws/credentials"
export AWS_REGION="$REGION" AWS_DEFAULT_REGION="$REGION" AWS_PAGER=""
export TF_DATA_DIR="$DEMO/terraform" CHECKPOINT_DISABLE=1 TF_IN_AUTOMATION=1 TF_INPUT=0
export PATH="$DEMO/bin:$PATH"

SETTINGS="$DEMO/settings.env"
SECRETS="$DEMO/secrets"
[ -f "$SETTINGS" ] && . "$SETTINGS"

# ---- helpers -----------------------------------------------------------------------------------------------------

say()  { printf '\n\033[1m▸ %s\033[0m\n' "$*"; }
info() { printf '  %s\n' "$*"; }
ok()   { printf '  \033[32m✓\033[0m %s\n' "$*"; }
warn() { printf '  \033[33m!\033[0m %s\n' "$*"; }
die()  { printf '\n  \033[31m✗ %s\033[0m\n\n' "$*" >&2; exit 1; }
next() { printf '\n\033[1mNext:\033[0m %s\n\n' "$*"; }

confirm() {
  local a
  read -r -p "  $1 Type y and Return to go on: " a
  [[ "$a" == [yY]* ]] || die "Stopped. Nothing more was changed."
}

save() {  # save NAME VALUE: remember a value for later steps, in ~/bwr-demo/settings.env
  touch "$SETTINGS"
  grep -v "^$1=" "$SETTINGS" > "$SETTINGS.tmp" || true
  printf '%s=%q\n' "$1" "$2" >> "$SETTINGS.tmp"
  mv "$SETTINGS.tmp" "$SETTINGS"
  eval "$1=$(printf %q "$2")"
}

need() { [ -n "${!1:-}" ] || die "$2"; }

openssl3() {
  local p
  p="$(brew --prefix openssl@3 2>/dev/null)/bin/openssl"
  [ -x "$p" ] && "$p" version | grep -q '^OpenSSL 3' || die "OpenSSL 3 from Homebrew wasn't found (brew --prefix openssl@3)."
  echo "$p"
}

tf() { terraform -chdir="$DEV" "$@"; }

var_files() {  # the demo's settings, layered over infra/envs/dev/terraform.tfvars
  VARS=(-var-file="$DEMO/demo.tfvars")
  [ -f "$DEMO/images.tfvars.json" ] && VARS+=(-var-file="$DEMO/images.tfvars.json")
  return 0
}

write_tfvars() {  # the demo's Terraform settings; the repo's terraform.tfvars is never edited
  local inst=""
  [ -n "${INSTALL_ID:-}" ] && inst="\"$INSTALL_ID\""
  cat > "$DEMO/demo.tfvars" <<EOF
# Written by scripts/demo-aws.sh for the demo. Layered over infra/envs/dev/terraform.tfvars.
region        = "$REGION"
create_budget = false   # AWS Budgets lives in us-east-1, which this account can't use; the daily cost alarm still works
model_sonnet = "$SONNET"
model_haiku  = "$HAIKU"
bedrock_inference_profile_arns = [
  "arn:aws:bedrock:$REGION:$ACCOUNT:inference-profile/$SONNET",
  "arn:aws:bedrock:$REGION:$ACCOUNT:inference-profile/$HAIKU",
]
dispatcher_provisioned_concurrency = 0
ingress_reserved_concurrency       = ${INGRESS_RESERVED:--1}
monthly_budget_usd                 = 50
alarm_emails                       = ["$EMAIL"]
initial_flags_file                 = "$DEMO/flags.json"
github_app_id                      = "${APP_ID:-000000}"
trigger                            = "@${APP_NAME:-bandwidth-reviewer-dev}"
allowed_installations              = [$inst]
EOF
}

tf_init() {
  need BUCKET "Run the prepare step first."
  tf init -input=false -lockfile=readonly -reconfigure \
    -backend-config="bucket=$BUCKET" -backend-config="region=$REGION" > "$DEMO/terraform-init.log" \
    || { tail -20 "$DEMO/terraform-init.log"; die "terraform init failed (full log: $DEMO/terraform-init.log)."; }
  ok "Terraform is connected to its state bucket"
}

progress() {  # progress LOG: save the full output to LOG, show a running count of finished resources
  tee "$1" | awk '/(Creation|Destruction|Modifications) complete after/ {n++; printf "\r    %d resources done", n; fflush()}
                  END {if (n) print ""}'
}

tf_apply() {  # tf_apply [extra args]: apply with the demo settings, without asking again
  var_files
  tf apply -input=false -auto-approve "${VARS[@]}" "$@" 2>&1 | progress "$DEMO/terraform-apply.log" \
    || { tail -30 "$DEMO/terraform-apply.log"; die "terraform apply failed (full log: $DEMO/terraform-apply.log)."; }
  ok "$(grep -E '^Apply complete' "$DEMO/terraform-apply.log" | tail -1)"
}

# ---- steps -------------------------------------------------------------------------------------------------------

step_setup() {
  say "1/8 setup: check the tools and download Terraform into ~/bwr-demo"
  mkdir -p "$DEMO/bin" "$DEMO/aws" "$SECRETS"
  chmod 700 "$DEMO" "$SECRETS" "$DEMO/aws"
  ok "Made $DEMO (only you can read it)"

  command -v aws >/dev/null || die "The AWS CLI isn't installed (brew install awscli)."
  ok "AWS CLI: $(aws --version 2>&1 | cut -d' ' -f1)"
  ok "OpenSSL: $("$(openssl3)" version | cut -d' ' -f1-2)"
  for t in jq python3 xxd curl unzip shasum gh; do command -v $t >/dev/null || die "$t isn't installed."; done
  ok "jq, python3, xxd, curl, unzip, shasum, gh"
  gh auth status >/dev/null 2>&1 || die "gh isn't logged in. Run: gh auth login"
  ok "GitHub CLI is logged in"
  docker info >/dev/null 2>&1 || die "Docker isn't running. Open Docker Desktop, wait for it to start, and run this step again."
  ok "Docker is running"

  if [ -x "$DEMO/bin/terraform" ] && "$DEMO/bin/terraform" version | grep -q "v$TF_VERSION"; then
    ok "Terraform $TF_VERSION is already in $DEMO/bin"
  else
    local arch=amd64 tmp
    [ "$(uname -m)" = "arm64" ] && arch=arm64
    tmp="$(mktemp -d)"
    info "Downloading Terraform $TF_VERSION from releases.hashicorp.com …"
    curl -fsSL -o "$tmp/tf.zip" "https://releases.hashicorp.com/terraform/$TF_VERSION/terraform_${TF_VERSION}_darwin_${arch}.zip"
    curl -fsSL -o "$tmp/SUMS" "https://releases.hashicorp.com/terraform/$TF_VERSION/terraform_${TF_VERSION}_SHA256SUMS"
    want="$(grep "darwin_${arch}.zip" "$tmp/SUMS" | cut -d' ' -f1)"
    got="$(shasum -a 256 "$tmp/tf.zip" | cut -d' ' -f1)"
    [ -n "$want" ] && [ "$want" = "$got" ] || die "The Terraform download doesn't match HashiCorp's checksum. Not installed."
    unzip -oq "$tmp/tf.zip" terraform -d "$DEMO/bin"
    rm -rf "$tmp"
    ok "Terraform $TF_VERSION downloaded, checksum verified, saved to $DEMO/bin (not installed system-wide)"
  fi
  next "./scripts/demo-aws.sh login"
}

step_login() {
  say "2/8 login: give this demo your AWS access key"
  info "This saves the key in $DEMO/aws, not in ~/.aws, so your normal AWS setup is untouched."
  info "Paste the Access key ID, then the Secret access key. For the last two questions just press Return."
  echo
  aws configure set region "$REGION"
  aws configure set output json
  aws configure
  step_check
}

step_check() {
  say "Checking the AWS account"
  local who
  who="$(aws sts get-caller-identity --output json)" || die "AWS didn't accept the key. Run the login step again."
  save ACCOUNT "$(jq -r .Account <<<"$who")"
  ok "Logged in to account $ACCOUNT as $(jq -r .Arn <<<"$who" | sed 's/.*://')"

  local limit
  limit="$(aws lambda get-account-settings --query AccountLimit.ConcurrentExecutions --output text)"
  if [ "$limit" -ge 100 ]; then
    save INGRESS_RESERVED 10
    ok "Lambda limit: $limit at once (enough)"
  else
    save INGRESS_RESERVED -1
    warn "Lambda limit: only $limit at once. The demo still works, but reviews may queue."
    warn "Ask for more now (it can take up to a day): AWS console → Service Quotas → AWS Lambda →"
    warn "Concurrent executions → Request increase at account level → 1000."
  fi

  info "Calling Claude Haiku once through Bedrock (costs a fraction of a cent) …"
  if aws bedrock-runtime converse --model-id "$HAIKU" \
       --messages '[{"role":"user","content":[{"text":"Reply with the single word: ready"}]}]' \
       --query 'output.message.content[0].text' --output text >/dev/null 2>"$DEMO/bedrock-check.log"; then
    ok "Bedrock answers: the Claude models are enabled"
  else
    warn "Bedrock refused: $(tail -1 "$DEMO/bedrock-check.log")"
    warn "Turn the models on: AWS console → Amazon Bedrock ($REGION) → Model catalog → Claude Sonnet 4.5 and"
    warn "Claude Haiku 4.5 → submit Anthropic's use-case form if asked. Then run: ./scripts/demo-aws.sh check"
    return 0
  fi
  next "./scripts/demo-aws.sh prepare your-email@example.com 'APPCONFIG_LAYER_ARN'   (see docs/DEMO-SETUP.md, step 3)"
}

step_prepare() {
  local email="${1:-}" layer="${2:-}"
  [ -n "$email" ] && [ -n "$layer" ] || die "Usage: ./scripts/demo-aws.sh prepare your-email@example.com 'arn:aws:lambda:$REGION:…:layer:AWS-AppConfig-Extension:NNN'"
  [[ "$layer" == arn:aws:lambda:$REGION:*:layer:AWS-AppConfig-Extension* ]] || die "That doesn't look like the $REGION AppConfig extension ARN (it must start with arn:aws:lambda:$REGION:)."
  need ACCOUNT "Run the login step first."
  say "3/8 prepare: storage for Terraform, the demo settings, and the AppConfig extension"
  save EMAIL "$email"

  save BUCKET "bwr-dev-tfstate-$ACCOUNT"
  if aws s3api head-bucket --bucket "$BUCKET" 2>/dev/null; then
    ok "State bucket $BUCKET already exists"
  else
    if [ "$REGION" = "us-east-1" ]; then
      aws s3api create-bucket --bucket "$BUCKET" >/dev/null
    else
      aws s3api create-bucket --bucket "$BUCKET" --create-bucket-configuration LocationConstraint="$REGION" >/dev/null
    fi
    aws s3api put-bucket-versioning --bucket "$BUCKET" --versioning-configuration Status=Enabled
    aws s3api put-bucket-encryption --bucket "$BUCKET" --server-side-encryption-configuration \
      '{"Rules":[{"ApplyServerSideEncryptionByDefault":{"SSEAlgorithm":"aws:kms"},"BucketKeyEnabled":true}]}'
    aws s3api put-public-access-block --bucket "$BUCKET" --public-access-block-configuration \
      BlockPublicAcls=true,IgnorePublicAcls=true,BlockPublicPolicy=true,RestrictPublicBuckets=true
    ok "Made the private, encrypted bucket $BUCKET (Terraform's record of what it built)"
  fi

  jq '.quotas = {"per_user_daily": 10, "per_repo_daily": 20, "per_org_daily": 30}' \
    "$REPO_DIR/infra/modules/flags/flags.default.json" > "$DEMO/flags.json"
  ok "Demo limits: 10 reviews a day per person, 20 per repo, 30 in total"

  rm -rf "$DEMO/appconfig-extension"; mkdir -p "$DEMO/appconfig-extension"
  curl -fsSL -o "$DEMO/appconfig-extension.zip" \
    "$(aws lambda get-layer-version-by-arn --arn "$layer" --query Content.Location --output text)"
  unzip -oq "$DEMO/appconfig-extension.zip" -d "$DEMO/appconfig-extension"
  rm -f "$DEMO/appconfig-extension.zip"
  [ -d "$DEMO/appconfig-extension/extensions" ] || die "The download didn't contain the extension. Check the ARN."
  ok "Downloaded the AppConfig extension (makes the kill switch and the limits work)"

  write_tfvars
  ok "Wrote the demo's Terraform settings to $DEMO/demo.tfvars"
  next "./scripts/demo-aws.sh deploy   (takes 30-45 minutes)"
}

step_deploy() {
  need BUCKET "Run the prepare step first."
  say "4/8 deploy: build the reviewer in your AWS account"
  info "This creates about 100 AWS resources in $ACCOUNT ($REGION): network, webhook, queues, Step Functions,"
  info "one Lambda per agent, database, alarms. It costs about \$1 a day until you run the teardown step."
  confirm "Build it?"
  write_tfvars
  tf_init

  info "Creating the image registry and the data key first (about 1 minute) …"
  tf_apply -target=module.data.aws_ecr_repository.images -target=module.data.aws_kms_key.data

  local ecr tag digest
  ecr="$(tf output -raw ecr_repository_url)"
  aws ecr get-login-password | docker login --username AWS --password-stdin "${ecr%%/*}" >/dev/null
  ok "Docker is logged in to your registry"

  tag="demo-$(date +%Y%m%d-%H%M%S)"
  info "Building the reviewer's image and uploading it (10-20 minutes on an Apple Silicon Mac) …"
  docker buildx build "$REPO_DIR" --platform linux/amd64 --provenance=false \
    --build-context appconfig-extension="$DEMO/appconfig-extension" \
    --tag "$ecr:$tag" --push --progress=plain 2>&1 | tee "$DEMO/docker-build.log" \
    | awk '/^#[0-9]+ \[/ && !seen[$0]++ {sub(/^#[0-9]+ /, ""); printf "    %s\n", substr($0, 1, 100); fflush()}' \
    || { tail -30 "$DEMO/docker-build.log"; die "The image build failed (full log: $DEMO/docker-build.log)."; }
  digest="$(aws ecr describe-images --repository-name "${ecr##*/}" --image-ids imageTag="$tag" \
    --query 'imageDetails[0].imageDigest' --output text)"
  printf '{"image_uri": "%s@%s"}\n' "$ecr" "$digest" > "$DEMO/images.tfvars.json"
  ok "Image uploaded: $tag"

  info "Creating everything else (10-15 minutes) …"
  tf_apply
  save WEBHOOK_URL "$(tf output -raw webhook_url)"
  ok "The reviewer is live at $WEBHOOK_URL"
  info "(Running deploy again later is safe: it uploads the current code and changes only what differs.)"
  info "AWS will email $EMAIL to confirm the alarm address: click the link in that email."
  next "./scripts/demo-aws.sh make-app"
}

step_make_app() {
  need WEBHOOK_URL "Run the deploy step first."
  local name="${1:-bandwidth-reviewer-dev}"
  say "5/8 make-app: create the GitHub App (the bot account)"
  save APP_NAME "$name"
  mkdir -p "$DEMO/app"
  jq --arg n "$name" --arg u "$WEBHOOK_URL" --arg r "$PRODUCT_URL" \
    '.name=$n | .hook_attributes.url=$u | .url=$r | .redirect_url=$r' \
    "$REPO_DIR/github-app/manifest.json" > "$DEMO/app/manifest.json"
  printf '<!doctype html><meta charset="utf-8"><title>Create the App</title>
<p>Signed in to GitHub as rishyendra333? Click the button, then "Create GitHub App" on GitHub'"'"'s page.</p>
<form action="https://github.com/settings/apps/new?state=bwr" method="post">
<input type="hidden" name="manifest" value=%s><button type="submit">Create the %s App</button></form>\n' \
    "'$(cat "$DEMO/app/manifest.json")'" "$name" > "$DEMO/app/make-app.html"
  open "$DEMO/app/make-app.html"
  ok "Opened a page in your browser with one button"
  info "After you create the App, GitHub opens the repo page. The address bar ends in ?code=XXXXXXXX&state=bwr."
  info "Copy the XXXXXXXX part (between code= and &). It works for one hour, once."
  next "./scripts/demo-aws.sh finish-app XXXXXXXX"
}

step_finish_app() {
  need WEBHOOK_URL "Run the deploy step first."
  local code="${1:-}" app="$SECRETS/app.json"
  say "6/8 finish-app: hand the App's ID, private key and webhook secret to AWS"
  umask 077
  if [ -n "$code" ]; then
    curl -fsS -X POST "https://api.github.com/app-manifests/$code/conversions" > "$app" \
      || { rm -f "$app"; die "GitHub didn't accept the code (it works once, for one hour). Run make-app again for a new App, or delete the App first."; }
  fi
  [ -s "$app" ] && jq -e .id "$app" >/dev/null || die "Usage: ./scripts/demo-aws.sh finish-app CODE"
  save APP_ID "$(jq -r .id "$app")"
  save APP_NAME "$(jq -r .slug "$app")"
  ok "App $APP_NAME (ID $APP_ID). Its secrets are in $SECRETS until this step finishes"

  write_tfvars
  info "Telling AWS the App ID (about 1 minute) …"
  tf_apply

  local ssl key_id w
  ssl="$(openssl3)"
  key_id="$(tf output -raw github_app_key_id)"
  w="$(mktemp -d "$SECRETS/import.XXXX")"
  jq -r .pem "$app" > "$w/app.pem"
  "$ssl" pkcs8 -topk8 -inform PEM -outform DER -nocrypt -in "$w/app.pem" -out "$w/key.der"
  aws kms get-parameters-for-import --key-id "$key_id" --wrapping-algorithm RSA_AES_KEY_WRAP_SHA_256 \
    --wrapping-key-spec RSA_4096 --output json > "$w/params.json"
  jq -r .PublicKey "$w/params.json" | base64 -d > "$w/wrap.der"
  jq -r .ImportToken "$w/params.json" | base64 -d > "$w/token.bin"
  "$ssl" rand -out "$w/aes.bin" 32
  "$ssl" enc -id-aes256-wrap-pad -K "$(xxd -p -c 64 "$w/aes.bin")" -iv A65959A6 -in "$w/key.der" -out "$w/material.wrapped"
  "$ssl" pkeyutl -encrypt -in "$w/aes.bin" -out "$w/aes.wrapped" -inkey "$w/wrap.der" -keyform DER -pubin \
    -pkeyopt rsa_padding_mode:oaep -pkeyopt rsa_oaep_md:sha256 -pkeyopt rsa_mgf1_md:sha256
  cat "$w/aes.wrapped" "$w/material.wrapped" > "$w/wrapped.bin"
  aws kms import-key-material --key-id "$key_id" --encrypted-key-material "fileb://$w/wrapped.bin" \
    --import-token "fileb://$w/token.bin" --expiration-model KEY_MATERIAL_DOES_NOT_EXPIRE >/dev/null
  aws kms get-public-key --key-id "$key_id" --query PublicKey --output text | base64 -d \
    | "$ssl" pkey -pubin -inform DER -outform PEM > "$w/kms.pub"
  "$ssl" pkey -in "$w/app.pem" -pubout | diff -q - "$w/kms.pub" >/dev/null \
    || die "The key in AWS doesn't match the App's key. Nothing was deleted; tell Claude what happened."
  ok "Private key imported into AWS KMS, and checked: it matches"

  aws secretsmanager put-secret-value --secret-id "$(tf output -raw webhook_secret_arn)" \
    --secret-string "$(jq -c '{current: .webhook_secret, previous: ""}' "$app")" >/dev/null
  ok "Webhook secret stored in AWS Secrets Manager"

  rm -P "$w"/* "$app" 2>/dev/null || rm -f "$w"/* "$app"
  rmdir "$w"
  ok "Deleted the local copies: AWS holds the only ones now"
  info "Now install the App: open https://github.com/settings/apps/$APP_NAME/installations → Install next to"
  info "rishyendra333 → Only select repositories → blast-radius-demo → Install. The page you land on has an"
  info "address ending in /installations/12345678. Copy that number."
  next "./scripts/demo-aws.sh allow 12345678"
}

step_allow() {
  local id="${1:-}"
  [[ "$id" =~ ^[0-9]+$ ]] || die "Usage: ./scripts/demo-aws.sh allow INSTALLATION_NUMBER"
  need APP_ID "Run the finish-app step first."
  say "7/8 allow: let that installation use the bot"
  save INSTALL_ID "$id"
  write_tfvars
  tf_apply
  ok "Installation $id is on the allow-list; any other is rejected"
  gh variable set BWR_ENABLED --body false -R "$DEMO_REPO" >/dev/null
  ok "Turned off the GitHub Actions stand-in in $DEMO_REPO, so each comment gets one review, not two"
  next "./scripts/demo-aws.sh prs"
}

step_prs() {
  say "8/8 prs: open three demo pull requests in $DEMO_REPO"
  local spec base head title url
  for spec in "main|fixture/security-hardcoded-secret|Add the carrier client" \
              "main|fixture/signature|get_customer takes a region" \
              "fixture-base/infra|fixture/infra-nat-gateway|Add a NAT gateway"; do
    IFS='|' read -r base head title <<<"$spec"
    url="$(gh pr list -R "$DEMO_REPO" --head "$head" --state open --json url --jq '.[0].url // empty')"
    [ -n "$url" ] || url="$(gh pr create -R "$DEMO_REPO" --base "$base" --head "$head" --title "$title" --body "Demo PR for the Bandwidth Reviewer.")"
    ok "$title: $url"
  done
  info "On any of them, comment:  @${APP_NAME:-bandwidth-reviewer-dev} review"
  info "Within about 10 seconds a status comment appears; a few minutes later, the review."
  next "if nothing happens, ./scripts/demo-aws.sh status"
}

step_reset_pr() {
  local pr="${1:-}" repo="$DEMO_REPO" table="bwr-dev-state" bot
  [[ "$pr" =~ ^[0-9]+$ ]] || die "Usage: ./scripts/demo-aws.sh reset-pr PR_NUMBER"
  need APP_NAME "Run the finish-app step first."
  bot="$APP_NAME[bot]"
  say "reset-pr: make PR #$pr look unreviewed, so the next comment gets a full first review"
  info "Deletes the bot's comments and every '@bandwidth-reviewer…' / '@$APP_NAME …' comment on PR #$pr, and the"
  info "bot's memory of the PR."
  info "The bot's earlier review summaries stay: GitHub doesn't allow deleting a submitted review."
  confirm "Reset PR #$pr in $repo?"

  local n=0 id
  for id in $(gh api --paginate "repos/$repo/issues/$pr/comments" \
      --jq ".[] | select(.user.login == \"$bot\" or (.body | startswith(\"@bandwidth-reviewer\")) or (.body | startswith(\"@$APP_NAME\"))) | .id"); do
    gh api -X DELETE "repos/$repo/issues/comments/$id" >/dev/null && n=$((n + 1))
  done
  ok "Deleted $n comments (status comments and review requests)"
  n=0
  for id in $(gh api --paginate "repos/$repo/pulls/$pr/comments" --jq ".[] | select(.user.login == \"$bot\") | .id"); do
    gh api -X DELETE "repos/$repo/pulls/comments/$id" >/dev/null && n=$((n + 1))
  done
  ok "Deleted $n inline comments"

  # The bot's records for this PR: per-PR history, posted findings, the "already reviewed" claim, and runs.
  local keys
  keys="$(aws dynamodb scan --table-name "$table" --output json \
    --filter-expression '(pk = :repo AND begins_with(sk, :prs)) OR (pk = :repo AND begins_with(sk, :fp) AND pr = :n) OR begins_with(pk, :claim) OR (begins_with(pk, :run) AND pr = :n)' \
    --expression-attribute-values "{\":repo\":{\"S\":\"REPO#$repo\"},\":prs\":{\"S\":\"PR#$pr#\"},\":fp\":{\"S\":\"FP#\"},\":n\":{\"N\":\"$pr\"},\":claim\":{\"S\":\"CLAIM#$repo#$pr#\"},\":run\":{\"S\":\"RUN#\"}}" \
    --projection-expression 'pk, sk' | jq -c '.Items[]')"
  n=0
  while IFS= read -r k; do
    [ -n "$k" ] || continue
    aws dynamodb delete-item --table-name "$table" --key "$k" && n=$((n + 1))
  done <<<"$keys"
  ok "Cleared $n of the bot's records for PR #$pr"
  next "comment on PR #$pr:  @$APP_NAME review"
}

step_status() {
  say "status"
  [ -f "$SETTINGS" ] && sed 's/^/  /' "$SETTINGS" || info "Nothing set up yet."
  [ -n "${APP_NAME:-}" ] && printf '\n  \033[1mTo trigger a review, comment exactly:  @%s review\033[0m\n' "$APP_NAME"
  info "(A comment that names a different bot is ignored without a reply.)"
  if [ -n "${BUCKET:-}" ] && [ -d "$TF_DATA_DIR" ]; then
    local sm
    sm="$(tf output -raw state_machine_arn 2>/dev/null || true)"
    if [ -n "$sm" ]; then
      say "Latest reviews (Step Functions runs)"
      aws stepfunctions list-executions --state-machine-arn "$sm" --max-results 5 \
        --query 'executions[].[startDate,status,name]' --output text | sed 's/^/  /'
    fi
  fi
  info "Webhook deliveries: https://github.com/settings/apps/${APP_NAME:-bandwidth-reviewer-dev}/advanced"
}

step_teardown() {
  need BUCKET "Nothing to tear down: the prepare step never ran."
  say "teardown: delete everything the demo created in AWS"
  confirm "This deletes the reviewer from account $ACCOUNT. Delete it?"
  tf_init
  local ecr repo secret ids
  ecr="$(tf output -raw ecr_repository_url 2>/dev/null || true)"
  secret="$(tf output -raw webhook_secret_arn 2>/dev/null || true)"
  if [ -n "$ecr" ]; then
    repo="${ecr##*/}"
    ids="$(aws ecr list-images --repository-name "$repo" --query 'imageIds' --output json 2>/dev/null || echo '[]')"
    [ "$ids" != "[]" ] && aws ecr batch-delete-image --repository-name "$repo" --image-ids "$ids" >/dev/null
    ok "Deleted the images in the registry"
  fi
  info "Deleting the AWS resources (10-15 minutes) …"
  var_files
  tf destroy -input=false -auto-approve "${VARS[@]}" 2>&1 | progress "$DEMO/terraform-destroy.log" \
    || { tail -30 "$DEMO/terraform-destroy.log"; die "terraform destroy failed (full log: $DEMO/terraform-destroy.log). Run teardown again."; }
  ok "AWS resources deleted"
  [ -n "$secret" ] && aws secretsmanager delete-secret --secret-id "$secret" --force-delete-without-recovery >/dev/null 2>&1 || true
  [ -n "$ecr" ] && docker logout "${ecr%%/*}" >/dev/null 2>&1 || true
  ok "Docker logged out of the registry"

  local versions
  versions="$(aws s3api list-object-versions --bucket "$BUCKET" --output json \
    --query '{Objects: [Versions[], DeleteMarkers[]][][].{Key: Key, VersionId: VersionId}}' 2>/dev/null || echo '{}')"
  if [ "$(jq '.Objects | length' <<<"$versions" 2>/dev/null || echo 0)" -gt 0 ]; then
    aws s3api delete-objects --bucket "$BUCKET" --delete "$versions" >/dev/null
  fi
  aws s3api delete-bucket --bucket "$BUCKET" 2>/dev/null && ok "Deleted the state bucket" || warn "Couldn't delete $BUCKET; empty and delete it in the S3 console."

  gh variable set BWR_ENABLED --body true -R "$DEMO_REPO" >/dev/null && ok "Turned the GitHub Actions stand-in back on"

  say "Three things to do by hand"
  info "1. Delete the App: https://github.com/settings/apps/${APP_NAME:-bandwidth-reviewer-dev}/advanced → Delete GitHub App"
  info "2. Delete the access key: AWS console → IAM → Users → your login (or your name at the top right) → Security credentials → Deactivate → Delete"
  info "3. Delete the demo folder:  rm -rf ~/bwr-demo"
  echo
}

case "${1:-}" in
  setup)      step_setup ;;
  login)      step_login ;;
  check)      step_check ;;
  prepare)    shift; step_prepare "$@" ;;
  deploy)     step_deploy ;;
  make-app)   shift; step_make_app "$@" ;;
  finish-app) shift; step_finish_app "$@" ;;
  allow)      shift; step_allow "$@" ;;
  prs)        step_prs ;;
  status)     step_status ;;
  reset-pr)   shift; step_reset_pr "$@" ;;
  teardown)   step_teardown ;;
  *) sed -n '2,12p' "$0" | sed 's/^# \{0,1\}//'; exit 1 ;;
esac
