# Testing it yourself

Four levels. Each one adds one thing you need:

| Level | Needs |
| --- | --- |
| 1 | Nothing |
| 2 | A Bedrock key |
| 3 | A Bedrock key and the eval repo |
| 4 | An AWS account and a GitHub org |

**Keys are typed in your own terminal or stored as GitHub secrets.** Never paste one into chat, a file in a repo, or an issue.

## 1. No keys (5 minutes)

```bash
cd bandwidth-ai-reviewer
uv sync --group dev && uv run python -m blast_radius grammars
uv run pytest -q                       # every suite: platform, five agents, AWS handlers (moto), GitHub (fake)
uv run python scripts/demo.py          # one PR through the whole pipeline; prints what GitHub would show
uv run bwr review --repo-path ../blast-radius-demo --base origin/main --head origin/fixture/signature --all
```

Without a model, every agent posts its rule-based findings. The summary says that the model step didn't run.

## 2. With a Bedrock key, on your machine

1. **Get a key.**
   1. In the AWS console, pick the Region (us-west-2 unless Bandwidth says otherwise).
   2. Open **Amazon Bedrock** → **Model catalog**.
   3. Check that you have access to a Sonnet-class and a Haiku-class Claude model.
   4. Go to **API keys** → **Generate short-term API key**. It expires within 12 hours.
2. **Set the key in your terminal:**
   ```bash
   export AWS_BEARER_TOKEN_BEDROCK=<paste the key here>
   export AWS_REGION=us-west-2
   ```
3. **If needed, point at your models.** The defaults are `anthropic.claude-sonnet-5-5` and `anthropic.claude-haiku-5-5`. Use the exact IDs or inference-profile IDs your account can call:
   ```bash
   export BWR_MODEL_SONNET=<model or inference profile id>
   export BWR_MODEL_HAIKU=<model or inference profile id>
   ```
4. **Check the setup:**
   ```bash
   uv run bwr doctor --live
   ```
   It calls each model once and checks that Bedrock invocation logging won't store prompts.
5. **Run real reviews:**
   ```bash
   uv run python scripts/demo.py --live
   uv run bwr review --repo-path ../blast-radius-demo --base origin/main --head origin/fixture/rounding --all
   ```
   `fixture/rounding` needs the model: it's a behavior change that only the model can judge.
6. **Record the model's answers** so tests and CI can replay them for free:
   ```bash
   uv run bwr review ... --record tests/transcripts
   uv run bwr review ... --replay tests/transcripts     # same output, no AWS
   ```

**Letting Claude run these for you.** Put the two `export` lines in a private file (for example `chmod 600 ~/.bwr-key`), and load it from `~/.zshrc`. Claude's shell then has the key without it ever appearing in chat. Remove the line when you're done.

## 3. The eval benchmark (needs the key)

Run this from `bandwidth-reviewer-evals`, with all three repos side by side:

```bash
uv run evals doctor --live
uv run evals run --reviewer bwr --set dry-run --label dry-bwr        # 10 cases: shows cost per review
uv run evals score runs/dry-bwr.jsonl
uv run evals run --reviewer bwr --set regression --runs 3 --label bwr
uv run evals judge runs/bwr.jsonl                                    # EVAL_JUDGE_MODEL: stronger than the reviewer
uv run evals gate baselines/smoke-bwr-rules.jsonl runs/bwr.jsonl
```

The full order, including the baselines, the judge audit and `calibrate`, is in that repo's `RUNBOOK.md`. Set an AWS Budgets alarm first.

## 4. Deployed: dev App and dev AWS account

Follow [INSTALL.md](INSTALL.md). In short:
1. Create the private dev App from `github-app/manifest.json`.
2. Bootstrap Terraform state and `terraform apply` in `infra/envs/dev`.
3. Import the App key into KMS, and set the webhook secret.
4. Install the App on a sandbox repo, such as a copy of `blast-radius-demo`.
5. Comment `@bandwidth-reviewer-dev review all` on a fixture PR.

After you deploy, run the checks in [RUNBOOK.md](RUNBOOK.md) under "After every deploy". They include proving that an agent function can't reach the internet.
