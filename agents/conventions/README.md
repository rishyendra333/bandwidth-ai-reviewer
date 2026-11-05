# conventions

Flags violations of **this team's own written rules**, and nothing else. Each finding cites its rule
("Per C-07: …"). The rules live in `conventions.md`, which the learner proposes from past review comments and
a person edits and commits (spec 7.3). Aliases: `style`.

| Piece | File |
| --- | --- |
| Reviewer | `agent.py` (+ `prompt.md`) |
| Learner (pure functions, called by the Learner Lambda) | `learner.py` (+ `rules/learner_topics.yaml`) |
| The file format, parser and renderer | `conventions_md.py` |

## Where the conventions come from

In order:
1. `ctx.knowledge["conventions"]["text"]`: the learner's snapshot, set by Prepare until someone commits the file.
2. The committed file **at the merge base**: `agents.conventions.file` in `.github/bandwidth-reviewer.yml`, or
   `.github/bandwidth-reviewer/conventions.md`. A PR that adds or edits the file is not reviewed against its own
   version.

With neither, the agent is listed as "Not run: no conventions set up for this repo". If it is run anyway, it
returns no findings and the note "Conventions not set up yet: `@bandwidth-reviewer learn`".

## The `conventions.md` format

````markdown
# Conventions

### C-07: Use the shared HTTP client
Call `http_client.get`, never `requests` directly: it adds retries, timeouts and tracing.
Wrappers in `src/http/` may use requests.

Applies to: `src/**/*.py`, `scripts/*.py`
Severity: medium
Pattern: `\brequests\.(get|post|put|delete)\(`
Bad:
```python
requests.get(url)
```
Good:
```python
http_client.get(url)
```
Examples: [#12](https://github.com/org/repo/pull/12#discussion_r1) (seen 4 times from 3 reviewers)
````

- **A rule starts** at a heading or list item naming its ID, `C-NN`. The parser is lenient: `### C-07: Title`,
  `- **C-07: Title**`, `1. C-7 Title`, `* [C-07] - Title` all work, and `C-7` is read as `C-07`. A rule ends
  at the next rule or at any other heading (so you can group rules under `## API` sections).
- **Description:** every line that isn't a field. Shown to the model and in findings.
- **`Applies to:`** comma- or space-separated globs (`**/` = any folders, `*` within a folder, `{ts,tsx}`
  alternatives; a glob without `/`, like `*.ts`, matches the file name anywhere). Without it, the rule applies
  to every changed source file (by extension or detected language), and never to docs or config.
- **`Pattern:`** a regex (in backticks, or `/like this/`). Every **added** line in a file the rule applies to
  that matches it becomes a deterministic finding (at most 3 per rule per file). Nested quantifiers such as
  `(a+)+` are refused (RE2 is used when installed); a refused pattern disables only that rule's pattern, and
  the summary says so.
- **`Severity:`** `low` or `medium` (default medium). Conventions are never high: `high`/`critical` are read
  as medium and the summary notes it.
- **`Bad:` / `Good:`** inline code or a fenced block on the next lines. `Good:` is shown as the possible fix
  on pattern findings. `Don't:`/`Avoid:` and `Do:`/`Prefer:` are accepted too.
- **`Examples:`** links to the review comments the rule was learned from. Informational.
- Bold field names (`**Applies to:**`) and list bullets before fields are fine.

## Reviewer

1. `applies_to`: conventions exist, have at least one numbered rule, and at least one changed file matches a
   rule. Otherwise "Not run" with the reason.
2. `candidates`: `Pattern:` matches on added lines → `rule: conventions/C-NN`, deterministic.
3. `run`:
   - Pattern candidates go to `sdk.judge`, which can confirm or **demote** them (to the summary, as a
     question), never drop them, and can lower but not raise severity.
   - One `sdk.loop` gets the rules, the hunks of matching files (with the rules that apply to each) and the
     pattern hits already found. Tools: `read_file`, `grep`, `get_diff`, `get_conventions`, `list_dir`; the
     `submit_findings` schema restricts `rule` to the listed IDs.
   - Model findings are dropped (recorded in `dropped`) when the rule isn't in the file (`schema_invalid`),
     the line wasn't added by this PR or the rule's globs don't cover the file (`ignored`), or a pattern hit
     already covers it (`merged`). The body is made to start with "Per C-NN: ". Severity is clamped to
     low/medium. Below 0.85 confidence a finding becomes a question. Then `sdk.verify_all`.
   - With no model: pattern findings only, plus the SDK's "model step didn't run" note.

## Learner

`learn(comments, sdk_like, linter_config_files) -> (markdown, stats)`. Input comments are dicts
`{pr, author, author_association, body, path, line, url, created_at}` (optional `author_type`).

1. Counts only `OWNER`/`MEMBER`/`COLLABORATOR` reviewers; skips bots (`[bot]`, `-bot`, `author_type: Bot`,
   known bot names), empty comments, bot commands and duplicates. Quoted replies, suggestion blocks and HTML
   comments are removed from bodies.
2. `extract_rules`: `sdk_like.structured(system, prompt, "submit_labels", schema)` labels 25 comments per call
   (convention / bug / question / praise / other) and gives each convention a key, title, description,
   category, globs, examples and an optional regex. A batch the model doesn't answer, or every batch without a
   model, uses the deterministic fallback: "use X instead of Y" phrases (with a pattern when Y is backticked
   code), then the keyword topics in `rules/learner_topics.yaml`.
3. Clusters by the same normalized key or title-token Jaccard ≥ 0.5; keeps clusters with ≥ 3 distinct comments
   from ≥ 2 distinct reviewers; attaches up to 3 example links (distinct PRs, newest first). A model-proposed
   `Pattern:` is kept only if at least 2 comments in the cluster agree on it, and only if it passes the same
   regex safety check.
4. When `linter_config_files` configure a linter or formatter (eslint, prettier, ruff, black, isort, flake8,
   pylint, biome, rubocop, golangci-lint, stylelint, editorconfig), drops rules about formatting, line length,
   quotes, semicolons, import order, unused imports and whitespace.
5. `render_conventions_md(rules)` numbers rules `C-01 …` by how often they were asked for, under a header
   saying "Proposed by @bandwidth-reviewer learn. Edit and commit this file to …". The output parses back to
   the same rules (tested).

## What it doesn't catch / known false positives

- Anything not written down as a rule. That's deliberate.
- `Pattern:` checks are line-based: they also match inside comments and strings. The judge demotes those, but
  without a model they're posted. Write narrow patterns.
- No multi-line patterns, and a pattern can't express "unless wrapped by X"; leave those rules to the model.
- The keyword fallback in the learner only knows generic topics; repo-specific rules ("use our `Money`
  type") need the model or a "use X instead of Y" phrasing.
- Linter detection is file-based: it doesn't read which lint rules are enabled, so a repo with ruff but no
  import sorting still loses an "import order" rule.

## Run it

```bash
uv run pytest agents/conventions/tests -q
uv run bwr review --repo-path <repo> --base origin/main --head <branch> --agents conventions
```
