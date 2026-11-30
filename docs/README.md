# Docs map

The docs fall into two kinds: **guides**, which are kept current, and **records**, which were true on the date they
carry. When a guide and a record disagree, the guide wins. When a guide and the code disagree, the code wins: fix the
guide.

## Guides (current)

| Doc | Read it when you want to |
| --- | --- |
| [../HANDOFF.md](../HANDOFF.md) | Take over the project: status, next steps, accounts to clean up |
| [ARCHITECTURE.md](ARCHITECTURE.md) | Understand how it works and why it's built this way, in one sitting |
| [TESTING.md](TESTING.md) | Run it yourself: no keys, a Bedrock key, the eval benchmark, a deployed App |
| [ADDING-AN-AGENT.md](ADDING-AN-AGENT.md) | Add or change an agent: the folder, the interface, the rules, shipping it |
| [pipeline-contract.md](pipeline-contract.md) | Change a Lambda handler: events, S3 keys, DynamoDB items, env vars, flags |
| [INSTALL.md](INSTALL.md) | Install the App and deploy to Bandwidth's AWS account |
| [DEMO-SETUP.md](DEMO-SETUP.md) | Stand up a short-lived live demo in a personal or student AWS account |
| [RUNBOOK.md](RUNBOOK.md) | Operate it: alarms, rollbacks, rotations, stuck reviews |
| [SECURITY.md](SECURITY.md) | Check a security control and where it's implemented |
| [quality-plan.md](quality-plan.md) | Make reviews better: why recall is low and the ranked plan to fix it |
| `../agents/<name>/README.md` | Know what one agent catches, what it doesn't, and its known false positives |
| [../infra/README.md](../infra/README.md) | Run Terraform: bootstrap, first apply, key import, flags |
| [../github-app/README.md](../github-app/README.md) | Create the GitHub App from its manifest |

## Records (dated, not updated)

| Doc | What it records |
| --- | --- |
| [production-spec.md](production-spec.md) | The full design, v3 (Nov 4, 2026). Still the reference for details |
| [production-spec-review.md](production-spec-review.md) | The review of that spec: what was challenged and what changed |
| [production-plan.md](production-plan.md) | The 7-day build plan the product was built from |
| [acceptance-rubric.md](acceptance-rubric.md), [acceptance-results.md](acceptance-results.md) | The acceptance criteria written before testing, and the results (Nov 5) |
| [eval-design.md](eval-design.md) | A pointer: the eval design lives in the evals repo |

## Writing docs here

- Plain, short sentences. Say what a thing does, then why.
- Tables for lookups, numbered steps for procedures, code blocks for anything a person types.
- Never put a key, account ID, personal email or local path in a doc. Use placeholders like `<account-id>`.
- When you change behavior, update the guide in the same PR, and the nearest `AGENTS.md` if a rule changed.
