# agents/: guide for AI assistants

One folder per review agent. Read the root [AGENTS.md](../AGENTS.md) first, and
[docs/ADDING-AN-AGENT.md](../docs/ADDING-AN-AGENT.md) for the full interface.

## Shape of an agent

```text
agents/<name>/
  manifest.yaml   name, version, owner, prefix, aliases, applies_to, models, budgets, tools, thresholds, caps,
                  memory_mb, timeout_s. Schema: bwr.models.AgentManifest. Terraform builds one Lambda from it
  prompt.md       the system prompt, versioned with the agent
  agent.py        class Agent(BaseAgent): applies_to() → candidates() → run()
  rules/          deterministic checks: regexes, rule tables, packet builders
  tests/          unit tests; recorded model replies (no AWS, no network)
  eval.yaml       which eval sets gate this agent, and its targets
  README.md       what it catches, what it doesn't, known false positives
```

The flow inside `run()` is always: deterministic **candidates** → `sdk.judge` (confirm / demote / reject) →
`sdk.verify_all` for model-only findings → `self.result(sdk, findings)`.

## Rules

- Read code only through `bundle` (`bundle.read`, `bundle.lines`, `bundle.files`, `bundle.graph()`). Call models
  only through `sdk`. No `requests`, `boto3`, `subprocess`, `open()` on repo paths, `exec` or `eval`.
- Never let the model drop a `deterministic=True` finding. `sdk.judge` enforces this; don't work around it.
- Keep the agent useful with no model: return rule findings and let `sdk` add the "model step didn't run" note.
- Report the confidence you believe. Don't hand-tune `thresholds.min_confidence` to pass a test; it is set by
  `evals calibrate`.
- Agents are equal. Don't add priority, ordering or cross-agent special cases. Same-line overlap between agents is
  handled by the findings pipeline's group stage.
- Bump `version` in `manifest.yaml` when you change `prompt.md`, rules or behavior. Findings and feedback are stored
  per agent version.
- Don't paste eval cases or answer keys into prompts, rules or tests.

## Changing a prompt

Prompts are CODEOWNERS-protected and change results in ways unit tests can't see. After editing:
1. `uv run pytest -q agents/<name>/tests`.
2. Ask the user before any live check. The usual fixed check is `fixture-null-return`, `fixture-rounding` (must be
   caught) and `fixture-clean-refactor` (must stay silent) in `../blast-radius-demo`.
3. Note the change and the result in the evals repo's `runs/prompt-tuning.md`.

## Adding an agent

1. `uv run bwr new-agent <name>`, then fill in the files above.
2. Add the agent to the CI matrix in `.github/workflows/ci.yml` (job `agent`) and its tests folder to `testpaths`
   in `pyproject.toml`. These two are not automatic.
3. Add fixture PRs in `../blast-radius-demo` and cases in `../bandwidth-reviewer-evals`.
4. `uv run bwr validate && uv run pytest -q`.
5. Ship it paused (`paused_agents` in AppConfig) with `shadow` on until it passes its release gate.

## Current agents

| Agent | State |
| --- | --- |
| `blast-radius` | Oldest and most tested; uses the code graph heavily |
| `conventions` | Only runs when the repo has `.github/bandwidth-reviewer/conventions.md`. Reading `AGENTS.md`/`CLAUDE.md` is planned (quality plan, change 2) |
| `infra` | Rules for Terraform/CDK/CloudFormation cost and a few perf patterns |
| `security` | Exactly four rules, by design. Discovery passes are planned (quality plan, change 5) |
| `tests` | Largest agent; uses the graph's test map and CI coverage when available |
