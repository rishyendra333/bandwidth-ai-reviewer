# blast-radius agent

Finds **code outside the diff that a PR can break** (spec 7.4): callers of a changed function, importers of a renamed symbol, clients of a removed API field, config that names a handler. Alias `impact`.

**Applies when** a changed symbol's signature, name, location or behavior changed, a contract file (OpenAPI, `.proto`, GraphQL schema, migration) changed, or a file was removed or renamed. Otherwise: "Not run: no changed signatures, behavior or contracts".

## What it catches

| Rule | Kind | Placement |
| --- | --- | --- |
| `blast-radius/removed-still-used` | deterministic: a removed, renamed or moved name that code (or config) outside the diff still uses | inline |
| `blast-radius/arity-mismatch` | deterministic: a call that no longer fits the new signature (Python parameter adapter) | inline |
| `blast-radius/contract-field-removed` | deterministic: an OpenAPI operation or field removed while client code still reads it | inline |
| `blast-radius/behavior` (and `signature`, `renamed`, `moved`, `export`, `contract`) | model: a caller the PR didn't update now behaves incorrectly, with a concrete failing example; then `sdk.verify_all` | inline |

Every finding names the affected callers (`affected: ["app/bulk_send.py:21 estimate_cost"]`). A model finding without one is dropped (`schema_invalid`). A model finding that only restates a rule finding about the same symbol and callers is skipped.

## How it works

The code graph and change detection are platform code (`src/bwr/code/`), shared by every agent through `bundle.graph()`, `bundle.diff_context()` and the SDK tools (`get_symbol`, `get_callers`, `find_references`, `find_tests`). This agent adds:

| File | What |
| --- | --- |
| `rules/impact.py` | Walks callers of each changed symbol: 1 hop for signature and name changes, up to 3 for behavior. Stops at hubs and entry points. Builds the model's packet |
| `rules/contracts.py` | OpenAPI keys (with `$ref`s) at base and head, and their uses in client code |
| `rules/checks.py` | The three deterministic rules |
| `rules/config.py` | Settings from `agents.blast-radius` in the repo config |
| `agent.py` | candidates (rules) → `sdk.loop` with `prompt.md` → `sdk.verify_all`, the same recipe as every other agent |

Without a model, the rule findings still post, and the summary says the model step didn't run.

## Settings

In `.github/bandwidth-reviewer.yml` on the default branch:

```yaml
agents:
  blast-radius:
    hub_threshold: 20            # a symbol with more callers is a "hub": only samples are listed
    max_behavior_depth: 3        # hops for behavior changes (1-3)
    entry_points: ["app/api.py"] # walks stop here
    contract_globs: ["api/**/*.yaml"]   # added to the defaults
    checks: {arity-mismatch: on, removed-still-used: on, contract-field-removed: on}
```

An invalid value falls back to the defaults, with a note in the summary.

## Testing

- **Unit tests:** `uv run pytest agents/blast-radius/tests`. They build throwaway repos, offline, with a fake model.
- **Fixture PRs:** the `fixture/*` branches in [blast-radius-demo](https://github.com/rishyendra333/blast-radius-demo), scored by the smoke set in [bandwidth-reviewer-evals](https://github.com/rishyendra333/bandwidth-reviewer-evals). CI runs them for every agent the same way (`.github/workflows/ci.yml`, job `agent`).

## Limits

- One repo only: callers in other repos aren't seen.
- Dynamic calls (reflection, string dispatch, dependency injection) can be missed.
- When names repeat, name matching can link the wrong function. Low-confidence links are never used by the rules.
- The arity check is Python only. Other languages get signature changes through the model step.
