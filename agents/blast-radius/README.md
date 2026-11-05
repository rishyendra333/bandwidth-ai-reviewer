# Blast-radius agent

Finds **code outside a pull request's diff that the PR can break**, such as:
- callers of a changed function
- importers of a renamed symbol
- clients of a removed API field
- config that names a handler

It posts inline findings on the changed lines, plus a summary of who depends on what changed. It's one of the five agents in the [production spec](../../docs/production-spec.md), and the one that exists today.

- Design: [docs/spec.md](docs/spec.md). Plan: [docs/implementation-plan.md](docs/implementation-plan.md). Both are from October, before the multi-agent spec; where they differ, the production spec wins.
- Deferred work: [TODOS.md](TODOS.md). Working on the code: [CONTRIBUTING.md](CONTRIBUTING.md). Installing it on another repo: [INSTALL.md](INSTALL.md).

## Quickstart (no AWS needed)

Needs `git` and [`uv`](https://docs.astral.sh/uv/). [blast-radius-demo](https://github.com/rishyendra333/blast-radius-demo) must be cloned next to this repo; it holds the mock service and the 13 `fixture/*` branches.

```bash
make setup                               # dependencies and tree-sitter grammars
make fixtures                            # fetch the fixture/* branches into ../../../blast-radius-demo
make run FIXTURE=signature LLM=0         # rules and impact summary for main..fixture/signature
make run FIXTURE=rounding BEDROCK=fake   # full agent flow, replaying a recorded model transcript
make test                                # 69 tests (17 skip if blast-radius-demo isn't next to this repo)
make lint                                # ruff
```

`BWR_REPO` sets the repo to review. It defaults to the sibling `blast-radius-demo`.

## With Bedrock

Set `AWS_BEARER_TOKEN_BEDROCK` (or `AWS_PROFILE`) in your own terminal. Then:
- `make doctor` checks credentials and model access.
- `make run FIXTURE=rounding` runs a real review.
- `make eval` runs this agent's own small eval.

The full eval pipeline is in [bandwidth-reviewer-evals](https://github.com/rishyendra333/bandwidth-reviewer-evals).

Without credentials, `make doctor` marks the credentials line ❌ and skips the model check.

**Files local runs write, all in this folder:**
- `run-log.json`: the full run log. `--log` changes the path.
- `failure.json`: what failed and how to fix it. Written only when a run fails.
- `graph.sqlite`: the code graph from `make index`.

All three are gitignored and safe to delete.

## How it works

1. **Builds a code graph** of the repo with tree-sitter. It works for any language with a grammar, with no per-language code.
2. **Works out what changed and how:** which functions, methods, types and contracts were removed, renamed or moved, or changed signature, behavior or contract.
3. **Walks the graph to find callers the PR didn't update.** It goes 1 level for signature and name changes, and up to 3 levels for behavior changes. It stops at shared helpers ("hubs") and at entry points.
4. **Flags certain breaks with plain rules,** with no AI:
   - a removed or renamed name that's still in use
   - a Python call that no longer fits a new signature
   - a contract field that clients still read
5. **Asks a Bedrock model, with read-only tools, to judge behavior changes** ("does this caller still work?").

Each comment says whether it came from a rule (certain) or from the model (with a confidence score).

**Limits:**
- It covers one repo only.
- It can miss dynamic calls: reflection, string dispatch, dependency injection.
- When names repeat, name matching can link the wrong function.

## Live demo on GitHub

The [blast-radius-demo](https://github.com/rishyendra333/blast-radius-demo) repo runs this agent on its PRs through `.github/workflows/ai-review.yml`. That workflow checks out this repo, so blast-radius-demo needs two Actions secrets:
- `AWS_BEARER_TOKEN_BEDROCK`
- `REVIEWER_REPO_TOKEN`: a fine-grained token with read-only Contents access to `bandwidth-ai-reviewer`

Then open a PR from any `fixture/*` branch and comment `@bandwidth-reviewer review`.

## Troubleshooting

- **No reaction after commenting:** check each of these:
  - Only owners, members and collaborators can trigger a review.
  - The comment must start with `@bandwidth-reviewer`.
  - The repo variable `BLAST_RADIUS_ENABLED` must not be `false`.
  - The workflow file must be on the default branch.
- **The workflow fails at "Check out the reviewer":** `REVIEWER_REPO_TOKEN` is missing, or it can't read `bandwidth-ai-reviewer`.
- **"Model access denied":**
  - Add the `AWS_BEARER_TOKEN_BEDROCK` secret, or an IAM key pair.
  - Check `AWS_REGION`.
  - Enable the model in Bedrock.
  - `model: none` in the config gives rule-based findings only.
- **"Already reviewed":** comment `@bandwidth-reviewer review --rerun`.
