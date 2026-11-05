"""CDK: resource-level changes from the source diff (regex over added and removed lines). Nothing is synthesized.

Lower confidence than Terraform: values are expressions (`ec2.InstanceSize.XLARGE2`, `props.memory`) and a
property is attributed to the nearest construct above it.
"""

from __future__ import annotations

import re

from .cost import AttrChange, ResourceChange, classify, num

CDK_IMPORT = re.compile(r"""(from\s+['"]aws-cdk-lib|require\(\s*['"]aws-cdk-lib|from\s+['"]@aws-cdk/|"""
                        r"""\bimport\s+aws_cdk\b|\bfrom\s+aws_cdk\b)""")

CONSTRUCTS = {"Instance", "NatGateway", "CfnNatGateway", "NatProvider", "Vpc", "DatabaseInstance", "DatabaseCluster",
              "ServerlessCluster", "DatabaseInstanceFromSnapshot", "AutoScalingGroup", "Function", "NodejsFunction",
              "PythonFunction", "DockerImageFunction", "Table", "TableV2", "FargateService", "Ec2Service",
              "ApplicationLoadBalancedFargateService", "NetworkLoadBalancedFargateService", "Cluster",
              "FargateTaskDefinition", "Ec2TaskDefinition", "CfnCacheCluster", "CfnReplicationGroup", "Domain",
              "ApplicationLoadBalancer", "NetworkLoadBalancer", "Volume", "Stream", "CfnInstance", "CfnDBInstance",
              "InterfaceVpcEndpoint", "Nodegroup", "CfnServerlessCache"}
TS_NEW = re.compile(r"\bnew\s+((?:\w+\.)*(\w+))\s*\(\s*(?:this|scope|self|\w+)\s*,\s*['\"`]([^'\"`]+)['\"`]")
PY_NEW = re.compile(r"\b((?:\w+\.)*(\w+))\s*\(\s*(?:self|scope|\w+)\s*,\s*['\"]([^'\"]+)['\"]")
PROPS = ("instanceType|instance_type|memorySize|memory_size|timeout|natGateways|nat_gateways|minCapacity|"
         "min_capacity|maxCapacity|max_capacity|desiredCapacity|desired_capacity|desiredCount|desired_count|cpu|"
         "memoryLimitMiB|memory_limit_mib|allocatedStorage|allocated_storage|multiAz|multi_az|"
         "provisionedConcurrentExecutions|provisioned_concurrent_executions|reservedConcurrentExecutions|"
         "reserved_concurrent_executions|billingMode|billing_mode|readCapacity|read_capacity|writeCapacity|"
         "write_capacity|storageType|storage_type|iops|instances|cacheNodeType|cache_node_type|numCacheNodes|"
         "num_cache_nodes|minHealthyPercent")
TS_PROP = re.compile(rf"^\s*({PROPS})\s*:\s*(.+?)\s*,?\s*(//.*)?$")
PY_PROP = re.compile(rf"^\s*({PROPS})\s*=(?!=)\s*(.+?)\s*,?\s*(#.*)?$")
QUOTED = re.compile(r"['\"]([^'\"]+)['\"]")


def is_cdk_source(text: str | None) -> bool:
    return bool(text) and bool(CDK_IMPORT.search(text or ""))


def parse_patch(patch: str) -> list[dict]:
    """Hunks of a unified diff: {'added': [(head_line, text)], 'removed': [(base_line, text)], 'lines': [head lines],
    'removed_at': {base_line: head line it sits before}} per hunk."""
    hunks: list[dict] = []
    h = b = 0
    cur = None
    for raw in patch.splitlines():
        m = re.match(r"^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@", raw)
        if m:
            b, h = int(m.group(1)), int(m.group(2))
            cur = {"added": [], "removed": [], "lines": [], "removed_at": {}}
            hunks.append(cur)
            continue
        if cur is None or raw.startswith(("+++", "---", "\\")):
            continue
        if raw.startswith("+"):
            cur["added"].append((h, raw[1:]))
            cur["lines"].append(h)
            h += 1
        elif raw.startswith("-"):
            cur["removed"].append((b, raw[1:]))
            cur["removed_at"][b] = h          # the head line the removal sits just before
            b += 1
        else:
            cur["lines"].append(h)
            h += 1
            b += 1
    return hunks


def _value(v: str) -> str:
    v = v.strip().rstrip(",").strip()
    q = QUOTED.search(v)
    if q and "InstanceSize" not in v:
        return q.group(1)
    return v


def _construct_at(lines: list[str], line: int, lang: str) -> tuple[str, str] | None:
    """(construct type, id) of the nearest construct call at or above `line` (1-based)."""
    rx = PY_NEW if lang == "python" else TS_NEW
    for k in range(line, max(0, line - 60), -1):
        for m in rx.finditer(lines[k - 1]):
            if m.group(2) in CONSTRUCTS:
                return m.group(1), m.group(3)
    return None


def changes(head: list[str], base: list[str], patch: str, lang: str) -> list[ResourceChange]:
    rx_new = PY_NEW if lang == "python" else TS_NEW
    rx_prop = PY_PROP if lang == "python" else TS_PROP
    by_key: dict[tuple[str, str], ResourceChange] = {}

    def rc_for(key: tuple[str, str], kind: str) -> ResourceChange:
        if key not in by_key:
            by_key[key] = ResourceChange(kind, key[0], key[1], [], "cdk")
        return by_key[key]

    for hk in parse_patch(patch):
        added_new = {}
        removed_new = {}
        for ln, text in hk["added"]:
            for m in rx_new.finditer(text):
                if m.group(2) in CONSTRUCTS:
                    added_new[(m.group(1), m.group(3))] = ln
        for ln, text in hk["removed"]:
            for m in rx_new.finditer(text):
                if m.group(2) in CONSTRUCTS:
                    removed_new[(m.group(1), m.group(3))] = ln
        for key, ln in added_new.items():
            if key not in removed_new:
                rc = rc_for(key, "added")
                rc.evidence.append(ln)
        for key in removed_new:
            if key not in added_new:
                rc = rc_for(key, "removed")
                adds = [x for x, _ in hk["added"]] or hk["lines"]
                if adds:
                    rc.evidence.append(adds[0])
        old_props: dict[tuple, str] = {}
        for ln, text in hk["removed"]:
            m = rx_prop.match(text)
            if m:
                owner = _construct_at(base, ln, lang) or ("construct", "?")
                old_props[(owner, m.group(1))] = _value(m.group(2))
        seen = set()
        for ln, text in hk["added"]:
            m = rx_prop.match(text)
            if not m:
                continue
            owner = _construct_at(head, ln, lang) or ("construct", "?")
            prop, new = m.group(1), _value(m.group(2))
            old = old_props.get((owner, prop))
            seen.add((owner, prop))
            if old == new:
                continue
            rc = by_key.get(owner) or rc_for(owner, "modified")
            rc.attrs.append(AttrChange(prop, None if rc.kind == "added" else old, new))
            rc.evidence.append(ln)
        for (owner, prop), old in old_props.items():
            if (owner, prop) in seen or owner[0] == "construct":
                continue
            rc = by_key.get(owner) or rc_for(owner, "modified")
            if rc.kind == "modified":
                rc.attrs.append(AttrChange(prop, old, None))
                adds = [x for x, _ in hk["added"]] or hk["lines"]
                if adds:
                    rc.evidence.append(adds[0])
    out = []
    for rc in by_key.values():
        if rc.kind == "modified" and not rc.attrs:
            continue
        classify(rc)
        if rc.kind == "added" and rc.rtype.endswith("Vpc"):
            nat = next((a for a in rc.attrs if a.leaf in ("natGateways", "nat_gateways")), None)
            if nat is None or (num(nat.new) or 0) > 0:
                rc.reasons.append("a new VPC gets NAT gateways (one per AZ unless `natGateways` says otherwise), "
                                  "each billed per hour plus per GB")
                rc.severity = "medium"
        rc.evidence = sorted(dict.fromkeys(rc.evidence))
        rc.line = rc.evidence[0] if rc.evidence else None
        out.append(rc)
    return sorted(out, key=lambda r: r.line or 0)
