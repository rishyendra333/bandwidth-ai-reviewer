# src/bwr/: guide for AI assistants

The shared platform every agent and handler uses. Read the root [AGENTS.md](../../AGENTS.md) first. Each module's
docstring says what it does and which spec section it implements; read it before editing.

## Map

| Module | What it is | Careful with |
| --- | --- | --- |
| `models.py` | Shared pydantic schemas (`Finding`, `ReviewContext`, `FileDiff`, `AgentManifest`, `AgentResult`, …) | A contract with the handlers and the evals repo. Change in its own PR; keep fields backward compatible |
| `bundle.py` | The run bundle: read-only view of the PR from git objects | Must never check out, follow symlinks or run git hooks/filters |
| `code/` | Git reads, diff, commentable lines, tree-sitter code graph, changed symbols | Per-language knowledge is data in `code/graph/languages.py`; add a language there, not with `if lang ==` branches |
| `prepare.py` | Builds `ReviewContext`: diff, changed symbols, config, limits | Runs on untrusted code inside the VPC |
| `registry.py` | Loads agents and routes a command to agents. This is the orchestrator | Plain code. No model, no agent priority |
| `runner.py` | Runs agents (one per Lambda, parallel locally). A failing agent never fails the review | Keep that isolation |
| `agent.py` | `BaseAgent` | Interface used by every agent; changing it touches every agent |
| `sdk/` | Model clients (`BedrockClient`, `FakeClient`, `RecordingClient`, `ReplayClient`), tool loop, judge, verify, tools, masking | Judge must keep demote-only power over deterministic findings. Tools must stay read-only and inside the bundle. Masking must run before any text reaches a model. The price table in `sdk/client.py` under-reports Haiku 4.5 cost by ~10× (known bug) |
| `findings/` | The findings pipeline: validate → verify evidence → ignore → threshold → suppress → group → anchor → rank → cap → payload lint → render and sanitize | Every removal must add a `Dropped` entry with a reason. Ranking must not favor any agent. CODEOWNERS-protected |
| `github/` | Webhook signature check, command parsing, App auth, client, status text, posting. `fake.py` is an in-memory GitHub | Never parses PR code. Status and error text is user-facing: spec 3.3 and 3.5 |
| `aws/` | Lambda handlers and AWS helpers | See [aws/AGENTS.md](aws/AGENTS.md) |
| `config.py` | `.github/bandwidth-reviewer.yml` | Bad config falls back to defaults and is reported, never crashes. Repo config may only raise thresholds |
| `cli.py` | `bwr` command | `bwr review` must never post to GitHub |
| `testing.py` | `make_repo`, `make_bundle`: throwaway git repos for tests | |

## Tests

Platform tests are in `../../tests/`; see [tests/AGENTS.md](../../tests/AGENTS.md). Run `uv run pytest -q tests` and
`uv run --group dev ruff check src tests`.
