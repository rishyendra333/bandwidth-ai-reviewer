# Architecture: how it works and why

A short version of [production-spec.md](production-spec.md) for people and AI assistants new to the code. Read it
in one sitting. The spec has the details. The code has the final word.

## In one paragraph

A person comments `@bandwidth-reviewer review` on a pull request. GitHub sends a webhook to AWS. Plain code (no
model) decides which agents apply, fetches the PR as git objects, and prepares one read-only **bundle** of the
change. Each agent runs in its own Lambda, finds **candidates** with deterministic rules, asks a model to **judge**
them, and has a fresh model call **verify** anything the model came up with itself. A shared **findings pipeline**
checks every finding's evidence against the real code, filters, groups, ranks and caps them, and one review is
posted. A status comment and a check run show progress the whole time.

## The flow

```text
GitHub comment
  → API Gateway → Ingress λ        verify signature, route, return 200 fast
  → SQS → Dispatcher λ             permission, command, quotas, claim (no duplicate runs), status comment, check run
  → Step Functions (one execution per review, name = run ID)
       Fetch λ      outside the VPC: talks to GitHub, never parses code; writes git objects to S3
       Prepare λ    in the VPC: diff, changed symbols, config, applies_to per agent → run bundle in S3
       Map          one agent λ per agent, in parallel, in the VPC, no internet; a Progress step after each
       Aggregate λ  in the VPC: findings pipeline → review.json and contract.json
       Post λ       outside the VPC: one review, check completed, status edited, fixed threads resolved
  Finalizer λ        on failure or timeout: neutral check, clear message, claim freed
```

The same handlers run offline in `src/bwr/aws/local.py` against moto and a fake GitHub. That's what
`scripts/demo.py` and most tests use.

## Where the code is

| Path | Role |
| --- | --- |
| `src/bwr/models.py` | Shared schemas: `Finding`, `ReviewContext`, `FileDiff`, `AgentManifest`, `AgentResult`. Everything speaks these |
| `src/bwr/bundle.py` | The run bundle: the only way an agent reads code (git objects, no checkout) |
| `src/bwr/code/` | Shared code knowledge: git reads, the diff, the tree-sitter code graph, changed-symbol detection |
| `src/bwr/registry.py` | Agent registry and router: the orchestrator. Plain code |
| `src/bwr/agent.py` | `BaseAgent`: `applies_to()`, `candidates()`, `run()` |
| `src/bwr/sdk/` | Agent SDK: model clients (Bedrock Converse, fake, record, replay), tool loop, judge, verify, tools, secret masking |
| `src/bwr/findings/` | The findings pipeline (validate → verify evidence → … → cap → lint → render and sanitize) |
| `src/bwr/github/` | Webhook check, command parsing, App auth, client, status text, posting. Never parses PR code |
| `src/bwr/aws/` | One Lambda handler per function, DynamoDB/S3/AppConfig helpers, `local.py` |
| `src/bwr/cli.py` | `bwr review` (local, never posts), `doctor`, `grammars`, `validate`, `agents`, `new-agent` |
| `agents/<name>/` | One folder per agent: `manifest.yaml`, `prompt.md`, `agent.py`, `rules/`, `tests/`, `eval.yaml`, `README.md` |
| `infra/` | Terraform. One agent Lambda per `agents/*/manifest.yaml`, found automatically |

## The agents

| Agent | Finds | How |
| --- | --- | --- |
| `blast-radius` | Code outside the diff that a change breaks: callers, importers, contract clients | Code graph walk from changed symbols, then a model loop with tools |
| `conventions` | Breaks of the repo's numbered rules in `.github/bandwidth-reviewer/conventions.md` | Each rule's regex finds candidates; the model judges. `learn` proposes the rules from past reviews |
| `infra` | Cost-moving Terraform/CDK/CloudFormation changes; N+1, missing pagination or timeouts | HCL and pattern rules, then the model judges |
| `security` | Four narrow rules: hard-coded secrets, SQL from strings, unsafe deserialization, missing auth check | Rules first; the model judges |
| `tests` | Changed logic no test reaches, with a generated test for the top gap | Test map from the graph and coverage, then the model judges |

Each agent's `README.md` lists what it doesn't catch and its known false positives.

## Rules that hold everywhere, and why

These are the decisions the design rests on. Breaking one is a design change, not a code change.

| Rule | Why |
| --- | --- |
| **Reviews run only from a comment** (or the check's Re-run button). Never on every PR | Cost control and trust: nobody gets comments they didn't ask for |
| **The bot only comments.** No approve, no request-changes, no push; the check is never red | It's an assistant, not a gate. The App has no `contents: write` |
| **All agents are equal.** No main agent, no per-agent priority in ranking or capping | One agent's noise shouldn't hide another's real finding; each agent is owned, gated and paused the same way |
| **The orchestrator is plain code, not a model** | Routing must be predictable, testable and free |
| **One Lambda per agent behind Step Functions** | Each agent gets its own IAM, limits, versions and rollback (`live` alias), and is released on its own |
| **PR code is never checked out, built or run.** Read from git objects only | PR code is untrusted. No hooks, filters, LFS or symlinks |
| **Agents run in a VPC with no internet** and no GitHub token | A prompt-injected model can't send code anywhere or act on GitHub |
| **The model can demote a deterministic finding, never drop it** | A PR can't talk the bot out of a real rule hit |
| **Model-only findings must pass a separate verify call** | Cuts invented findings; the verifier sees only the finding and its cited code |
| **Every finding's evidence must exist at the head commit** (`path:line`, verbatim quotes) | Early prototypes cited files that didn't exist. Stage 2 of the pipeline drops these |
| **Secrets are masked before any text reaches a model,** and comments name only type and first 4 characters | Never leak what we found |
| **Every dropped finding is recorded with a reason** in the `bwr.review/v1` contract | The evals can tell whether a filter throws away real issues |
| **The same contract (`bwr.review/v1`) is used live and in evals** | What's measured is what ships |
| **Without a model, still return rule findings** and say what didn't run | Works with no key, and degrades clearly during Bedrock outages |
| **Thresholds come from `evals calibrate`, not by hand** | Precision targets are measured. Repo config can only raise a floor |
| **Evals live in their own repo** | Agents are never tuned on their own test data |
| **Terraform, not CDK; our own thin SDK on Bedrock Converse, not a framework** | Team choices for control, record/replay and budgets. See spec appendix C |

## Models

Each manifest names a model per role (`judge`, `screen`, `verify`) as `sonnet` or `haiku`. The actual IDs come from
`BWR_MODEL_SONNET` and `BWR_MODEL_HAIKU`. In the account used so far only Haiku 4.5 was available, so both pointed to
it. Model replies can be recorded (`--record`) and replayed (`--replay`), so tests and CI never call AWS.

## How quality is measured

The evals repo runs this product through `bwr review` on about 670 cases: fixture PRs, real open-source PRs with
human review comments, and injected bugs. It scores recall and precision per agent, uses an LLM judge for findings
nobody labeled, and gates releases against saved baselines. As of Nov 2026, recall is low for structural reasons
listed in [quality-plan.md](quality-plan.md).

## Where to go next

- Changing an agent: [ADDING-AN-AGENT.md](ADDING-AN-AGENT.md) and `agents/AGENTS.md`.
- Changing a handler or AWS resource: [pipeline-contract.md](pipeline-contract.md), `src/bwr/aws/AGENTS.md`, `infra/AGENTS.md`.
- Every doc: [README.md](README.md).
