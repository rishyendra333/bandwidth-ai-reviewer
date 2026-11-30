# Bandwidth AI Code Reviewer

> **New here?** Read [HANDOFF.md](HANDOFF.md) (status and next steps), then [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)
> (how it works and why). Using an AI assistant? It should read [AGENTS.md](AGENTS.md) first.

A private GitHub App that reviews a pull request when someone with write access comments `@bandwidth-reviewer review`.
- **What it does:** runs specialist agents on Amazon Bedrock in Bandwidth's own AWS account, and posts one review with inline comments.
- **What it doesn't do:** run on its own, block a merge, approve or rewrite a PR.

Five agents, all equal: each one runs whenever it applies to the PR. None is the "main" agent or outranks another. A plain-code orchestrator, not a model, picks them and merges their findings into one review.

| Agent | Catches | Aliases |
| --- | --- | --- |
| `blast-radius` | Callers, importers, contract clients and config outside the diff that a change breaks | `impact` |
| `conventions` | Violations of the team's numbered conventions, learned from past reviews (`@bandwidth-reviewer learn`) | `style` |
| `infra` | Terraform, CDK and CloudFormation changes that move cost; N+1 queries, missing pagination and timeouts, blocking calls | `perf`, `cost` |
| `security` | Hard-coded secrets, SQL built from strings, unsafe deserialization, endpoints missing the repo's auth check | `sec` |
| `tests` | New or changed logic that no test reaches, with a generated test for the most important gap | `test-gaps` |

```text
@bandwidth-reviewer review                   every agent that applies to this PR
@bandwidth-reviewer review security tests    just these
@bandwidth-reviewer review all               every enabled agent
@bandwidth-reviewer review --full            review again; only new findings are posted
@bandwidth-reviewer cancel | status | learn | help
@bandwidth-reviewer dismiss wrong|wontfix    (reply on a finding)
```

## Try it now, with no keys

```bash
uv sync --group dev
uv run bwr grammars                           # tree-sitter grammars, once
uv run python scripts/demo.py                 # one PR through the whole pipeline: webhook → review posted
uv run pytest -q                              # all tests, offline
```

`scripts/demo.py` runs the real handlers against moto (S3, DynamoDB, SQS) and a fake GitHub:

```text
ingress → dispatcher → Step Functions (simulated) → fetch → prepare → 5 agents → aggregate → post
```

It prints the status comment, the check run, the review summary and every inline comment. Without a key, agents post only their rule-based findings and say what didn't run.

To review any local repo, run `bwr review`. It never posts:

```bash
uv run bwr review --repo-path ../blast-radius-demo --base origin/main --head origin/fixture/signature --all
uv run bwr review ... --out review.json      # bwr.review/v1, the eval contract
```

With a Bedrock key set in your own terminal, see [docs/TESTING.md](docs/TESTING.md).

## How it works

```text
GitHub ─► API Gateway ─► Ingress λ ─► SQS ─► Dispatcher λ ─► Step Functions
            status comment + check run ◄─┘      Fetch → Prepare → Map(agent λ × N, Progress) → Aggregate → Post
Agents run in a VPC with no internet; only the token broker can sign as the App (key in KMS).
```

| Folder | What's in it |
| --- | --- |
| [`agents/`](agents/) | One folder per agent: `manifest.yaml`, `prompt.md`, `agent.py`, `rules/`, `tests/`, `eval.yaml`, `README.md` |
| [`src/bwr/`](src/bwr/) | Platform: schemas, run bundle, agent SDK (loop, judge, verify, tools, masking, record/replay), registry and router (the orchestrator), findings pipeline and renderer, `bwr` CLI |
| [`src/bwr/code/`](src/bwr/code/) | Code knowledge every agent shares: git object reads, the diff, the tree-sitter code graph, changed-symbol detection |
| [`src/bwr/github/`](src/bwr/github/) | Webhook verification, commands, App auth (KMS signer), REST/GraphQL client, status comment, review posting |
| [`src/bwr/aws/`](src/bwr/aws/) | The 14 Lambda handlers, DynamoDB/S3/AppConfig helpers, the token broker, and `local.py` (the offline pipeline) |
| [`infra/`](infra/) | Terraform: modules for network, ingress, github, pipeline, agent, knowledge, data, observability and flags; `envs/dev` and `envs/prod`. One agent module per `agents/*/manifest.yaml` |
| [`github-app/`](github-app/) | The App manifest: private, with only the permissions in spec 4.2 |
| [`docs/`](docs/) | Spec, plan, review record, acceptance testing, and the guides below |

## Guides

| To | Read |
| --- | --- |
| Take over the project | [HANDOFF.md](HANDOFF.md) |
| Understand how it works and why | [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md), then the full [docs/production-spec.md](docs/production-spec.md) |
| Find any doc | [docs/README.md](docs/README.md) |
| Test it yourself, with and without keys | [docs/TESTING.md](docs/TESTING.md) |
| Install the App and deploy to AWS | [docs/INSTALL.md](docs/INSTALL.md), [infra/README.md](infra/README.md) |
| Operate it: alarms, rollbacks, rotations | [docs/RUNBOOK.md](docs/RUNBOOK.md) |
| Review security and data handling | [docs/SECURITY.md](docs/SECURITY.md) |
| Add an agent | [docs/ADDING-AN-AGENT.md](docs/ADDING-AN-AGENT.md) |
| See the Lambda and Step Functions contract | [docs/pipeline-contract.md](docs/pipeline-contract.md) |
| Run a live demo on AWS | [docs/DEMO-SETUP.md](docs/DEMO-SETUP.md) |
| Improve review quality | [docs/quality-plan.md](docs/quality-plan.md) |

## Related repos

| Repo | Role |
| --- | --- |
| [bandwidth-reviewer-evals](https://github.com/rishyendra333/bandwidth-reviewer-evals) | The eval pipeline: 671 cases, the runner, an LLM judge and the release gate. It runs this product through `bwr review` (reviewers `bwr`, `bwr-replay`, `bwr-rules`). Kept separate so agents are never tuned on their own test data |
| [blast-radius-demo](https://github.com/rishyendra333/blast-radius-demo) | A mock messaging service with 27 `fixture/*` PRs covering all five agents (13 blast-radius, 5 security, 3 each for tests, conventions and infra; 5 of the 27 are clean PRs that must get no comments). The test bed for CI's per-agent fixture checks, the evals' smoke set and the live demo |

Clone all three into one folder. Each finds the others there.
