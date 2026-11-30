# Handoff

Nov 30, 2026. Read this first if you are taking over the Bandwidth AI Code Reviewer. It covers the two repos you
need: the product (`bandwidth-ai-reviewer`) and its evals (`bandwidth-reviewer-evals`).

## What this is

A private GitHub App. When someone with write access comments `@bandwidth-reviewer review` on a pull request, it
runs specialist review agents on Amazon Bedrock, in your own AWS account, and posts one review with inline comments.
It never runs on its own, never blocks a merge, and never approves or edits code.

## The two repos

Clone them side by side in one folder. The evals repo finds the product as a sibling.

| Repo | What it is | Start with |
| --- | --- | --- |
| `bandwidth-ai-reviewer` (this one) | The product: the agents, the shared platform, the GitHub App, the AWS handlers, Terraform | [README.md](README.md), [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) |
| `bandwidth-reviewer-evals` | Measures the product: about 670 cases, a runner, a scorer, an LLM judge and a release gate | its `README.md`, then `RUNBOOK.md` |

They're separate on purpose: the agents must never be tuned on their own test data.

## Status

**What works:**
- The whole pipeline runs offline: `scripts/demo.py` takes one PR from webhook to posted review, with fake GitHub and
  fake AWS. All tests pass with no keys.
- `bwr review` reviews any local git repo. It gives rule-based findings only with no Bedrock key, and adds model
  findings with one.
- The AWS side is fully in Terraform. [docs/INSTALL.md](docs/INSTALL.md) deploys it into your account and installs
  the App.
- The evals repo runs the product as a reviewer, scores each agent, and gates releases. This repo's CI runs the
  same gate for each agent.

**What's left:**
1. **Commit the open work.** Prompt changes and a few fixes in this repo, plus new cases in the evals repo, are in
   the working tree but not on GitHub yet. Run `git status` in each repo.
2. **Recall is low.** The reviewer misses most real issues in the benchmark, for structural reasons that prompt
   tuning can't fix. [docs/quality-plan.md](docs/quality-plan.md) explains why, and gives the plan.
3. **Not yet deployed to production.** Before that, the owning team has to settle the open questions in
   [docs/production-spec.md](docs/production-spec.md) section 14: account, Region, approved models, owners.

## Your first hour

```bash
git clone <org>/bandwidth-ai-reviewer
git clone <org>/bandwidth-reviewer-evals

cd bandwidth-ai-reviewer
uv sync --group dev
uv run bwr grammars                  # tree-sitter grammars, once
uv run pytest -q                     # all tests, offline, about 2 minutes
uv run python scripts/demo.py        # one PR through the whole pipeline
uv run bwr review --repo-path <any git repo> --base main --head <a branch> --all

cd ../bandwidth-reviewer-evals
uv sync --group dev --extra judge
uv run evals doctor                  # one ❌ for the missing Bedrock key is expected
uv run evals validate
uv run evals stats
```

The evals repo's fixture cases also expect `blast-radius-demo` cloned next to it. See its `README.md`.

Then read [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md). To run with a real model, see
[docs/TESTING.md](docs/TESTING.md).

## Changing the model

Agents don't name models directly. Each agent's `manifest.yaml` gives a model alias for each role:

```yaml
models: {judge: sonnet, screen: haiku, verify: sonnet}
```

`src/bwr/sdk/client.py` turns an alias into a Bedrock model ID (`resolve_model`). It looks in this order:
1. The environment variable `BWR_MODEL_<ALIAS>`, for example `BWR_MODEL_SONNET` or `BWR_MODEL_HAIKU`.
2. `DEFAULT_MODELS` in `src/bwr/sdk/client.py`.
3. The alias itself, used as a model ID. So a manifest can name a model ID directly, and `none` turns the model off
   for that role.

**On your machine,** set the variables in your terminal. Use the model or inference-profile IDs your account can
call:

```bash
export BWR_MODEL_SONNET=<model or inference profile id>
export BWR_MODEL_HAIKU=<model or inference profile id>
uv run bwr doctor --live            # calls each model once to check access
```

**In AWS,** Terraform sets the same variables on every agent function. To change them, edit
`infra/envs/<env>/terraform.tfvars`:
- `model_sonnet`, `model_haiku`: the IDs.
- `bedrock_inference_profile_arns` and `bedrock_foundation_model_arns`: what the functions may call. The IAM policy
  only allows these, so they must match the new IDs.

Then apply through the deploy workflow. To trial a new model first, follow "Model upgrade" in
[docs/RUNBOOK.md](docs/RUNBOOK.md): shadow it, re-run the evals, then switch.

**One agent, one role:** change that agent's `manifest.yaml`, for example `verify: haiku`, and bump its `version`.

**The evals** use their own variables: `EVAL_MODEL` for baselines and categorizing, and `EVAL_JUDGE_MODEL` for the
judge. Pick a judge model that's different from, and stronger than, the reviewer's. Otherwise precision numbers
aren't trustworthy.

## What to work on next

In order. The reasons are in [docs/quality-plan.md](docs/quality-plan.md).

1. **Commit the open work** and get CI green in both repos.
2. **Make the evals trustworthy:** drop expected issues whose lines aren't in the PR's final diff, re-categorize the
   labels with a model, and decide whether a finding in the summary (not inline) counts as caught.
3. **Let the agents see more:**
   - `conventions` should also read `AGENTS.md`, `CLAUDE.md` and `CONTRIBUTING.md`;
   - agent time budgets should start after the shared prep step;
   - the judge and the verifier should see the old code and the whole changed function.
4. **Widen security and infra:** add one model pass over the diff, so they aren't limited to what their rules catch.
5. **Calibrate each agent's confidence floor** with `evals calibrate`, then run a release gate.

## Before you start

| Item | Action |
| --- | --- |
| Repo ownership | Transfer both repos to the new owner's GitHub org. The checklist is in the evals repo's `HANDOFF.md` |
| Hard-coded owner (`rishyendra333/...`) in workflows and scripts | Replace it after the transfer. Find every copy with `grep -rn rishyendra333 . --exclude-dir=.git --exclude-dir=.venv` |
| `FIXTURES_TOKEN` (this repo's CI) | A read-only token for the fixture and eval repos. Without it, the per-agent fixture gates are skipped |
| Repository variables for the Terraform `plan` job (`AWS_REGION`, `AWS_PLAN_ROLE_ARN_DEV/_PROD`, `TF_STATE_BUCKET_DEV/_PROD`) | Not set, so `plan` is skipped on PRs. Set them once the AWS account exists. They're listed at the top of `.github/workflows/terraform.yml` |
| `REVIEWER_REPO_TOKEN`, `AWS_BEARER_TOKEN_BEDROCK` (evals repo) | See the evals repo's `HANDOFF.md` |
| CODEOWNERS teams (`@bandwidth/reviewer-*`) | Replace with the real owning team |
| Agent `owner` fields in `agents/*/manifest.yaml` | Name one person per agent |

Never put a key in a file, an issue, or a chat with an AI assistant. Type it in your own terminal.

## Gotchas

- CI's fixture gates skip quietly when `FIXTURES_TOKEN` isn't set, so a green CI doesn't mean fixtures passed.
- A second `review` on the same commit replies "nothing new". It's working as designed: it only posts new findings.
- Tree-sitter grammars aren't in git. Run `uv run bwr grammars` once per machine. `bwr doctor` says whether
  they're there.

## Working with an AI assistant

This repo is set up for Claude, Codex, Gemini, Cursor and others:
- [AGENTS.md](AGENTS.md) at the root is the shared brief: what the project is, the rules not to break, and how to run
  and check things.
- `CLAUDE.md` and `GEMINI.md` point to it.
- `agents/`, `src/bwr/`, `src/bwr/aws/`, `infra/` and `tests/` each have their own `AGENTS.md`.

Start a session with "Read AGENTS.md and HANDOFF.md, then …".

## Who to ask

- Product and evals: _name, contact_
- AWS and Terraform: _name, contact_
- Bandwidth sponsor: _name, contact_
