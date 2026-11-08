# Pipeline contract: Lambdas, Step Functions, data and environment

Nov 5, 2026 (updated with the handlers) · The interface between the Python handlers (`src/bwr/aws/`), the state machine (`infra/modules/pipeline/pipeline.asl.json`) and Terraform. The design is in [production-spec.md](production-spec.md) sections 4.3–4.5. Change this file in the same PR as both sides.

## Lambda functions

One container image (`Dockerfile` at the repo root) holds every function. Each Lambda sets `image_config.command` to its handler:

| Function | Handler | In VPC | Token broker alias | Triggered by |
| --- | --- | --- | --- | --- |
| ingress | `bwr.aws.handlers.ingress.handler` | no | — | API Gateway `POST /webhook` |
| dispatcher | `bwr.aws.handlers.dispatcher.handler` | no | `dispatcher` | SQS commands queue |
| events | `bwr.aws.handlers.events.handler` | no | `events` | SQS events queue |
| fetch | `bwr.aws.handlers.fetch.handler` | no | `fetch` | Step Functions |
| prepare | `bwr.aws.handlers.prepare.handler` | yes | — | Step Functions |
| agent (one per manifest) | `bwr.aws.handlers.agent.handler` | yes | — | Step Functions Map, by `live` alias ARN |
| progress | `bwr.aws.handlers.progress.handler` | no | `progress` | Step Functions Map |
| aggregate | `bwr.aws.handlers.aggregate.handler` | yes | — | Step Functions |
| post | `bwr.aws.handlers.post.handler` | no | `post` | Step Functions |
| finalizer | `bwr.aws.handlers.finalizer.handler` | no | `progress` | EventBridge: execution FAILED / TIMED_OUT / ABORTED |
| token-broker | `bwr.aws.handlers.token_broker.handler` | no | (is the broker) | Lambda invoke, one alias per caller |
| index | `bwr.aws.handlers.index.handler` | yes | — | events (push to default branch), on demand |
| learner | `bwr.aws.handlers.learner.handler` | no | `learner` | EventBridge Scheduler (weekly), `learn` command |
| purge | `bwr.aws.handlers.purge.handler` | no | — | EventBridge Scheduler (nightly), uninstall |

## Environment variables

Set by Terraform. Handlers read them through `bwr.aws.settings.Settings`.

| Variable | Used by | Meaning |
| --- | --- | --- |
| `BWR_ENV` | all | `dev` or `prod` |
| `BWR_TABLE` | all with state | DynamoDB table name (single table, `pk`/`sk`, TTL attribute `ttl`) |
| `BWR_RUNS_BUCKET` | fetch, prepare, agent, aggregate, post, purge, events, index | Run data bucket (events writes `raw/` for indexing) |
| `BWR_KNOWLEDGE_BUCKET` | prepare, index, learner, purge | Graphs, profiles, convention snapshots |
| `BWR_PROMPTS_BUCKET` | prepare | Prompt logs (only with `log_prompts: true`) |
| `BWR_COMMANDS_QUEUE_URL`, `BWR_EVENTS_QUEUE_URL` | ingress | SQS queues |
| `BWR_STATE_MACHINE_ARN` | dispatcher | The review state machine |
| `BWR_WEBHOOK_SECRET_ARN` | ingress | Secrets Manager secret: JSON `{"current": "...", "previous": "..."}` |
| `BWR_APP_ID` | token-broker | GitHub App ID |
| `BWR_APP_KEY_ID` | token-broker | KMS key ID of the App's private key (RSA_2048, SIGN_VERIFY) |
| `BWR_TOKEN_BROKER_FUNCTION` | GitHub callers | Broker function name; each caller invokes its own alias (`<name>:<caller>`) |
| `BWR_TOKEN_BROKER_ALIAS` | GitHub callers | That caller's alias name (`dispatcher`, `fetch`, …) |
| `BWR_ALLOWED_INSTALLATIONS` | ingress, dispatcher, events | Comma list of installation IDs; anything else is rejected |
| `BWR_TRIGGER` | ingress, dispatcher | `@bandwidth-reviewer` (prod) or `@bandwidth-reviewer-dev` |
| `BWR_APPCONFIG_APPLICATION`, `BWR_APPCONFIG_ENVIRONMENT`, `BWR_APPCONFIG_PROFILE` | dispatcher, prepare, agent | Runtime flags (read through the AppConfig Lambda extension on `localhost:2772`) |
| `BWR_AGENT_FUNCTIONS` | prepare | JSON `{"<agent>": "<live alias ARN>", …}`; plus `{"<agent>:shadow": …}` |
| `AGENT_NAME` | agent | Which agent this function runs |
| `BWR_MODEL_SONNET`, `BWR_MODEL_HAIKU` | agent, learner, index | Bedrock model or inference-profile IDs |
| `BWR_AGENTS_DIR` | all | `/var/task/agents` in the image |
| `BWR_GITHUB_API` | GitHub callers | `https://api.github.com` (GitHub Enterprise Server: its API URL) |
| `BWR_INDEX_FUNCTION` | events | Index function (invoked async on push to the default branch and on install) |
| `BWR_LEARNER_FUNCTION` | dispatcher | Learner function (invoked async by `learn`) |
| `BWR_PURGE_FUNCTION` | events | Purge function (invoked async on uninstall / repos removed) |
| `BWR_BOT_LOGIN` | dispatcher, events, post | The App's bot login, default `bandwidth-reviewer[bot]` (dev: `bandwidth-reviewer-dev[bot]`); only its own comments and threads are touched |
| `BWR_TMP_DIR` | fetch, prepare, agent, aggregate, index, events | Work directory, default `/tmp` |

## Runtime flags (AppConfig, JSON)

```json
{"kill_switch": false, "paused_orgs": [], "default_agents": "all",
 "paused_agents": [], "shadow_agents": [], "quotas": {"per_user_daily": 30, "per_repo_daily": 100, "per_org_daily": 1000}}
```

`default_agents` is `"all"` (every enabled agent whose `applies_to` passes) or a list of agent names. Without the extension (tests, local), `bwr.aws.flags` returns these defaults.

## Data in S3 (spec 4.4)

| Key | Written by | Contents |
| --- | --- | --- |
| `raw/<owner>/<repo>/<head_sha>.tar.gz` | fetch | A bare git repo holding base, head and merge-base commits (git objects only) |
| `runs/<run_id>/bundle.tar.gz` | prepare | `context.json` + `git/` (that bare repo) |
| `runs/<run_id>/agents/<agent>.json` | agent | `AgentResult` JSON (the agent's part of bwr.review/v1) |
| `runs/<run_id>/review.json` | aggregate | `Review` JSON: inline comments, summary, findings, dropped |
| `runs/<run_id>/contract.json` | aggregate | The full `bwr.review/v1` document (what the eval runner reads) |
| `runs/<run_id>/agents/<agent>.shadow.json` | agent (shadow alias) | Shadow output: stored, never posted |
| `graphs/<owner>/<repo>/<sha>.sqlite` (knowledge bucket) | index | Code graph of the default branch's head |

## State machine input and outputs

**Execution input** (from the dispatcher; execution name = `run_id`):

```json
{"run_id": "r-1a2b3c4d", "installation_id": 123, "repo": "org/name", "repo_id": 456, "pr": 12,
 "head_sha": "<40 hex>", "agents": ["security"], "run_all": false, "full": false, "default_request": false,
 "requested_by": "octocat", "status_comment_id": 789, "check_run_id": 1011, "trigger_comment_id": 1213}
```

`run_id` = `r-` + the first 8 hex of sha256(delivery ID). `agents` is the dispatcher's routed set. `default_request`
is true when the command named no agents (a bare `review`): Prepare then narrows `agents` by the repo config's
`agents.default` (spec 5.2 step 2), which the dispatcher can't read.

Each Lambda returns its input plus its own keys (states use `ResultPath` to merge):

| State | Adds |
| --- | --- |
| Fetch | `fetch: {raw_key, base_sha, head_sha, merge_base, title, body, author, html_url, default_branch}` |
| Prepare | `prepare: {bundle_key, items: [ {agent, function_arn, run_id, bundle_url, out_url, out_key, shadow} ], not_run: {agent: reason}, unknown: {name: suggestion}}` |
| Map over `$.prepare.items` | `results: [ {agent, status, out_key, detail} ]` (Catch inside each iteration records `status: "error"`) |
| Aggregate | `aggregate: {review_key, contract_key, counts, clean}` |
| Post | `post: {review_id, status_line}` |

The agent function receives one Map item and returns `{agent, run_id, status, out_key, detail, shadow}`. The
Progress task receives `{"run_id": …, "result": <that output>}` (or the output itself; it carries `run_id`) and skips
shadow results. Errors the finalizer recognizes by Step Functions error name: `ForcePushed` (raised by Fetch when the
head commit no longer exists) → the force-push message; anything else → "internal error". Presigned URLs expire in 15 minutes. Step Functions state never holds tokens, code or findings.

## DynamoDB items (single table)

| `pk` | `sk` | Attributes | TTL |
| --- | --- | --- | --- |
| `DELIVERY#<id>` | `DELIVERY` | received | 7 days |
| `CLAIM#<repo>#<pr>#<head>#<agentset>` | `CLAIM` | state (`dispatching` / `running` / `done` / `failed`), run_id, status_comment_id, check_run_id, started | 1 day |
| `RUN#<run_id>` | `RUN` | claim key, repo, pr, head, agents, seq, agent states, status_comment_id, check_run_id, started, terminal | 30 days |
| `REPO#<repo>` | `FP#<fingerprint>` | state (`posted` / `resolved` / `dismissed_wrong` / `dismissed_wontfix`), agent, version, pr, comment_id, by | none (purged on uninstall) |
| `REPO#<repo>` | `INDEX` | latest indexed sha, at | none |
| `REPO#<repo>` | `SETUP` | profile, conventions status | none |
| `QUOTA#<scope>#<id>#<yyyy-mm-dd>` | `QUOTA` | count | 2 days |
| `FEEDBACK#<repo>` | `<fingerprint>#<ts>` | signal, agent, version | 400 days |
| `INSTALL#<id>` | `INSTALL` | account, repos, allowed, deleted, purged | none |
| `REPO#<repo>` | `PR#<pr>#REVIEW#<agentset>` | review_id, head, run_id, url (the last review by this agent set: "Superseded by") | none |
| `REPO#<repo>` | `PR#<pr>#LAST` | review_id, head, run_id, url, agents (for `status`) | none |
| `REPO#<repo>` | `PR#<pr>#HEAD#<head>` | agents (string set) that finished on this head, review_url (`review all` runs only the rest) | 2 days |
| `REPO#<repo>` | `PR#<pr>#RUN#<run_id>` | state (`running` / `done` / `failed`), head, agents (`cancel`, `status`) | 2 days |
| `REPO#<repo>` | `PR#<pr>#NOTICE#<kind>` | at (say something once per PR: no write access, dismiss acknowledgment) | 90 days |

Extra attributes: CLAIM also holds repo, pr, head, review_url, review_id. RUN also holds installation_id, repo_id,
agentset, states (agent → `queued` / `running` / `ok` / `partial` / `error` / `timeout` / `skipped` / `paused`),
shown_seq (the newest rendered sequence number), phase (`running` / `done` / `failed`), unknown, not_run, counts,
clean, partial, review_url, reason. FEEDBACK sort keys are `<fingerprint>#<ts>#<signal>#<by>` (signals:
`thumbs_up`, `thumbs_down`, `resolved`, `dismiss_wrong`, `dismiss_wontfix`). Everything under `REPO#<repo>` and
`FEEDBACK#<repo>`, plus that repo's CLAIM, RUN and repo QUOTA items, is deleted by purge.

## Token scopes (deviation from spec 4.2)

The dispatcher alias gets `pull_requests: write` (spec: read), because `dismiss` replies in the finding's review
thread and resolves it (`resolveReviewThread`), which needs write. Every other alias matches the spec table:
fetch `contents/pull_requests/actions: read`; progress `pull_requests, issues, checks: write`; post `pull_requests, issues, checks:
write`; events `contents, pull_requests: read`; learner `pull_requests: read, issues: write`. The finalizer uses the
`progress` alias.
