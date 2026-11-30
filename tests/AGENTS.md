# tests/: guide for AI assistants

Platform tests. Each agent's own tests are in `agents/<name>/tests/`. Read the root [AGENTS.md](../AGENTS.md) first.

## Layout

| Path | Covers |
| --- | --- |
| `test_sdk.py` | Agent SDK: loop, judge, verify, masking, record/replay |
| `test_findings.py` | The findings pipeline and rendering |
| `test_registry_cli.py` | Registry, router and the `bwr` CLI |
| `code/` | Code graph and change detection |
| `github/` | Webhook, commands, auth, client, posting, status text (against `bwr.github.fake`) |
| `aws/` | Every Lambda handler against moto; `test_e2e.py` runs the whole pipeline through `bwr.aws.local` |

## Rules

- **Tests never touch the network, AWS or a real model.** Use moto, `bwr.github.fake`, `FakeClient` or
  `ReplayClient` from `bwr.sdk.client`, and `make_repo` / `make_bundle` from `bwr.testing` for throwaway git repos.
- **Never weaken or delete a test to make a change pass.** If a test encodes a design rule (demote-only judge,
  evidence checks, idempotency, no agent priority), the test is right.
- Test the behavior a user or the evals would see: findings, dropped reasons, posted text.
- Keep the full suite under a few minutes. It's ~360 tests and ~2 minutes today.

Run: `uv run pytest -q` (everything) or `uv run pytest -q tests/<path>`.
