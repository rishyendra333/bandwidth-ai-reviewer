# Blast Radius Reviewer — Implementation Plan

> **Historical (Oct 2026).** This agent now lives in `bandwidth-ai-reviewer/agents/blast-radius/`, not `blast-radius-demo/.github/bandwidth-reviewer/`, and the multi-agent [production spec](../../../docs/production-spec.md) supersedes this document where they differ.

Oct 4, 2026 · Spec: [spec.md](spec.md) · Status: revised after /autoplan (CEO, eng and DX reviews, each with an independent reviewer). Deferred work: [../TODOS.md](../TODOS.md)

Build the blast radius reviewer in this repo as a GitHub Actions job, with a small multi-language mock service (Python, TypeScript, Go, OpenAPI, YAML) and one fixture branch per kind of change. The acceptance test is a replay of real PRs from an open-source repo; the fixtures are regression tests. A cheap "agent with grep, no graph" baseline is built in week 1 and decides whether the graph earns its place. Estimated effort is about 4 weeks for a team of 3–4. Nothing here needs the GitHub App, Lambda or SQS.

## Build status

First build done on Oct 4–5, 2026. What exists, by milestone:

| Milestone | Status |
| --- | --- |
| S Walking skeleton | Done: CLI (`run`, `index`, `query`, `changes`, `eval`, `doctor`, `grammars`, `feedback`, `report-failure`), Makefile, workflows |
| 0 Mock repo, fixtures, spike | Done: 13 fixture branches with expectations. Spike: Python and Go pass; TypeScript needs JavaScript's tags query added (now a `TAG_EXTENDS` table entry) |
| A Agent loop + grep-only baseline | Done: Converse loop with the full `stopReason` table, rule-enforcing fake client, recorder, baseline arm (`--no-graph` / harness arm 2) |
| 0b Replay set | **Not done.** `eval/mine.py` finds candidates; picking a repo, confirming 20–30 break cases and labeling them needs people |
| 1 Graph | Done |
| 2 Changes and contracts | Done (OpenAPI/JSON Schema parsing; other contract formats go to the agent as raw diff) |
| 3 Impact and rules | Done: all 5 rule fixtures caught, 0 findings on the 3 clean fixtures, hostile fixture leaks nothing |
| 4 Blast radius agent | Done, tested with a scripted transcript. **Not yet run against real Bedrock** (no AWS credentials on the build machine) |
| 5 Workflow and posting | Done; first live run happens when the repo's Bedrock secret is set |
| 6 Evaluation | Harness done (three arms, Wilson intervals, blind-labeling-ready JSON). Model numbers pending Bedrock access and the replay set |

Deviations from the plan, all reflected in the spec:

- **Text search is pure Python over files read from git objects,** not ripgrep. Nothing from the PR is written to disk, and PR ignore files have no effect by construction.
- **Parse timeouts use killable worker processes only.** tree-sitter 0.26's `progress_callback` segfaults with these grammars, so in-process timeouts aren't possible.
- **Config-only references** (a renamed handler still named in YAML) are posted at confidence 0.8, not 0.7, so they clear the default 0.75 threshold.
- **Method calls on objects of unknown type** (`client.send()`) are never linked across the repo; within the same folder they're linked at 0.3 unless the name is unique (Go packages).

## Scope

| Area | In this version | Deferred |
| --- | --- | --- |
| Trigger | `@bandwidth-reviewer review [blast-radius] [--rerun]` comment, write access only (author association, as in the first demo), kill switch variable | Automatic runs on PR open |
| Runtime | One GitHub Actions job; reviewer code from `main`; PR files read from git objects, never checked out | Lambda, Step Functions |
| Graph | Rebuilt per run from the PR head into `/tmp/graph.sqlite` | S3 cache via OIDC (TODOS.md) |
| Languages | Any language in `tree-sitter-language-pack` with a `tags.scm`; tested on Python, TypeScript, Go | Per-language precise indexes (SCIP) |
| Deterministic checks | Contract-field-removed (OpenAPI) and removed-still-used for all languages; arity check for Python | More arity adapters, protobuf/GraphQL/migration parsing |
| Agent | Converse tool-use loop, 9 read-only tools, 10 turns, per-model token budget | Model routing, prompt caching tuning |
| Output | One review: inline findings on changed definitions + impact summary | Check runs, incremental reviews |
| Logging | Run log JSON as an Actions artifact (14 days) + job summary | S3 logs, dashboards |
| Evaluation | Replay set of 50–60 real PRs (acceptance gate) + 13 fixture branches (regression), three arms: diff-only, agent without graph, blast radius | CI-gated evaluation |

## Tech stack and repo layout

| Concern | Choice |
| --- | --- |
| Language | Python 3.12 |
| Packages | `uv`, one `pyproject.toml` and lockfile for the reviewer |
| Parsing | `tree-sitter` 0.26 + `tree-sitter-language-pack` (version pinned; grammars prefetched at install) in a `ProcessPoolExecutor` |
| Graph store | `sqlite3` from the standard library |
| Git access | `git` CLI: `ls-tree`, `cat-file --batch`, `diff -M`, `merge-base` |
| Diff parsing | `unidiff` on local `git diff` output |
| Text search | `ripgrep` with `--no-ignore --hidden --no-follow` (preinstalled on `ubuntu-latest`; `make setup` checks for it locally) |
| LLM | Bedrock Converse API through `boto3` (adaptive retry) |
| Schemas | `pydantic` v2 for findings, config, tool inputs, case files |
| GitHub | `requests`, same small client as the first demo |
| Tests | `pytest`; a fake Bedrock client that enforces Converse's message rules; recorded real transcripts |
| Lint and types | `ruff`, `mypy` |

```text
blast-radius-demo/
  app/                      # Python mock service: pricing, customers, bulk_send, billing, sms, email, api, logging_util
  web/src/                  # TypeScript client: client.ts, format.ts, pricing.ts, index.ts
  gateway/                  # Go: limiter.go, handler.go
  openapi/messaging.yaml    # API contract the TS client depends on
  config/routes.yaml        # handler names referenced as strings
  tests/                    # the mock app's own tests (pytest, vitest, go test)
  docs/                     # spec.md, implementation-plan.md, spike-tags.md, eval-report.md
  TODOS.md                  # deferred work with context
  .github/
    bandwidth-reviewer.yml  # reviewer config (read from main only)
    workflows/
      ai-review.yml         # issue_comment → blast radius review
      ci.yml                # on pull_request, no secrets: mock app tests + reviewer unit tests
    bandwidth-reviewer/     # the reviewer; skipped by the indexer
      pyproject.toml
      Makefile
      blast_radius/
        __main__.py         # CLI: run, index, query, changes, eval
        models.py           # Finding, BlastRadiusFinding, ChangedSymbol (set of classes), ImpactSet, RunLog
        config.py
        gitio.py            # fetch SHAs, ls-tree, cat-file batch reader, materialize regular files, diff
        context.py          # PR metadata, pinned SHA, merge base, valid_lines / added_lines
        graph/
          languages.py      # extension → grammar table; body field per grammar and kind
          indexer.py        # files → symbols, refs (process pool)
          resolve.py        # refs → edges with confidence; k > 8 → unresolved
          store.py          # SQLite schema and indexed lookups
          walk.py           # BFS with visited set, hop and stop rules
          queries/<lang>/extra.scm   # imports, params, routes where tags.scm lacks them
          params/python.py  # Python parameter adapter
        changes.py          # base vs head symbols → ChangedSymbol[]; renames, moves
        contracts.py        # OpenAPI/JSON Schema diff, $ref resolution, contract keys, use matching
        impact.py           # text fallback, packet builder
        checks.py           # deterministic findings
        agent/
          bedrock.py        # Converse client, fake client, transcript recorder
          loop.py           # tool-use loop, stopReason handling, forced finish
          tools.py          # 9 tools with path checks and output caps
          prompt.md
        aggregate.py        # validate, merge, threshold, cap, sanitize
        render.py           # inline comment and summary markdown
        post.py             # GitHub review, dedupe by SHA, reactions, job summary
      tests/
      eval/
        harness.py          # arms × cases × runs, graph cache per SHA, blind labeling export
        mine.py             # replay-case mining (pickaxe-based)
        fixtures/<name>.yml
        replay/<id>.yml
```

The reviewer lives under `.github/` like the first demo, and the indexer always skips `.github/`, so the reviewer never indexes itself.

## Milestones

About 4 weeks. Each milestone ends with something that runs.

| # | Milestone | Days | Demo at the end |
| --- | --- | --- | --- |
| S | Walking skeleton | 1–5 | Day 2: `make run FIXTURE=rounding` prints an empty summary through `render.py`. Day 5: commenting on a PR posts a stub review through the real workflow |
| 0 | Client questions, mock repo, fixtures, parser spike | 1–3 | 13 fixture branches with case files; spike report for Py/TS/Go; questions sent to Bandwidth |
| A | Agent loop + "agent with grep" baseline (go/no-go) | 2–6 | Baseline arm runs on fixtures and the first replay cases; Converse loop handles every `stopReason` |
| 0b | Real-PR replay set | 3–12 | 20–30 break cases and 30 clean cases, mined independently of the reviewer, labeled, replayable offline |
| 1 | Git access, indexer and graph | 3–8 | `index` builds `graph.sqlite` from git objects; `query callers segment_count` prints the call chain |
| 2 | Change detection and contracts | 7–11 | `changes --head fixture/x` prints the right `ChangedSymbol`s and contract keys for every fixture |
| 3 | Impact analysis and deterministic checks | 10–14 | `run --no-llm` prints the impact summary and catches all deterministic fixtures |
| 4 | Blast radius agent (graph tools + packet) | 13–16 | `run` on `fixture/rounding` names `message_cost` and `send_bulk` |
| 5 | Workflow, aggregation and posting | 15–18 | Comment on a fixture PR → review posted |
| 6 | Evaluation and tuning | 17–20 | Report on replay and fixture sets for all three arms, with intervals |

**Go/no-go after milestone A and the first 10 replay cases (day 8):** if the grep-only agent already catches most of the break cases the team expects the graph to catch, cut the graph to what the deterministic and contract checks need and spend the time on contracts and evaluation. Record the decision in this plan.

### S. Walking skeleton

So every teammate can run something end to end from the first days, and each later milestone fills in one stage.

1. Day 1–2 (lane D): `models.py`, CLI with `run`/`index`/`query`/`changes`/`eval` subcommands that exist but return empty results, `render.py` printing an empty summary, the `Makefile`, `make doctor` and `make fixtures`.
2. Day 3–5 (lane D): `ai-review.yml` with the guard, fetch steps, failure comment and job summary; `post.py` posting a stub review with one summary line on the fixture PRs.

**Accept when:** a new teammate goes from clone to `make run FIXTURE=rounding LLM=0` printing a summary in under 10 minutes following the README alone, and a PR comment posts the stub review.

### 0. Client questions, mock repo, fixtures, parser spike

1. **Day 1, send Bandwidth three questions:** their top 2–3 languages, how they define API contracts, and which Bedrock models are approved. The answers pick the replay repo's language, the parameter adapters and the default model. Work continues on the placeholders (Python, TypeScript, gpt-oss-120b) until they answer.
2. **Mock service on `main`** (small but realistic; nothing in it is executed by the reviewer):
    - `app/pricing.py` (`segment_count`, `message_cost`), `app/customers.py` (`get_customer`), `app/bulk_send.py` (`estimate_cost`, `send_bulk`), `app/sms.py` and `app/email.py` (each with a function named `send`), `app/api.py` (route handlers registered with a tiny local `@route("POST", "/v1/bulk")` decorator), `app/logging_util.py` (`log_event`, called from 8 places).
    - `web/src/format.ts` (`export function formatPhone`, `export function formatPrice`), `web/src/pricing.ts` (`export function priceFor()` returning dollars), `web/src/client.ts` (`sendBulk()` calls `` `/v1/bulk` `` and reads `response.segments`), `web/src/index.ts`.
    - `gateway/limiter.go` (`func (l *Limiter) Allow(key string) error`), `gateway/handler.go` (calls `Allow` and returns 429 on error).
    - `openapi/messaging.yaml` describing `POST /v1/bulk` with a `segments` response field (via a `$ref` schema).
    - `config/routes.yaml` naming handlers as strings (`handler: app.api.bulk_send_handler`).
    - The app's own tests in `tests/`, plus `ci.yml` running them on `pull_request`.
3. **Fixture branches**, each one commit off `main`, matching the spec's fixture table: `rounding`, `go-behavior`, `null-return`, `ts-units`, `contract`, `yaml-config`, `signature`, `rename-ts`, `hub`, `collision`, `clean-refactor`, `move-function`, `hostile` (all prefixed `fixture/`). Each commit message says what was changed and why it breaks.
4. **`eval/fixtures/<name>.yml`** on `main`, validated by pydantic:

    ```yaml
    branch: fixture/rounding
    expected:
      - symbol: app/pricing.py:segment_count
        change: [behavior]
        affected: ["app/pricing.py:message_cost", "app/bulk_send.py:estimate_cost"]
        severity_at_least: medium
        ci_catchable: false
    must_not_flag:
      - symbol: app/pricing.py:is_gsm7
    max_inline: 2
    ```

5. **Parser spike (days 2–3, decision gate):** a throwaway script that runs `tree-sitter-language-pack`'s `tags.scm` on the mock repo and prints definitions and references for Python, TypeScript and Go. Check: method calls (`obj.method()`, `l.Allow()`), imports and aliases, decorated functions, exported TS functions and arrow-function consts, Go receivers, anonymous callbacks, and which child node is the body for each definition kind (fills the body-field table). Write the result in `docs/spike-tags.md`.
    - **Pass:** proceed. List the gaps that need `extra.scm`.
    - **Partial:** vendor upstream `tags.scm` from the grammar repos (pinned commits) into `queries/<lang>/tags.scm`.
    - **Fail for a language:** that language falls back to text references only; document it.
6. Record the grammar prefetch command and how long it takes on a fresh runner.

**Accept when:** every fixture branch exists with its case file; `pytest tests/` passes on `main`; the spike report is written with a go/partial/fail decision per language and the body-field table filled in.

### A. Agent loop and "agent with grep" baseline

Built first because it's the comparison arm that decides whether the graph is worth building, and because the loop is shared by both agent arms.

1. `agent/bedrock.py`: a `ModelClient` protocol with:
    - a real Converse client;
    - a fake client that replays scripted responses **and enforces Converse's rules** (every `toolUse` answered by a `toolResult` with the same `toolUseId` in the next user message; roles alternate; no unanswered tool calls before a text-only turn), so tests fail where Bedrock would;
    - a recorder that saves real transcripts to `tests/transcripts/` for replay in tests.
2. `agent/loop.py`: the spec's `stopReason` table, forced finish (answer outstanding tool calls, then ask for submit; keep the full tool list; no `toolChoice`), per-model token budget from config, 5-minute deadline, `submit_findings` validated against `BlastRadiusFinding` with one retry on validation error.
3. `agent/tools.py`: `read_file`, `grep`, `get_diff` first (path checks against the materialized root, `rg --no-ignore --hidden --no-follow`, 8,000-character cap). The graph tools are added in milestone 4.
4. Baseline arm: the loop with those 3 tools, the diff, and a short prompt ("find callers outside this diff that break"). Runs on `--base/--head` refs with the same output schema.
5. **Model spike (half a day):** run the baseline on `fixture/rounding` and `fixture/go-behavior` 5 times each against `openai.gpt-oss-120b-1:0`. Record: submit rate, turns, tool errors, tokens, findings, and whether sending `reasoningContent` blocks back works. If the submit rate is under 9/10, run the same on one Claude model on Bedrock and write the comparison into this plan, including cost per run against the $0.10 target.

**Accept when:** fake-client tests pass for every row of the spec's `stopReason` table, multi-tool turns, submit mixed with other tool calls, invalid submit → retry, turn/budget/deadline → forced finish, and path escape rejected; the spike results are written down; the baseline produces findings on the fixtures.

### 0b. Real-PR replay set

1. Pick one open-source repo: a mid-sized service (2,000–10,000 files) in Bandwidth's main language once known, Python or TypeScript until then, with an active PR history and a permissive license.
2. **Mine break candidates independently of the reviewer** (`eval/mine.py`): list commits in the last 2 years whose message matches `fix|revert|broke|regression|missed`; for each, take the function and field names it touches and use `git log -S<name>` to find an earlier merged PR (within 14 days) that changed them; keep pairs where the later commit edits code the earlier PR didn't touch. Review candidates by hand. Expect ~150 candidates to keep 20–30 real ones; include some the graph can't see (dynamic calls, cross-language).
3. **Pick 30 clean cases** at random from merged PRs with no follow-up fix within 30 days.
4. Store each case as `eval/replay/<id>.yml`: repo URL, base SHA, head SHA, expected findings (symbol, affected caller, class, `ci_catchable`), and a one-line explanation of the later fix with its commit link.
5. Clone the repo once into `eval/.cache/` (gitignored); the harness reads SHAs from it, so runs need no network except Bedrock.
6. Two team members confirm each break case independently; disagreements and their resolution go in `eval/replay/LABELING.md`.
7. Mark one third of the cases as held out on day one (random, seeded); nobody tunes on them.

This is the critical path and runs in lane A from day 3. Mining is slow, so 10 cases by day 8 (for the go/no-go) and the rest by day 12.

**Accept when:** at least 20 break cases and 30 clean cases are stored and confirmed, the held-out third is marked, and one case replays end to end with the deterministic-only run.

### 1. Git access, indexer and graph

1. `gitio.py`: fetch the head, base and merge-base SHAs; list `git ls-tree -r <sha>` entries and skip mode `120000` and `160000`; read blobs through one long-running `git cat-file --batch` process; materialize regular files into a temp directory for ripgrep; produce `git diff -M <merge-base>..<head>`.
2. `languages.py`: extension and shebang → grammar name; body field per grammar and definition kind (from the spike); unknown → not parsed.
3. `store.py`: create the schema from the spec, with `meta` filled in. Indexed lookups: `symbols_by_name`, `callers_of(id)`, `callees_of(id)`, `refs_by_name`, `in_degree`.
4. `indexer.py`: list → filter (size, binary, ignore rules) → decode and normalize → parse in a process pool (2 s per file, worker restarted on crash or timeout) → run `tags.scm` plus `extra.scm` (match count capped) → `symbols` and `refs`. Enclosing symbol from the nearest ancestor definition; otherwise the file's `<module>` symbol (marked `is_entry`). Symbol IDs get `@<start_byte>` when a qualname repeats in a file.
5. `resolve.py`: the ranking from the spec (same file → imported → same directory → anywhere; `1/k` ties when `k ≤ 8`; unresolved when `k > 8`; method-call cap 0.5). Imports come from `extra.scm` captures when present, otherwise from the module-path proxy. Then compute `in_degree`.
6. `walk.py`: breadth-first walk with a visited set, the spec's hop and stop rules, and a node cap.
7. CLI: `python -m blast_radius index --repo <path> --rev <sha> --out graph.sqlite` and `python -m blast_radius query callers <name> [--depth 3]`.
8. Determinism: same commit → identical symbol and edge sets (sorted inserts). Log counts and time per language.

**Accept when:** on `main`, `query callers segment_count --depth 3` shows `message_cost` → `estimate_cost` → `send_bulk`; `query callers Allow` finds the Go handler; `formatPhone` resolves across TS files; the two `send` functions get edges with confidence 0.5 where ambiguous and 1.0 where the import decides it; the mock repo indexes in under 5 s; the replay repo indexes in under 3 minutes on a laptop (measured and written down).

### 2. Change detection and contracts

1. `context.py`: given `--base` and `--head` (refs or SHAs) or `--pr N`, pin the SHAs, compute the merge base, and build `valid_lines` and `added_lines` from the local diff with `unidiff` (same mapping as the first demo's `annotate_patch`). Binary and deleted files are listed but never commentable.
2. `changes.py`: parse base and head versions of each changed file; header hash includes decorators; container bodies exclude child definitions; classes are a set per symbol; renames within a file and moves across files by body similarity ≥ 0.8; renamed files paired from `git diff -M`; deleted files report all symbols as `removed`.
3. `contracts.py`: for OpenAPI and JSON Schema, resolve `$ref`s, diff the parsed documents to list removed or renamed paths, operations and fields with their contract keys, and find uses (normalized path template + field name within 30 lines, same file). Other `contract_globs` matches are flagged `contract` with raw diff.
4. CLI: `python -m blast_radius changes --base main --head fixture/rounding`.

**Accept when:** each fixture prints exactly the expected `ChangedSymbol`s and contract keys; whitespace- and comment-only edits produce none; a file moved without edits produces none; editing one method doesn't mark its class; a decorator-only change is a `signature` change; a file with a syntax error is reported as `unparsed`, not a crash.

### 3. Impact analysis and deterministic checks

1. `impact.py`: hop rules by change class (deepest walk for a set), hub stop (`hub_threshold`, set to 6 in this repo's config so `fixture/hub` exercises it), entry-point stop, low-confidence stop, "touched by PR" filter based on call-site lines in diff hunks, packet cap and ranking.
2. Text fallback with ripgrep for `removed`, `renamed`, `moved`, `signature` and `contract` changes (200-hit cap per name, recorded when hit); deduplicate against graph refs.
3. Packet builder: produces the JSON packet and a token estimate (chars ÷ 4). Trim hop-2/3 detail first, then snippets, until it fits 15k tokens.
4. `checks.py`: `contract-field-removed`, `removed-still-used` (the spec's head-ref rule), and `arity-mismatch` with the Python parameter adapter (required positional count, defaults, `*args`, keyword-only). Findings anchored on the changed definition line, with `ci_catchable` set from the caller's language.
5. `render.py`: summary table, entry points, stated limits, merge base, partial-index and cap notes, footer; inline comment format from the spec. Golden-file tests for the rendered markdown.
6. CLI: `python -m blast_radius run --base main --head fixture/x --no-llm` prints the review it would post.

**Accept when:** `fixture/signature`, `fixture/rename-ts`, `fixture/contract` and `fixture/yaml-config` are caught with no model call; `fixture/clean-refactor`, `fixture/move-function` and `fixture/hub` produce 0 inline comments; `fixture/hostile` finishes with the hidden caller found and no symlink contents in the run log; the summary for `fixture/rounding` lists `message_cost`, `estimate_cost`, `send_bulk` and both test files.

### 4. Blast radius agent (graph tools + packet)

1. Add the graph tools to `agent/tools.py`: `get_symbol`, `get_callers` (reuses `walk.py`, so the stop rules match), `get_callees`, `find_references`, `find_tests`.
2. `agent/prompt.md`: from the spec's outline, plus two short worked examples (one real break, one "callers already handle it, no finding"). Version string logged with every run.
3. Wire the packet as the first user message, after the deterministic findings.
4. Run log: context, packet, every turn (tool calls, `stopReason`, token counts, estimated cost), raw submit, final findings → `run-log.json`, redacted.

**Accept when:** a real run on `fixture/rounding` names `message_cost` and `send_bulk` in `affected`; recorded transcripts for two fixtures replay in unit tests.

### 5. Workflow, aggregation and posting

1. `aggregate.py`: schema and line validation, merge with deterministic findings, `min_confidence`, `max_comments`, sanitizing (HTML, images, `@mentions`, links outside this repo) and token redaction (reuse the first demo's `sanitize` and extend it).
2. `post.py`: skip if this bot already posted a blast radius review for the same head SHA (reply with its link) unless `--rerun`; one `COMMENT` review with `commit_id` = the fetched SHA; if the PR head has moved, a summary-only comment marked out of date; 422 fallback to summary-only; skip findings whose fingerprint (rule or change class + symbol + affected caller) was resolved or got 👎 on an earlier commit of this PR, and say how many were skipped; finding IDs (`BR-n`) in comments and the run log; reactions 👀 → 🚀/😕; run summary written to `$GITHUB_STEP_SUMMARY`.
3. `ai-review.yml`:
    - `issue_comment` trigger with the first demo's `if:` guard (PR comment, command prefix, `OWNER`/`MEMBER`/`COLLABORATOR`) plus `vars.BLAST_RADIUS_ENABLED != 'false'`.
    - `actions/checkout` of `main` with `persist-credentials: false`.
    - `uv sync --frozen`; prefetch grammars (cached with `actions/cache` keyed on the pack version).
    - `git fetch --no-tags origin <base_sha> <merge_base_sha> +refs/pull/${PR}/head` (objects only; no `checkout`, no `worktree`).
    - Run `python -m blast_radius run --pr $PR`, with the Bedrock credentials as env vars only for that step.
    - Upload `run-log.json` as an artifact; react 🚀 or 😕.
    - `if: failure()` step: post a PR comment with what failed, the likely cause and fix from the error registry (the run writes them to a file before exiting), and the Actions run URL.
    - `timeout-minutes: 10`; `concurrency: blast-radius-${{ github.event.issue.number }}` with `cancel-in-progress: false` so two comments don't race.
4. Open one PR per fixture branch for the demo, including one from a fork to test the fork path.

**Accept when:** commenting on the `fixture/rounding` PR posts a review with the inline finding and summary in under 3 minutes; a second comment on the same SHA replies with a link instead of a second review; a comment from a non-collaborator does nothing; the fork PR works; a Bedrock failure still posts the deterministic findings and summary with a note; a force-push during a run produces the out-of-date summary instead of an error.

### 6. Evaluation and tuning

1. `eval/harness.py`: for each case × arm × run, run the reviewer locally (print-only) against the cached clone. Graphs are cached per SHA in `eval/.cache/graphs/` so the 3 runs and 2 graph-free arms don't re-index. Apply the spec's matching rule (inline and summary catches counted separately; caught = 2 of 3 runs), count `must_not_flag` hits and agreed-wrong comments on clean cases as false positives, and record cost, turns and time.
2. **Three arms**, same model: (1) the first demo's `review.py` logic (diff-only), (2) milestone A's grep-only agent, (3) the full blast radius reviewer.
3. **Blind labeling:** export all findings from all arms, shuffled and without arm names, to a CSV for two team members to label; import the labels back.
4. Report as markdown with raw counts and 95% Wilson intervals (`docs/eval-report.md`): held-out replay results first, then the tuning split, then fixtures; the three arms side by side; the share of correct findings with `ci_catchable: false`; cost per run.
5. Tune only on the non-held-out replay cases and fixtures, in this order: thresholds and stop rules → packet content → prompt. Each run's prompt version is in the report.

Budget: ~60 cases × 3 arms × 3 runs ≈ 540 runs. At ~1 minute and ~$0.05 each that's ~9 hours of runtime and ~$27, so run arms in parallel (2–3 processes, within Bedrock quotas) and run the full matrix only twice: once before tuning and once at the end on the held-out third.

**Accept when:** the replay-set metrics in the spec are reported on the held-out third with intervals, the report says plainly whether arm 3 beats arm 2, and the fixture set passes in CI.

## Developer experience

`make` targets in `.github/bandwidth-reviewer/Makefile`. Each one is a thin wrapper over a CLI command, and each make variable maps to one flag:

| Command | CLI it runs | Does |
| --- | --- | --- |
| `make setup` | — | Checks for `uv`, `git`, `rg`; prints install commands if missing; `uv sync`; prefetches grammars and prints the cache path and the retry command if that fails |
| `make doctor` | `doctor` | Checks tools, grammar cache, AWS credentials, Bedrock access to the configured model (one tiny tool-use call), `GITHUB_TOKEN`; prints each problem with its fix |
| `make fixtures` | — | Fetches all `fixture/*` branches from `origin` |
| `make test` | `pytest` | Unit tests with the fake Bedrock client and recorded transcripts |
| `make lint` | — | `ruff` + `mypy` |
| `make index REV=HEAD` | `index --rev` | Builds `graph.sqlite` for a commit (from git objects) and prints counts |
| `make query CALLERS=segment_count` | `query callers` | Prints callers up to 3 levels |
| `make run FIXTURE=rounding` | `run --base main --head fixture/rounding` | Prints the review it would post. Never posts |
| `make eval` | `eval` | Defaults to `SET=fixtures ARMS=3 RUNS=1` (a few minutes). The full matrix (`SET=all ARMS=1,2,3 RUNS=3`) prints the estimated run count, time and cost and needs `YES=1` |
| `make feedback PR=12` | `feedback --pr` | Reads 👍/👎 and resolved threads on the bot's comments and stores them by finding ID |

| Make variable | CLI flag | Meaning |
| --- | --- | --- |
| `LLM=0` | `--model none` | Deterministic checks and summary only |
| `MODEL=<id>` | `--model <id>` | Override the configured model |
| `BEDROCK=fake` | `--fake-bedrock` | Replay a recorded transcript. Fails with the list of fixtures that have transcripts and the command to record one (`make run FIXTURE=x RECORD=1`) if none exists |
| `CONFIG=<path>` | `--config <path>` | Use a local config file instead of `main`'s |
| `REV`, `FIXTURE`, `SET`, `ARMS`, `RUNS`, `YES` | `--rev`, `--head`, `--set`, `--arms`, `--runs`, `--yes` | As above |

Setup to first dry run: clone, `make setup`, `make fixtures`, `make run FIXTURE=signature LLM=0`. No AWS or GitHub credentials needed until the agent step.

**Credentials for development:** use an IAM user or role with `bedrock:InvokeModel` only, through `AWS_PROFILE` (boto3 reads it). The short-term Bedrock API keys from the first demo expire within 12 hours, which is fine for a demo but not for a day of development.

**Docs to write (in milestone 5):**

- `README.md`: what this is, the 4-command quickstart, a "What is blast radius?" section that the review summary links to, and a troubleshooting section (no reaction to a comment → check collaborator status and `BLAST_RADIUS_ENABLED`; 😕 → read the failure comment and follow its run link).
- `INSTALL.md` for Bandwidth: copy the reviewer directory, workflow and config; set secrets and the `MODEL_ID` and `BLAST_RADIUS_ENABLED` variables; token permissions; expected Actions minutes per review; a tuning guide (`hub_threshold`, `min_confidence`, `checks`, `ignore_paths`, `model: none`).
- `CONTRIBUTING.md` for the team: the lanes, the frozen `models.py` contract, the hand-written `graph.sqlite` test fixture, how to record a transcript, and how to add a fixture.

## Testing

```text
CODE PATHS                                              TEST
git access
  ├── ls-tree skips symlinks (120000) and submodules     unit  test_gitio.py
  ├── cat-file batch read; binary / >1 MB / non-UTF-8    unit  test_gitio.py
  ├── shallow clone: base + merge-base fetched           integ test_gitio.py (shallow fixture repo)
  └── materialized tree has no .git, links, submodules   unit  test_gitio.py
graph
  ├── extension/shebang → grammar; unknown → text only  unit  test_languages.py
  ├── tags captures → symbols/refs (Py, TS, Go)          unit  test_indexer.py (snippets per language)
  ├── enclosing symbol; module-level + callback refs     unit  test_indexer.py
  ├── duplicate qualname → @start_byte IDs              unit  test_indexer.py
  ├── parse timeout / worker crash → unparsed            unit  test_indexer.py
  ├── resolution rank; 1/k ties; k > 8 unresolved       unit  test_resolve.py
  ├── deterministic output for same commit              unit  test_store.py
  └── BFS walk: cycles, hubs, entry points, node cap    unit  test_walk.py
changes + contracts
  ├── header (incl. decorators) vs body; class bodies   unit  test_changes.py
  ├── class sets: signature + behavior together         unit  test_changes.py
  ├── removed / renamed / moved / added / export        unit  test_changes.py
  ├── renamed file, deleted file, language change       unit  test_changes.py
  ├── unparsed file → raw hunks                         unit  test_changes.py
  ├── OpenAPI: $ref, removed field/path, contract keys  unit  test_contracts.py
  └── use matching: templated paths, bare field ignored unit  test_contracts.py
impact + checks
  ├── hop rules by class set                            unit  test_impact.py
  ├── touched-by-PR filter                              unit  test_impact.py
  ├── text fallback: ignore files bypassed, 200 cap     unit  test_impact.py
  ├── packet trimmed to budget                          unit  test_packet.py
  ├── removed-still-used head-ref rule                  unit  test_checks.py
  ├── arity: defaults, *args, kw-only (Python)          unit  test_params.py
  └── findings anchored on diff lines; ci_catchable     unit  test_checks.py
agent
  ├── every stopReason row in the spec                  unit  test_loop.py (rule-enforcing fake)
  ├── several tool calls in one turn; submit + others   unit  test_loop.py
  ├── invalid submit → retry → forced finish            unit  test_loop.py
  ├── turn / budget / deadline → forced finish          unit  test_loop.py
  ├── reasoningContent blocks echoed back unchanged     unit  test_loop.py
  ├── recorded real transcripts replay                  unit  test_transcripts.py
  └── path escape, output cap, rg flags                 unit  test_tools.py
aggregate + render + post
  ├── off-diff finding → summary                        unit  test_aggregate.py
  ├── merge deterministic + agent duplicates            unit  test_aggregate.py
  ├── sanitize mentions, HTML, images, links, tokens    unit  test_aggregate.py
  ├── rendered summary and comments (golden files)      unit  test_render.py
  ├── same-SHA review exists → link reply; --rerun      unit  test_post.py
  ├── head moved → out-of-date summary                  unit  test_post.py
  ├── 422 → summary-only fallback                       unit  test_post.py
  ├── resolved / 👎 fingerprint on earlier SHA → skipped unit  test_post.py
  ├── every message has problem, cause, fix             unit  test_messages.py
  ├── unknown reviewer name → reply                     unit  test_commands.py
  ├── invalid config → keyed error                      unit  test_config.py
  ├── empty / docs-only / binary-only diff → no model   unit  test_run.py
  └── workflow if: guard (association, kill switch)     unit  test_workflow.py (parses the YAML)
end to end
  ├── every fixture, deterministic only (incl. hostile) integ test_fixtures.py (runs in ci.yml)
  ├── replay-repo index time under 3 minutes            perf  make eval SET=replay ARMS=3 LLM=0
  └── every case with the model, three arms             eval  make eval (manual)
```

`ci.yml` runs unit tests and the deterministic fixture test on every PR without secrets.

## Error and rescue registry

Every user-facing message comes from one catalog (`messages.py`) and states the problem, the likely cause and the fix. Tests check every entry has all three.

| Code path | What can go wrong | Handling | User sees (problem → cause → fix) |
| --- | --- | --- | --- |
| `cli` | Ref not found locally | Try `origin/<ref>`, then stop | "Branch `fixture/x` not found → fixture branches aren't fetched → run `make fixtures`" |
| `cli` | `--pr` without `GITHUB_TOKEN`; `rg` or `git` missing | Stop | Names the missing item and the install or export command |
| `config` | Invalid key or type | Stop; failure comment | "Config error at `.github/bandwidth-reviewer.yml:7`: `hub_threshold` must be an integer" |
| `gitio.fetch` | PR ref gone (fork deleted), merge base not fetchable | Stop before analysis | Failure comment: "Couldn't fetch this PR's commits → the source branch may be deleted → restore it or open a new PR", plus run link |
| `gitio.read` | Binary, >1 MB, non-UTF-8, symlink, submodule | Skip or decode with replacement; record | Summary lists skipped files and why |
| `indexer` | Grammar missing, parse timeout, native crash | File marked unparsed; worker restarted | Summary lists text-only files and languages |
| `resolve` | Name too ambiguous (k > 8) | Ref left unresolved; text search only | Footer limits note |
| `changes` | Syntax error on one side | Hunks passed raw to the agent | Summary notes the file |
| `contracts` | Invalid YAML, broken `$ref` | Contract flagged `contract`, raw diff to agent | Summary notes the file |
| `walk` / `impact` | Hub, node cap, rg hit cap | Stop and record | Summary gives counts and "cut" notes |
| `agent.loop` | Throttling, 5xx | boto3 adaptive retry, then deterministic-only | Review note: "Model step didn't finish → Bedrock was throttled → comment `review --rerun` in a few minutes" |
| `agent.loop` | `AccessDeniedException`, unknown model ID, `ValidationException` | No retry; deterministic-only | Review note: "Model access denied for `<id>` → model not enabled in this AWS account or region → enable it in Bedrock, change `model`, or set `model: none`" |
| `agent.loop` | No submit, invalid JSON twice, filtered content | Forced finish, then deterministic-only | Review note naming which of the three happened; run link |
| `post` | Same-SHA review exists | Reply with link | "Already reviewed `abc1234` → [link]; comment `review --rerun` to review again" |
| `post` | Head moved; 422 on a comment line | Out-of-date summary; summary-only fallback | Summary-only review saying which commit was reviewed |
| `post` | 403 (token permissions) | Fail the job | Failure comment can't be posted either, so 😕 only (if reactions work) and the job summary names the missing permission; README troubleshooting covers it |
| workflow guard | Non-collaborator, kill switch off | Job skipped | Nothing; README troubleshooting covers it |
| command parse | Unknown reviewer name | Reply | "Unknown reviewer `x`. Available: `blast-radius`" |

## Failure modes

| Failure | Behavior | User sees |
| --- | --- | --- |
| Grammar missing for a language | Files indexed as text only | Summary lists languages analyzed by text only |
| File fails to parse | Its hunks go to the agent as raw diff | Summary notes the file |
| Bedrock throttled, down or misconfigured | Deterministic-only review | Review posted with "model step didn't finish" note |
| Model never calls `submit_findings` | Forced finish, then deterministic-only | Same note |
| Index over 20,000 files or 3 minutes | Partial index (spec's Limits rule) | Summary says the index was partial |
| PR head force-pushed during the run | Review pinned to the fetched SHA; out-of-date summary if head moved | Footer shows the SHA |
| Inline comment rejected (422) | All findings moved to the summary | Summary-only review |
| Nothing analyzable in the diff | Model not called | "No changed symbols to analyze" |
| Hostile PR content (symlinks, ignore files, filters) | Skipped or bypassed by design | Nothing unusual; `fixture/hostile` tests it |
| Workflow error | Job fails, 😕 reaction | Link to the Actions run |

## Risks and prerequisites

| Risk | Impact | Mitigation |
| --- | --- | --- |
| Replay mining yields too few real break cases | Weak acceptance evidence | Start day 3; pickaxe-based script; widen to 2 repos if under 15 cases by day 10; report intervals honestly |
| The graph doesn't beat the grep-only agent | Wasted build effort | Baseline built in week 1; go/no-go on day 8 |
| `tags.scm` quality varies by grammar | Missing or wrong edges | Day-2 spike; vendored queries; `extra.scm`; text fallback; edge confidence |
| Name-based resolution links the wrong function | False positives | Confidence scores, `k > 8` cut-off, ambiguity shown to the agent, `fixture/collision` |
| gpt-oss unreliable over many tool calls | Missed behavior findings | Deterministic findings don't depend on it; spike in milestone A; `MODEL_ID` switch |
| gpt-oss-120b retirement (EOL "no sooner than Aug 05, 2026" has passed; confirmed working with tool use on Oct 4, 2026) | Runs fail | `make doctor` checks it daily during development; model set in config or `MODEL_ID`; Claude fallback measured in the spike; `model: none` still posts deterministic findings |
| Bandwidth's languages or models differ from the placeholders | Demo doesn't match their code | Ask on day 1; language choice affects only the replay repo and adapters |
| Hostile PR content | Secret leakage, hidden references | Object-database reads, no checkout, rg flags, `fixture/hostile` |
| Grammar download at runtime | Flaky or unsafe installs | Pinned version, prefetch, `actions/cache` |

Prerequisites (day 1): Bedrock credentials in repo secrets (same as the first demo), an `AWS_PROFILE` with `bedrock:InvokeModel` on each laptop, the repo pushed to GitHub with Actions enabled, `uv` and `ripgrep` on each laptop, `make doctor` passing for everyone, Bedrock quota checked for ~3 parallel eval runs.

## Parallel work

| Lane | Modules | Depends on |
| --- | --- | --- |
| A: Mock repo, fixtures, replay mining, harness | `app/`, `web/`, `gateway/`, `eval/` | — |
| B: Git access + graph | `gitio.py`, `graph/` | Spike result |
| C: Changes, contracts, impact, checks | `context.py`, `changes.py`, `contracts.py`, `impact.py`, `checks.py` | `store.py` and `walk.py` interfaces |
| D: Agent, baseline, posting | `agent/`, `aggregate.py`, `render.py`, `post.py`, workflow | `models.py` |

Agree on `models.py` (including `ChangedSymbol` as a set of classes) and the `store.py`/`walk.py` signatures on day 1. Lanes B, C and D then work in parallel; C uses a hand-written `graph.sqlite` fixture until B lands. Lane A is the critical path because of replay mining.

## NOT in scope

- GitHub App, Lambda, SQS, Step Functions, DynamoDB.
- Stage-2 S3 graph cache (TODOS.md).
- Other reviewers (security, tests, conventions, infra).
- Cross-repo analysis (contract keys prepare for it), SCIP or LSP indexing.
- Running PR code, builds or tests in the review job.
- Incremental reviews (only new commits) and check runs.
- Arity adapters beyond Python; parsing protobuf, GraphQL and migration contracts.
- A live pilot on a real repo (TODOS.md; next step after this version).

## What already exists

| Sub-problem | Existing code | Reused? |
| --- | --- | --- |
| Diff → commentable lines | First demo `review.py` `annotate_patch` | Yes, ported to `unidiff` in `context.py` |
| Comment sanitizing, 422 fallback, posting | First demo `sanitize`, `render_comment`, `main` | Yes, extended in `aggregate.py` / `post.py` |
| Workflow guard and reactions | First demo `ai-review.yml` | Yes, plus kill switch, failure comment, object-only fetch |
| Converse call | First demo `ask_model` | Extended into the tool-use loop |
| `Reviewer` interface, `Finding` schema, config layout | Parent spec | Yes; `BlastRadiusFinding` subclasses `Finding` |
| Code-intelligence layer (`find_references`, `find_tests`) | Parent spec (planned, not built) | This plan's `graph/` becomes it (spec Roadmap step 4) |

## Dream state delta

```text
  TODAY                          THIS PLAN                          12-MONTH IDEAL
  Diff-only reviewer demo  --->  Blast radius reviewer in Actions,  --->  GitHub App with shared code-intelligence
  (one Bedrock call, no          measured on real PR history        layer, cross-repo contract joins to SDKs,
  repo context)                  against a grep-only baseline       live precision from reactions
```

This plan leaves the graph, contract keys, finding IDs and evaluation harness in the shapes the App and cross-repo work need; it doesn't build storage, the App or cross-repo joins.

<!-- AUTONOMOUS DECISION LOG -->
## Decision audit trail

| # | Phase | Decision | Classification | Principle | Rationale | Rejected |
|---|-------|----------|----------------|-----------|-----------|----------|
| 1 | CEO | Premises revised: value is beyond-CI; fixtures become regression; real-PR replay is the gate; contract keys now | User-confirmed (D1) | — | User chose A | Original premises |
| 2 | CEO | Add replay set (milestone 0b) | Mechanical after D1 | P1 | Only evidence that transfers to real code | Fixtures-only |
| 3 | CEO | Add "agent without graph" comparison arm | Mechanical | P1, P3 | Half a day; tests the core bet | Diff-only baseline only |
| 4 | CEO | Add "Why not buy" and graph-drop criterion | Mechanical | P5 | Makes differentiation explicit | — |
| 5 | CEO | Contract keys as cross-repo join key | Mechanical | P2 | Small now, avoids redesign later | Node-ID prefix only |
| 6 | CEO | Fix metrics (≥3 of 4 behavior fixtures; derived cost target) | Mechanical | P5 | Targets matched fixtures that didn't exist | — |
| 7 | CEO | Bandwidth languages/contracts/models as day-1 questions | Mechanical | P6 | Unblocks adapter and replay-repo choice | Assume Py/TS |
| 8 | CEO | Keep tree-sitter primary; SCIP as roadmap/TODO | Taste | P5 | SCIP needs dependency installs (PR-controlled scripts) and per-language toolchains | SCIP hybrid now (CEO reviewer) |
| 9 | CEO | Keep gpt-oss-120b default; measure Claude in spike | Taste | P6 | User verified tool use today; cheaper | Claude default (CEO reviewer) |
| 10 | CEO | Live pilot → TODOS.md P2 | Mechanical | P3 | Outside this version's control (needs a repo + time) | In scope |
| 11 | Eng | Read PR files from git objects; skip symlinks/submodules; no checkout; `persist-credentials: false` | Mechanical | P1 | Closes secret-leak and filter-execution paths | Worktree checkout |
| 12 | Eng | `rg --no-ignore --hidden --no-follow` | Mechanical | P1 | PR can't hide references | Default rg |
| 13 | Eng | Fetch base and merge base; local `git diff` as the only diff source | Mechanical | P5 | Shallow clone and API truncation | Compare API patches |
| 14 | Eng | Pin to fetched SHA; out-of-date summary on head move | Mechanical | P1 | Force-push races | Pin to API head |
| 15 | Eng | Redefine removed-still-used on head refs; add `moved` class and fixture | Mechanical | P1 | Original rule couldn't work | — |
| 16 | Eng | Change classes as sets; decorators in header; container bodies exclude children; body-field table | Mechanical | P1, P5 | Misclassification of common cases | Exclusive classes |
| 17 | Eng | Symbol IDs with `@start_byte`; `k > 8` → unresolved; Python BFS walk; `in_degree` | Mechanical | P5 | PK collisions, edge blowup, CTE complexity | Recursive CTE |
| 18 | Eng | Converse `stopReason` table, pairing on forced finish, no `toolChoice`, rule-enforcing fake, recorded transcripts | Mechanical | P1 | ValidationException risks | Single-tool forced request |
| 19 | Eng | Per-model token budgets | Mechanical | P3 | Claude fallback would exceed cost target | Single 150k budget |
| 20 | Eng | Parse in killable process pool | Mechanical | P1 | Native crashes, removed timeout API | In-process with timeout |
| 21 | Eng | Contract use = normalized path + field within 30 lines; resolve `$ref` | Mechanical | P1 | Too loose and too strict | Name-only search |
| 22 | Eng | Module/callback refs → `<module>` entry symbol; single partial-index rule | Mechanical | P5 | Missed entry points; circular fallback | — |
| 23 | Eng | Pickaxe-based mining, blind labeling, 2-of-3 runs, Wilson intervals, inline vs summary catches | Mechanical | P1 | Biased, underpowered eval | Mining with own change detection |
| 24 | Eng | Build grep-only arm in week 1 with day-8 go/no-go | Mechanical | P3, P6 | Cheapest test of the core bet | Arm built last |
| 25 | Eng | Schedule 3 → ~4 weeks | Taste | P1 | Replay mining is the critical path | 3 weeks with deeper cuts |
| 26 | Eng | Cut TS arity adapter (Python only) | Taste | P3 | TS compiler covers it | Py + TS adapters |
| 27 | Eng | OpenAPI-only contract parsing; others raw to agent | Mechanical | P3 | Bandwidth's format unknown | All formats |
| 28 | Eng | Stage-2 S3 cache → TODOS.md | Mechanical | P3 | Not needed at demo scale | Stretch milestone |
| 29 | Eng | Keep same-SHA dedupe and re-run flag | Taste | P1 | Cheap; prevents duplicate reviews | Cut (eng reviewer) |
| 30 | Eng | Add `fixture/hostile` | Mechanical | P1 | Tests the new security rules | — |
| 31 | DX | Fix local command; `--post` required to post locally; ref fallback; `make fixtures` | Mechanical | P5 | Documented command didn't match CLI | — |
| 32 | DX | `make doctor` | Mechanical | P1 | Day-1 credential/model blockers | — |
| 33 | DX | Walking skeleton milestone (day 2 dry run, day 5 stub review) | Mechanical | P6 | Hello world was day 10–18 | — |
| 34 | DX | `model: <id> \| none`, `--model`, flag mapping table | Mechanical | P5 | Three inconsistent ways to control the model | — |
| 35 | DX | Cheap `make eval` default, `YES=1` for full matrix | Mechanical | P5 | Default was ~9 h / ~$27 | — |
| 36 | DX | Configuration reference table, `checks.*` toggles, `--config`, keyed errors, `max_behavior_depth` | Mechanical | P1 | Contradictory, undocumented config | `max_depth` |
| 37 | DX | Finding IDs, rule vs model label, run link, plain-language summary headers, "What is this?" link | Mechanical | P5 | Jargon; no traceability | — |
| 38 | DX | Feedback: reactions via `make feedback`; skip resolved/👎 fingerprints on later commits | Taste | P1 | Repeated rejected findings erode trust | Defer to roadmap |
| 39 | DX | Failure comment with cause, fix and run link; problem/cause/fix message catalog | Mechanical | P1 | Bare 😕 | Job summary only |
| 40 | DX | Rename `--full` → `--rerun`; `make query`; `make index REV=` | Mechanical | P5 | Misleading names | — |
| 41 | DX | README troubleshooting, INSTALL.md, CONTRIBUTING.md; `AWS_PROFILE` for development | Mechanical | P1 | Install/tuning undocumented; 12-hour keys | — |
| 42 | DX | Keep gpt-oss default despite DX reviewer's "may be dead" (contradicted by today's CloudShell test) | Taste | P6 | Verified working; `make doctor` guards it | Switch default now |

## GSTACK REVIEW REPORT

| Review | Trigger | Why | Runs | Status | Findings |
|--------|---------|-----|------|--------|----------|
| CEO Review | `/plan-ceo-review` (via /autoplan) | Scope & strategy | 1 | CLEAR (SELECTIVE EXPANSION) | 9 outside-voice findings (2 critical); premises revised with user; 7 applied, 2 taste decisions |
| Codex Review | `/codex review` | Independent 2nd opinion | 0 | Unavailable | Codex CLI not installed; Claude subagents used for every phase |
| Eng Review | `/plan-eng-review` (via /autoplan) | Architecture & tests (required) | 1 | CLEAR (PLAN) | 2 critical + 10 high + 7 medium; all applied; 3 schedule/scope taste decisions; test plan written |
| Design Review | `/plan-design-review` | UI/UX gaps | 0 | Skipped | No UI scope |
| DX Review | `/plan-devex-review` (via /autoplan) | Developer experience gaps | 1 | CLEAR (POLISH) | 3 critical + 8 high + 6 medium; all applied except default-model change; time to first dry run: ~day 10 → day 2 |

- **CROSS-PHASE THEMES:** (1) Evaluation validity: CEO (self-graded mock repo) and eng (biased mining, underpowered held-out set) independently. (2) Model availability: CEO and DX both flagged the gpt-oss EOL date; resolved with `make doctor`, `model: none` and the spike. (3) Trust in output: eng (stated limits, ambiguity) and DX (jargon, no feedback path, no traceability).
- **UNRESOLVED:** 0. Taste decisions 8, 9, 25, 26, 29, 38, 42 are listed for the final approval gate.
- **VERDICT:** CLEARED for implementation pending approval of taste decisions.
