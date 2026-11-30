# src/bwr/aws/: guide for AI assistants

The AWS runtime: one module in `handlers/` per Lambda function, each exposing `handler(event, context)`. Read the
root [AGENTS.md](../../../AGENTS.md) and [docs/pipeline-contract.md](../../../docs/pipeline-contract.md) (events, S3
keys, DynamoDB items, env vars, runtime flags) before changing anything here.

## Two kinds of function

| Outside the VPC (may call GitHub; never parse code) | Inside the VPC (parse untrusted code, no internet) |
| --- | --- |
| `ingress`, `dispatcher`, `events`, `fetch`, `progress`, `post`, `finalizer`, `token_broker`, `learner`, `purge` | `prepare`, `agent`, `aggregate`, `index` |

Don't move work across that line. Code parsing never goes in an outside function, and a GitHub call never goes in
an inside one.

## Rules

- **Everything external comes from `deps.py`.** Handlers call `get_deps()`; tests and `local.py` swap in moto and
  `bwr.github.fake` with `set_deps(...)`. Don't create boto3 or GitHub clients directly in a handler.
- **Every step is idempotent.** Deliveries are recorded once, a (repo, PR, head, agent set) is claimed once with a
  conditional write, Post looks for the run marker before posting, and progress updates carry a sequence number.
  Retries and redrives must be safe. Keep it that way.
- **Step Functions state holds only IDs, S3 keys and presigned URLs.** Never tokens, code or findings.
- **Only the token broker signs as the App.** Callers get a token scoped by the broker alias they invoke, never by
  the request. Agents get no GitHub token and no S3 permissions, only presigned URLs.
- **Never fail red.** The check run ends `success` or `neutral`. Failures end in a clear status comment
  (the finalizer covers crashes and timeouts).
- **No code or findings in logs.** Log IDs, counts and reasons.
- A new env var, S3 key, DynamoDB item or flag must be added to `docs/pipeline-contract.md`, `settings.py` or
  `flags.py`, and to Terraform in `infra/`.

## Testing

`tests/aws/` runs every handler against moto and the fake GitHub. `tests/aws/test_e2e.py` and
`uv run python scripts/demo.py` run the whole pipeline through `local.py`. Neither needs an AWS account.
