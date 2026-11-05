# Runbook

How to operate the reviewer. The alarms and dashboards are defined in `infra/modules/observability/`, and every alarm goes to the SNS topic in the `alarm_topic_arn` output.

## Find a run

Every status comment and review summary carries `<!-- bwr:run=r-xxxxxxxx -->`, and failures name the run.
- **Step Functions:** the execution with that name (the run ID *is* the execution name).
- **DynamoDB:** item `RUN#<run_id>` holds the claim, agent states, sequence number and comment IDs.
- **S3:** `runs/<run_id>/` in the runs bucket holds `agents/<agent>.json`, `review.json` and `contract.json` (the same bwr.review/v1 the evals read).

## After every deploy

1. **Status and review:** comment `@bandwidth-reviewer-dev review all` on a sandbox fixture PR. The status comment should appear within 5 s, and the review within 8 min.
2. **No internet from agents:** invoke an agent function with a test event that tries `urllib.request.urlopen("https://example.com", timeout=5)` and `socket.gethostbyname("example.com")`. Both must fail, by timeout or NXDOMAIN from the DNS Firewall. Do the same for prepare and aggregate.
3. **Webhook signature:** a request with a bad signature returns 401, and nothing reaches SQS.
4. **Installation allowlist:** an event from an installation ID that isn't on the list is dropped.
5. **Bedrock logging:** `uv run bwr doctor --live` with the deploy role reports invocation logging as off or metadata-only.

## Alarms

| Alarm | First look | Usual fix |
| --- | --- | --- |
| DLQ depth > 0 (commands or events) | The message in the DLQ and the consumer's logs | Fix the cause, then **DLQ redrive**: SQS console → the DLQ → "Start DLQ redrive". Deliveries are idempotent |
| Failure rate > 5% / 1 h | Step Functions failed executions; group them by failed state | Agent errors: below. Fetch errors: GitHub status or token broker. Post 422s: below |
| Agent error rate > 10% / 1 h | That agent's logs (`/aws/lambda/bwr-<env>-agent-<name>`) | **Pause the agent:** add it to `paused_agents` in AppConfig. Then **roll back:** point its `live` alias at the previous version |
| Bedrock throttling | Bedrock `InvocationThrottles` per model | Ask for more TPM. Lower agent concurrency. Deterministic findings still post, and the summary says the model step didn't finish |
| Daily cost over budget | Cost per agent on the dashboard | Narrow `default_agents`, lower quotas, or pause the most expensive agent |
| An agent's `dismiss wrong` rate > 30% / week | The dismissed fingerprints for that agent | Raise its `min_confidence` after re-running `evals calibrate`; add the cases to its eval set |
| Index lag > 1 h | Index function logs; `REPO#<repo>/INDEX` | Re-run index for the repo (invoke `index` with `{repo, sha}`). Reviews still work: Prepare builds the graph on demand |
| Finalizer > 3 / h | The executions it finalized | Usually a timed-out agent or an outage downstream. Look at the failed states |

## Procedures

- **Kill switch:** in AppConfig, set `"kill_switch": true` and deploy the configuration (seconds; no Terraform). New commands get "Review didn't run: reviews are paused by the platform team".
- **Pause or roll back one agent:**
  - **Pause:** add the agent to `paused_agents`.
  - **Roll back:** `aws lambda update-alias --function-name bwr-<env>-agent-<name> --name live --function-version <previous>`, or set `agent_live_versions = {<name> = "<version>"}` in Terraform and apply.
- **Step Functions redrive:** for a failed execution after a fix, run `aws stepfunctions redrive-execution --execution-arn …`. Post is idempotent: it looks for the run marker before posting.
- **422 on post:** Post bisects anchors and moves bad ones into the summary. If every review for a repo fails, look for a force-push race (head moved) or patches GitHub truncated.
- **Webhook secret rotation:**
  1. Put the new value in Secrets Manager as `current`, and the old one as `previous`.
  2. Update the App's webhook secret in GitHub.
  3. After an hour, remove `previous`.
- **App key rotation:**
  1. Generate a new key in the App settings.
  2. Import it into a new `aws_kms_external_key` (`infra/README.md` section 3).
  3. switch the App key ID (Terraform output `github_app_key_id`), apply, then delete the old key in GitHub.
- **Model upgrade:**
  1. Set the new model IDs for shadow: add the agents to `shadow_agents`, and point their shadow versions at the new model.
  2. In the eval repo, re-run `evals calibrate` and `evals gate` on `regression`, then on `release`.
  3. Move `live`. Rehearse this once before handoff.
- **Restore a deleted install:** reinstall the App; the setup events rebuild the index and profile. Fingerprints and dismissals are gone if purge already ran (7 days after uninstall).
- **Stuck review:** `@bandwidth-reviewer cancel` stops the execution and frees the claim. A claim left by a crash expires on its own (TTL 1 day), and `--full` re-runs.
