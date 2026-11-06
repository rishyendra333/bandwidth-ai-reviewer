# Adding an agent

Target: one afternoon from an empty folder to a first eval run. The design rules are in [production-spec.md](production-spec.md) section 5.

## 1. The folder

```text
agents/<name>/
  manifest.yaml   # name, version, owner, prefix, applies_to, models, budgets, tools, thresholds, caps
  prompt.md       # the system prompt, versioned with the agent
  agent.py        # class Agent(BaseAgent): applies_to(), candidates(), run()
  rules/          # deterministic checks: regexes, rule tables, scanners' rule files
  tests/          # unit tests and recorded-model tests (no AWS, no network)
  eval.yaml       # the eval sets that gate this agent, and its targets
  README.md       # what it catches, what it doesn't, known false positives
```

`bwr new-agent <name>` creates it from a template. Terraform creates one Lambda function per `manifest.yaml`, and the manifest's `memory_mb` and `timeout_s` size it. The manifest schema is `bwr.models.AgentManifest`; `bwr validate` checks every manifest.

## 2. The interface

```python
from bwr.agent import BaseAgent
from bwr.models import AgentResult, Applicability, Candidate

class Agent(BaseAgent):
    def applies_to(self, ctx, bundle) -> Applicability:      # plain code; False lists the agent as "Not run: <reason>"
        ...
    def candidates(self, ctx, bundle) -> list[Candidate]:     # deterministic leads; no model
        ...
    def run(self, ctx, bundle, cands, sdk) -> AgentResult:    # candidates → judge → verify → findings
        ...
        return self.result(sdk, findings)
```

- `ctx` is a `bwr.models.ReviewContext`:
  - `ctx.diff[path]` is a `FileDiff` with `added`, `valid` (commentable), `hunks`, `patch`, `status` and `language`
  - `ctx.changed_symbols` lists functions whose signature or body changed
  - `ctx.config` is the repo config; `ctx.config.for_agent(name)` gives this agent's settings
- `bundle` is the only way to read code:
  - `bundle.read(path)`, `bundle.read(path, side="base")`, `bundle.lines(path)` and `bundle.files()`
  - `bundle.graph()` returns the tree-sitter code graph (built once, shared)

  It reads git objects only. There's no checkout, no network and no subprocess beyond git.
- `sdk` is a `bwr.sdk.AgentSDK`:

  | Call | What it does |
  | --- | --- |
  | `sdk.judge(cands, instructions)` | Batched confirm / demote / reject. Deterministic candidates can't be rejected, only demoted. With no model, verdicts come back `unjudged` |
  | `sdk.loop(system, packet, toolbox=sdk.tools(extra))` | A tool-use loop. Returns raw finding dicts. Budgets come from the manifest |
  | `sdk.structured(system, prompt, tool_name, schema)` | One model call that answers in a fixed shape |
  | `sdk.verify_all(findings)` | A fresh call per model finding that sees only the finding and its cited code |
  | `sdk.to_finding(raw)`, `sdk.from_candidate(c)` | Build `Finding`s. Invalid ones are recorded as `schema_invalid` |
  | `sdk.demote(f, reason)`, `sdk.drop(f, reason)` | Move a finding to the summary, or remove it with a recorded reason |
  | `sdk.model_available()` | False with no credentials, with `model: none`, or with no recording in replay mode |
  | `sdk.snippet(path, line)` | Masked code with line numbers, for prompts |

## 3. Rules

1. **The model can't drop deterministic findings,** only demote them. `sdk.judge` enforces it; the summary counts demotions.
2. **Model-only findings go through `sdk.verify_all`.**
3. **Evidence must exist at the head commit.** Every `evidence` entry is `path:line`, and `quotes` must appear verbatim. The findings pipeline drops anything else as `unverified_evidence`.
4. **Report the confidence you believe.** The pipeline applies the calibrated `thresholds.min_confidence`, which `evals calibrate` sets, and the caps.
5. **Without a model, still return deterministic findings,** and say what didn't run (`sdk` adds the note).
6. **Secrets never reach a model or a comment.** `sdk` masks prompts and tool output; findings name only the type and first 4 characters.
7. **No network, no subprocesses, no `exec`/`eval`.** Agents run in a VPC with no internet; tests should prove it too.

## 4. Run it

```bash
uv run bwr review --repo-path ../blast-radius-demo --base origin/main --head origin/fixture/rounding --agents <name>
uv run bwr review ... --agents <name> --replay agents/<name>/tests/transcripts      # recorded model replies, no AWS
uv run bwr review ... --agents <name> --record agents/<name>/tests/transcripts      # live; saves replies for replay
uv run pytest agents/<name>/tests
```

Then add its eval set and run `evals run --reviewer bwr --set regression --agent <name>` in bandwidth-reviewer-evals.

## 5. Ship it

1. Open a PR. CI runs the same checks it runs for every agent (`.github/workflows/ci.yml`, job `agent`): lint, unit tests, and the agent's fixture PRs from the smoke set. Add the agent's name to that job's matrix, add fixture PRs to blast-radius-demo, and add their cases to bandwidth-reviewer-evals.
2. Until it passes its `release` gate, keep it in AppConfig `paused_agents` and turn on its `shadow` flag: it runs on real reviews, and its findings are logged, not posted.
3. After it passes, remove it from `paused_agents`. A bare `review` then runs it whenever it applies, like every other agent.
