# Install the blast radius reviewer on a repo

About 15 minutes. The reviewer runs as a GitHub Actions job when someone comments on a PR.

## 1. Copy two files into your repo, and add a token

- `.github/workflows/ai-review.yml` from [blast-radius-demo](https://github.com/rishyendra333/blast-radius-demo). It checks out `bandwidth-ai-reviewer` and runs `agents/blast-radius` against your repo, so the reviewer code isn't copied.
- `.github/bandwidth-reviewer.yml` (config; edit it in step 3)
- An Actions secret `REVIEWER_REPO_TOKEN`: a fine-grained token with read-only **Contents** access to `bandwidth-ai-reviewer`

The workflow and config must be on the **default branch**; the reviewer never reads either from a PR.

## 2. Give it Bedrock access

In the repo: **Settings → Secrets and variables → Actions**.

| Kind | Name | Value |
| --- | --- | --- |
| Secret | `AWS_BEARER_TOKEN_BEDROCK` | A Bedrock API key (Bedrock console → API keys). Short-term keys expire in ≤ 12 hours |
| or secrets | `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY` | An IAM user or role allowed only `bedrock:InvokeModel` |
| Variable (optional) | `AWS_REGION` | Default `us-west-2` |
| Variable (optional) | `MODEL_ID` | Overrides `model` in the config |
| Variable (optional) | `BLAST_RADIUS_ENABLED` | Set to `false` to turn the reviewer off without a commit |

Check the model supports tool use: in AWS CloudShell, or locally with credentials,
`cd bandwidth-ai-reviewer/agents/blast-radius && make setup && BWR_REPO=/path/to/your/repo make doctor`.

Without Bedrock, set `model: none`: you still get rule-based findings and the impact summary.

## 3. Tune the config

```yaml
model: openai.gpt-oss-120b-1:0
reviewers:
  blast-radius:
    min_confidence: 0.75          # raise to post fewer, surer findings
    hub_threshold: 20             # helpers with more callers than this are summarized, not expanded
    entry_points: ["src/api/**"]  # files whose top-level functions are user-facing
    contract_globs: ["openapi/**/*.yaml"]
    checks:
      arity-mismatch: on          # turn off any rule with "off"
ignore_paths: ["**/generated/**"]
max_comments: 8
```

Every key is documented in [docs/spec.md → Configuration](docs/spec.md). Try changes locally before merging
them: `make run FIXTURE=... CONFIG=path/to/new.yml` or `python -m blast_radius run --head <branch> --config <file>`.

## 4. Use it

Comment `@bandwidth-reviewer review` on a PR. 👀 means it started; a review appears in about a minute or two;
🚀 means done. `@bandwidth-reviewer help` lists commands.

**Cost:** one review is one Actions job (1–3 minutes) and a few model calls (the run summary shows tokens and
an estimated cost). **Permissions:** the job token gets `contents: read`, `pull-requests: write`,
`issues: write`. PR code is read from git objects and never checked out or executed.
