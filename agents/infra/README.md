# infra agent (performance and cost)

Spec 7.5. Opt-in (`@bandwidth-reviewer review infra`, aliases `perf`, `cost`) until it passes the gate.

**Applies when** a `.tf` / `.tfvars` file changed, a CDK source changed (`cdk.json` in the repo and the file
imports `aws-cdk-lib` / `aws_cdk`), a CloudFormation/SAM template changed (`AWSTemplateFormatVersion` or
`Transform: AWS::Serverless`), or a changed function (Python, JS/TS) contains an AWS SDK, database or HTTP call.
Otherwise: "Not run: no infrastructure changes or AWS/database calls".

## What it catches

| Rule | Source | What |
| --- | --- | --- |
| `infra/resource-change` | deterministic (Terraform conf. 0.95, CloudFormation 0.85, CDK 0.8) | Resources added/removed (billable types only), instance size/class, Lambda memory/timeout/concurrency, autoscaling min/max/desired, NAT gateways, RDS Multi-AZ/storage/IOPS, DynamoDB billing mode/capacity, EBS size/type, ECS count/cpu/memory, `count`/`for_each`, cost-like variable defaults and `.tfvars` values, cost-like module inputs |
| `infra/n-plus-one-query` | candidate → judge → verify | DB / ORM / HTTP / AWS call inside a `for` loop, comprehension, or JS `for`/`.map`/`.forEach` |
| `infra/missing-pagination` | candidate → judge → verify | Paginated boto3 `list_*` / `describe_*` / `scan` / `query` (checked against botocore's local paginator data) with no paginator or token loop; JS SDK v3 `List*/Scan/Query/Describe*Command` without `paginate*`; ORM `.all()` / Prisma `findMany` without a limit on a request path |
| `infra/missing-timeout` | candidate → judge → verify | `requests.*` without `timeout=`; `urlopen` without a timeout; httpx with `timeout=None`; `fetch` without a `signal`; axios without `timeout` (and no defaults in the file); `boto3.client/resource` with no `Config` on a request path (low, 0.5) |
| `infra/blocking-call-in-request-path` | candidate → judge → verify | `time.sleep`, sync `requests`, `urlopen`, `subprocess`, `open()` inside `async def`; `fs.*Sync` / `execSync` / `spawnSync` in a Node request handler or async function |

Severity for cost is a fixed table: **medium** for a NAT gateway added (or a CDK VPC that will create them),
an instance size jump of 2+ sizes, Multi-AZ turned on, provisioned concurrency added or raised, or a scale
attribute at least doubled and up by 2+; **low** otherwise. No dollar figures (v1). The judge may demote cost
findings (to the summary, as questions); it can't drop them. Without a model they're still posted.

Performance candidates are `deterministic=False`: impact depends on data sizes the bot can't see. The judge
confirms, demotes or rejects each one. Confirmed ones are posted **as questions** unless the judge's reason
starts with `PROVEN:` (e.g. `time.sleep` in `async def`), then go through `sdk.verify_all`. Demoted or rejected
ones are dropped (`rejected_by_judge`). **Without a model, all perf candidates are dropped** (`below_threshold`)
with a note; cost findings remain.

## Safety

HCL is parsed with python-hcl2, never run: no `terraform`, no providers, and `module` sources are never
fetched (a changed or new module is a note: "resources inside it weren't checked"). CloudFormation YAML is
loaded with a SafeLoader subclass that turns intrinsic tags into plain data. CDK is regex over the diff, never
synthesized. Tests block sockets and every subprocess except git.

## Known gaps and false positives

- Terraform: values are compared as text, so `var.size` → `local.size` reads as a change even if the value is
  the same; variables aren't resolved across files. Resources inside modules aren't seen. `.tf.json` isn't parsed.
  Heredocs containing `{`/`}` can confuse block-end detection (the anchor then falls back to the header line).
- A deleted `.tf` file has no head lines to anchor on: its removed resources are listed in a note, not a finding.
- CDK: properties are attributed to the nearest construct call above them; values built in helpers
  (`props.memory`) show as expressions. Property removals with no construct in view are skipped.
- CloudFormation: `Resources` and SAM `Globals.Function` only; nested stacks and `Fn::If` branches aren't followed.
- N+1: only call sites written in the loop body; ORM lazy loads (`order.customer.name` in a loop) and calls
  hidden in helper functions aren't seen. `while` loops are skipped (usually pagination/polling), as are
  `for attempt in range(3)` retry loops. `Promise.all(ids.map(fetch))` is flagged (still N requests).
- httpx calls without `timeout=` are not flagged: httpx defaults to 5 s. Retries (spec: "timeouts or retries")
  aren't checked yet.
- Request-path detection is heuristic (route decorators, `request`/`req` params, Lambda `(event, context)`,
  `views.py`/`handlers/` paths, Express `app.get(...)`). Background jobs named `handler` read as request paths.
- Python function and loop ranges come from indentation; JS/TS ranges from brace matching with strings
  blanked. Unusual formatting (code on the same line as `def`, template literals spanning lines) can miss.
