"""Deterministic checks for the infra agent.

- `cost`: the shared resource-change model, severity table and finding text
- `terraform`: `.tf` / `.tfvars` parsed with python-hcl2 at base and head (never run, modules never fetched)
- `cdk`: CDK constructs and properties from the source diff (regex)
- `cloudformation`: CloudFormation / SAM templates (YAML or JSON, parsed as data)
- `perf`: N+1 queries, missing pagination, missing timeouts, blocking calls on request paths
- `code`: function ranges, loop detection and call extraction for Python and JS/TS
"""
