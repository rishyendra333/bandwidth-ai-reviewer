# AGENTS.md

Instructions for AI coding assistants (Claude, Codex, Gemini, Cursor, Copilot and others) working in this repo.
Humans: this is also the fastest accurate summary of the rules.

## What this project is

The Bandwidth AI Code Reviewer: a private GitHub App that reviews a pull request only when someone comments
`@bandwidth-reviewer review`. Five specialist agents (`blast-radius`, `conventions`, `infra`, `security`,
`tests`) run on Amazon Bedrock in Bandwidth's own AWS account, and one review with inline comments is
posted. Python 3.11+, managed with `uv`. AWS: Lambda, Step Functions, SQS, S3, DynamoDB, KMS, AppConfig, all in
Terraform.

Read before non-trivial work:
1. [HANDOFF.md](HANDOFF.md): current status, what's unfinished, what to do next.
2. [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md): how it works and why. The "Rules that hold everywhere" table is the
   design. Don't break those rules without the user's explicit decision.
3. The `AGENTS.md` in the folder you're changing (table below).

## Folder guides

| Changing files in | Also read |
| --- | --- |
| `agents/` | [agents/AGENTS.md](agents/AGENTS.md), [docs/ADDING-AN-AGENT.md](docs/ADDING-AN-AGENT.md) |
| `src/bwr/` (SDK, findings, code graph, GitHub layer, schemas) | [src/bwr/AGENTS.md](src/bwr/AGENTS.md) |
| `src/bwr/aws/` (Lambda handlers) | [src/bwr/aws/AGENTS.md](src/bwr/aws/AGENTS.md), [docs/pipeline-contract.md](docs/pipeline-contract.md) |
| `infra/`, `.github/workflows/`, `Dockerfile` | [infra/AGENTS.md](infra/AGENTS.md) |
| `tests/` | [tests/AGENTS.md](tests/AGENTS.md) |
| `docs/` | [docs/README.md](docs/README.md) ("Writing docs here") |

## Commands

```bash
uv sync --group dev                       # install
uv run bwr grammars                       # tree-sitter grammars, once per machine
uv run pytest -q                          # all tests, offline (~2 min); no AWS, no network, no keys
uv run pytest -q agents/<name>/tests      # one agent
uv run --group dev ruff check src tests scripts agents
uv run bwr validate                       # every agent manifest and folder
uv run python scripts/demo.py             # one PR through the whole pipeline, offline
uv run bwr review --repo-path ../blast-radius-demo --base origin/main --head origin/fixture/signature --all
```

`bwr review` never posts anything. Without Bedrock credentials, agents return rule findings only and say so.

**Done means:** `ruff check` is clean, `bwr validate` passes, and `pytest -q` passes. Run them before saying a change
works. CI runs the same (`.github/workflows/ci.yml`), plus each agent's fixture PRs when `FIXTURES_TOKEN` is set.

## Hard rules

1. **No secrets anywhere.** Never write a key, token, account ID, personal email or local path into a file, commit,
   test or doc. Never ask the user to paste a key into chat. Keys are set in the user's own terminal
   (`AWS_BEARER_TOKEN_BEDROCK`, `AWS_REGION`, `BWR_MODEL_SONNET`, `BWR_MODEL_HAIKU`).
2. **Don't spend money without asking.** Anything that calls Bedrock (`--live`, `bwr doctor --live`, `bwr review`
   with a key set, `evals run --reviewer bwr`) costs real money. The tool under-reports cost by ~10×. Ask first and
   give an estimate.
3. **Don't deploy, apply or tear down** (`terraform apply`, `scripts/demo-aws.sh deploy|teardown`, AWS CLI writes)
   unless the user asks for that exact step.
4. **No per-agent priority.** All agents are equal in routing, ranking and capping. Don't add a "main" agent or let a
   model choose which agents run.
5. **Agents never touch the network, subprocesses, `exec`/`eval`, or a checkout.** They read code only through the
   bundle (`bundle.read`, `bundle.graph()`) and call models only through `sdk`.
6. **The model may demote a deterministic finding, never drop it.** Model-only findings go through `sdk.verify_all`.
   Evidence must be `path:line` that exists at the head commit, and quotes must be verbatim.
7. **Schemas in `src/bwr/models.py` are a contract** with the AWS handlers and the evals repo (`bwr.review/v1`).
   Change them in their own PR, and check `../bandwidth-reviewer-evals` still reads them.
8. **Keep eval data out of this repo.** Don't copy cases, labels or answer keys from `bandwidth-reviewer-evals` into
   prompts, rules or tests. Agents must not be tuned on their own test data.
9. **Don't hard-code an agent count.** Infra, CI matrix and docs should derive from `agents/*/manifest.yaml`, except
   the CI matrix list and `pyproject.toml` testpaths, which must be updated by hand when an agent is added.
10. **Prompts, manifests, `infra/` and `src/bwr/findings/` are CODEOWNERS-protected.** Say so in your summary when you
    change them.

## Sibling repos

Expected as siblings of this folder:
- `../bandwidth-reviewer-evals`: the eval pipeline. It calls `bwr review --out` and reads the `bwr.review/v1` JSON.
- `../blast-radius-demo`: the fixture repo. Each `fixture/*` branch is a test PR.

## Style

- Python: type hints, pydantic models for data that crosses a boundary, small functions, a module docstring that
  says what the module does and which spec section it implements. Match the surrounding code.
- Comments explain why, not what.
- Docs and user-facing text: short plain sentences. No marketing words.
- Commit messages: imperative, one line saying what changed and why (see `git log`).

## When unsure

Look in the spec ([docs/production-spec.md](docs/production-spec.md)) for the section the module docstring cites.
If the code and a doc disagree, trust the code and fix the doc. If a change would break a rule above, stop and ask.
