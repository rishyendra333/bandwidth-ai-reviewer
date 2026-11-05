# Working on the reviewer

Everything runs from `agents/blast-radius/`: `make setup`, then `make test`. `make help` lists targets. The fixture tests need [blast-radius-demo](https://github.com/rishyendra333/blast-radius-demo) cloned next to `bandwidth-ai-reviewer` (or `BWR_REPO` pointing at it).

## Layout

```text
blast_radius/
  gitio.py        git access; PR content is read from git objects only (no checkout, symlinks skipped)
  context.py      pinned SHAs, merge base, diff → commentable lines
  graph/          languages.py (data tables), extract.py (tags.scm → definitions/references),
                  indexer.py (killable parse workers), resolve.py (name ranking), walk.py, store.py (SQLite)
  changes.py      base vs head symbols → removed / renamed / moved / signature / behavior / export
  contracts.py    OpenAPI keys, $ref resolution, uses in code
  impact.py       caller walks, config/text search, the packet the model starts from
  checks.py       rule-based findings (no model)
  agent/          Converse loop, tools, prompt, fake/recording clients
  aggregate.py    merge, threshold, cap, sanitize · render.py markdown · github.py posting
  pipeline.py     the whole review · __main__.py CLI · evalharness.py evaluation
eval/             fixture expectations, replay cases, build_fixtures.py, mine.py
tests/            unit tests, rule-only fixture tests, transcripts/
```

`models.py` is the shared contract between modules: change it in its own PR.

## Common tasks

- **Add a fixture:** add a function to `eval/build_fixtures.py`, a `eval/fixtures/<name>.yml` with what should
  (and shouldn't) be found, run `uv run python eval/build_fixtures.py --only <name> --push`, then `make test`.
- **Record a model transcript:** `make run FIXTURE=<name> RECORD=1` (needs Bedrock). Replay it with
  `BEDROCK=fake`. Transcripts make agent tests reproducible.
- **Change the prompt:** edit `agent/prompt.md`, bump `PROMPT_VERSION` in `blast_radius/__init__.py`,
  and run `make eval` before and after.
- **Add a language:** add its extensions to `graph/languages.py` (and `PREFETCH`). If its `tags.scm` misses
  something, add `graph/queries/<lang>/extra.scm`. No other code changes.
- **Debug a posted finding:** the comment's `BR-n` ID and the run link lead to the Actions run; download the
  `blast-radius-run-log-*` artifact and search `run-log.json` for the ID (packet, tool calls, raw findings).

## Rules

- Nothing reads PR files from disk or runs them; use `Git.tree()`/`Git.blob()`.
- Every user-facing error goes through `messages.py` with a problem, cause and fix.
- Tests must not need AWS or network beyond `git`; use `FakeClient` (it enforces Converse's message rules).
