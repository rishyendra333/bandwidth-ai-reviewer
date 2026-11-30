# Making the reviewer good: gap analysis and plan

Nov 10, 2026 · Status (Nov 30): decision 1 was **no sixth agent**. Skip change 1 and the
correctness items in phases 0 and 2; the rest of the plan stands. Based on the prompt-tuning runs
(`../bandwidth-reviewer-evals/runs/prompt-tuning.md`), the dry run, the case stats and the code.

## Verdict

The prompt work was necessary but nowhere near enough. It fixed the verifier throwing out real bugs, the
blast-radius agent's narrow idea of a break, and one source of invented comments. Even so, the reviewer can't
reach most of the issues in the benchmark, for four structural reasons that prompts can't touch:

1. **Half the issues belong to no agent.** 1,309 of 2,516 real expected issues (52%) are `general`: ordinary bugs
   inside the diff (inverted conditions, a missing `await`, the wrong variable). None of the five agents is built
   to look for them. Blast-radius picks a few up by accident, which is why so many qodo "blast-radius" labels are
   really in-diff logic bugs.
2. **Conventions never runs on these repos.** It reads only `.github/bandwidth-reviewer/conventions.md`. The qodo
   repos keep their rules in `AGENTS.md` / `CLAUDE.md` (dify's `AGENTS.md` is literally "Compliance Rules"), and
   those rules are the source of the 485 conventions labels. Recall for 19% of all issues is 0 by construction.
3. **Security, infra and tests only call the model when a rule fires.** Recall is capped by four narrow security
   rules, a handful of perf patterns and "untested function". The dify-12 LIKE-escaping bug and the dify-10 Redis
   bug were never looked at. Security and infra also skip C#, Rust, Swift, Kotlin and Go, which most qodo repos use.
4. **The model sees too little and runs out of time.** The verifier sees ±6 lines and the judge ±4, never the old
   code. Building the graph uses up the 300 s budget on big repos (4 of 10 dry-run timeouts, and a real dify-6
   bug lost). Blast-radius burns 90k–150k tokens resending history.

On top of that, **only Haiku 4.5 is available**, and **the evals can't yet tell good from bad**: labels are noisy,
no independent judge model is available, and the real cost of a benchmark is about 10× what was planned.

## Ranked changes

Ranked by expected gain per unit of effort. "Recall ceiling" is the share of real expected issues the change makes
reachable at all.

| # | Change | Why | Recall ceiling | Effort |
| --- | --- | --- | --- | --- |
| 1 | **Correctness agent** (new, model-first): review each changed hunk with its enclosing function, the PR description and the old code, for logic bugs; strict verify | Owns the 52% `general` bucket and most qodo "blast-radius" labels; language-agnostic | +~50% | 3–4 days |
| 2 | **Conventions reads repo instruction files**: `AGENTS.md`, `CLAUDE.md` (root and per-folder), `CONTRIBUTING.md`, `.cursor/rules`, `.github/copilot-instructions.md`; turn free-form rules into C-NN with a lenient parser plus one cached model call | Turns on an agent that never runs today; every modern repo has these files | +~19% | 1–2 days |
| 3 | **Fix time budgets**: start each agent's deadline after shared prep; cache the code graph per (repo, merge base); give verify its own reserved seconds | Ends the big-repo timeouts and lost findings | protects all | 1–2 days |
| 4 | **Better evidence for judge and verify**: pass the diff hunk (old and new lines), the enclosing function, cited caller lines, and, for security candidates, each interpolated name's assignment line | The main cause of wrong rejects (rounding, cal.com) and wrong confirms (dify-12) | precision and recall | 1 day |
| 5 | **Discovery passes for security and infra**: one model pass over the diff per agent, scoped to its categories (injection including LIKE/escape, authz, SSRF, path traversal, TLS/cert checks; N+1, unbounded loops, missing timeouts, caches); results go through verify | Removes the rule cap; covers languages without rules | +~5–8% | 2 days |
| 6 | **Token and cost control in the loop**: trim old tool results, smaller `read_file` windows, Bedrock prompt caching on the packet, per-tool-call budget | Blast-radius alone is about $0.10–0.16 per real PR; the spec target is a median under $0.25 for all agents | cost | 1 day |
| 7 | **Tests agent beyond "untested function"**: flag changed tests that assert the new (wrong) value, stale test names or docstrings after a rename, brittle private-attribute asserts; let a confirmed judgment raise `low`→`medium` | Most `tests` labels are about test quality, which the agent doesn't check; today almost everything goes to the summary | +~4% | 1–2 days |
| 8 | **Group twin changes** (sync/async copies, same edit in parallel files) into one finding listing every location | redis-py findings landed on the twin and didn't match | small | 0.5 day |
| 9 | **Calibrate floors per agent** with `evals calibrate` once judged findings exist, replacing hand-set 0.75–0.85 | Precision targets come from measurements (spec goal 4) | — | 0.5 day |
| 10 | **Infra applicability** includes Redis/cache clients, queues and ORM calls | dify-10 never ran | small | 0.5 day |

What I'd **not** do: more prompt tuning of the existing five agents before 1–4 land. Their remaining misses come
from what they're allowed to look at, not how they're asked.

## The evaluation has to be fixed first

You can't tell whether any of the above helps without these, and some of them cost money:

- **Label hygiene** (no model): drop or mark `unreachable` any expected issue whose file/line isn't in the PR's
  final diff (2 of the 5 swe-prbench cases I checked); re-run `evals categorize` with a model and hand-check
  the sample, because keyword categories put changelog wording under `security`.
- **Ownership**: map `general` to the new correctness agent in `categorize.py`, so recall for it is reported.
- **Recall definition**: today only inline comments count as caught. Decide whether a summary finding counts
  (I'd count it as half, or report both).
- **Judge**: precision needs `EVAL_JUDGE_MODEL`, which must differ from the reviewer and be stronger. With Haiku
  only, there is no valid judge, so precision can only be grounded (matched or not), and most findings stay
  "unjudged".
- **Real cost**: fix the price table in `src/bwr/sdk/client.py`. At real Haiku prices a full review is about
  $0.15–0.30 per PR, so the planned "smoke ×3 + regression per agent with baselines" is closer to **$250–600**
  than $25–60, and a single 180-case regression run is about $30–50. The account's $1.67/day alarm allows
  roughly 6–10 real-repo reviews a day.

## Decisions needed from you

1. **Add a sixth agent for correctness?** The spec says "five agents, narrow, precision first". The data says
   half of what reviewers comment on is outside those five. Alternative: widen blast-radius to cover in-diff
   bugs. I recommend a separate agent: blast-radius stays about callers, and each gets its own eval and floor.
2. **Model and budget.** Haiku-only and $1.67/day can't support building and measuring this. Options: request
   Sonnet access on the UNC account, use a team or personal Bedrock/Anthropic key for evals only, or keep Haiku
   and run small samples (20–30 dev cases) per change.
3. **Recall: inline only, or summary too?**

## Plan

Each phase ends with the rules-only smoke gate (free) and a small model check on dev cases. Test and holdout stay
untouched until phase 3.

**Phase 0: measure correctly (2 days, about $0 to $3)**
- Fix the cost table; add unreachable-label filtering; re-categorize labels with a model; map `general` →
  `correctness`; settle the recall definition.
- Pick a fixed **dev panel** of about 20 cases: 8 qodo (injected bugs, clean labels), 6 swe-prbench with
  reachable labels, 6 fixtures including clean ones. Run it once as the baseline.

**Phase 1: let the existing agents see and finish (4–5 days, about $3–5)**
- Changes 2 (conventions sources), 3 (time budgets, graph cache), 4 (judge/verify evidence), 6 (token control),
  8 (twins), 10 (infra applicability).
- Exit: no timeouts on the panel; conventions runs on qodo cases; blast-radius under 60k tokens per review; no
  new invented inline comments.

**Phase 2: cover what nobody reviews (5–6 days, about $5–10)**
- Change 1 (correctness agent, built from `docs/ADDING-AN-AGENT.md`), 5 (discovery passes), 7 (tests quality).
- Add cross-agent dedupe for correctness vs blast-radius on the same line (the pipeline's group stage already
  merges same-line findings; check that it does so here).
- Exit: on the dev panel, recall well above today's near-zero for `general` and conventions, with grounded
  precision ≥ 0.8 on what matches.

**Phase 3: calibrate and prove it (2–3 days, budget depends on decision 2)**
- Change 9 (calibrated floors) on dev results; then one regression run (test split) with 1 run per case, and a
  release run on holdout only for the go/no-go decision.
- Live pilot on one repo, with 👍/👎 feedback turned into eval cases (spec 11.4).

Total: roughly 3 weeks of focused work for one person, plus whatever the benchmark runs cost under decision 2.

## Already done (this week)

Prompt tuning for blast-radius, verify, tests judge and security judge, and keeping findings the verifier never
checked (summary-only, as questions). See `../bandwidth-reviewer-evals/runs/prompt-tuning.md`.
