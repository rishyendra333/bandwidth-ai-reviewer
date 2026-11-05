# TODOS

Deferred work for the blast radius reviewer, from the Oct 4, 2026 /autoplan review. See [docs/spec.md](docs/spec.md) and [docs/implementation-plan.md](docs/implementation-plan.md).

## P2 — Live pilot on a real repo

- **What:** Install the workflow on one real repo (a Bandwidth repo if allowed, otherwise an open-source fork the team maintains), run it on 10+ live PRs, collect 👍/👎 with `make feedback`.
- **Why:** The replay set measures recall on history; only live use measures the parent spec's useful-comment rate and whether people come back.
- **Context:** Needs milestones 5 and 6 done and the replay precision target met. `INSTALL.md` is the install guide.
- **Effort:** M (human ~1 week elapsed, mostly waiting for PRs) → with CC: S for setup.
- **Depends on:** Bandwidth's permission for a pilot repo, or a chosen OSS fork.

## P2 — Stage-2 graph cache in S3

- **What:** `index-main.yml` on push to `main` builds `graph.sqlite` and uploads it to `s3://<bucket>/graphs/<owner>/<repo>/<sha>.sqlite` via GitHub OIDC; PR runs start from the merge base's graph and re-index only changed files.
- **Why:** Indexing time grows with repo size; the replay repo measurement in milestone 1 tells us whether it matters.
- **Pros:** Faster PR runs on large repos; the same layout is reused by the GitHub App.
- **Cons:** Adds AWS setup (bucket, IAM role, OIDC trust) and an incremental-indexing equivalence test.
- **Context:** Spec "Storage" table, stage 2. `actions/cache` keyed on SHA is the no-AWS alternative.
- **Effort:** M → with CC: S.
- **Depends on:** Milestone 1 timing on the replay repo exceeding ~60 s.

## P3 — More parameter adapters

- **What:** Arity adapters for the languages Bandwidth uses beyond Python (Java, Kotlin, Go, TypeScript as needed).
- **Why:** Untyped or loosely typed code benefits most; typed languages are mostly covered by compilers.
- **Effort:** S per language.
- **Depends on:** Bandwidth's language answer.

## P3 — Protobuf, GraphQL and migration contract parsing

- **What:** Parse these contract types into contract keys like OpenAPI does today, instead of passing raw diffs to the agent.
- **Why:** Bandwidth's API definitions may not be OpenAPI.
- **Effort:** S–M per format.
- **Depends on:** Bandwidth's contract answer.

## P3 — SCIP as an optional precise source

- **What:** Run `scip-python`/`scip-typescript`/`scip-go` in a separate job without secrets (dependencies installed there), upload the index as an artifact, and use its edges instead of the heuristic ones when present.
- **Why:** Removes name-collision false positives for those languages.
- **Cons:** A second job, toolchains per language, and a trust boundary between the two jobs.
- **Effort:** L → with CC: M.
- **Depends on:** Evaluation showing resolution errors are a large share of false positives.

## P3 — Cross-repo consumers

- **What:** Load graphs from several repos and join them on contract keys and package exports.
- **Why:** Bandwidth's largest real blast radius is likely API changes reaching SDKs and services in other repos.
- **Effort:** L.
- **Depends on:** Stage-2 storage and the GitHub App.
