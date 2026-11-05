# Bandwidth AI Code Reviewer

A GitHub App that reviews pull requests when someone comments `@bandwidth-reviewer review`. It only posts comments. It never blocks a merge, never rewrites a PR and never runs on its own. Five specialist agents do the reviewing: security, tests, conventions, blast radius, and infra (performance and cost). It runs on Bandwidth's AWS account, using Bedrock.

| Folder | What's in it | Status |
| --- | --- | --- |
| [`docs/`](docs/) | Production spec, 7-day plan, the review record behind them, and acceptance testing | Spec v3, reviewed |
| [`agents/blast-radius/`](agents/blast-radius/) | The blast-radius agent: tree-sitter code graph, change detection, impact walk, rule checks and a Bedrock Converse loop | Working prototype, 69 tests |
| `agents/<others>/`, the App, the AWS pipeline, Terraform | The rest of the product | Not built yet ([plan](docs/production-plan.md)) |

## Related repos

| Repo | Role |
| --- | --- |
| [bandwidth-reviewer-evals](https://github.com/rishyendra333/bandwidth-reviewer-evals) | The eval pipeline (657 cases, runner, LLM judge, release gate). Kept separate so the reviewer is never tuned on its own test data |
| [blast-radius-demo](https://github.com/rishyendra333/blast-radius-demo) | A small mock messaging service, plus 13 `fixture/*` branches with planted blast-radius changes. The agent's fixture tests and the evals' smoke set run against it, and its PRs are where the live demo runs |

Clone all three into one folder. Each looks for the others there:

```
COMP 523/
  bandwidth-ai-reviewer/      this repo
  bandwidth-reviewer-evals/
  blast-radius-demo/
```

## Start here

| To | Read |
| --- | --- |
| Understand the product | [docs/production-spec.md](docs/production-spec.md) |
| See the schedule to the Nov 13 handoff | [docs/production-plan.md](docs/production-plan.md) |
| See why each design decision was made | [docs/production-spec-review.md](docs/production-spec-review.md) |
| Run the blast-radius agent | [agents/blast-radius/README.md](agents/blast-radius/README.md) |
| Measure a reviewer | bandwidth-reviewer-evals' README and RUNBOOK |

No-key quickstart for the agent:

```sh
cd agents/blast-radius
make setup       # uv sync and tree-sitter grammars
make fixtures    # fetch the fixture branches into ../../../blast-radius-demo
make test lint   # 69 tests, all offline
make run FIXTURE=rounding FLAGS=--no-llm   # print a rules-only review of one fixture PR
```

To review a repo other than the sibling `blast-radius-demo`, set `BWR_REPO` to that repo's path.
