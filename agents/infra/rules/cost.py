"""The resource-change model shared by the Terraform, CDK and CloudFormation rules (rule `infra/resource-change`).

No dollar figures (spec 7.5: v1 has none). Severity is a fixed table:
- medium: a NAT gateway added (or more of them), an instance size jump of 2+ sizes, Multi-AZ turned on,
  provisioned concurrency added or raised, or a scale attribute at least doubled (and up by 2+)
- low: everything else (routine resizes, added or removed resources)
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, field
from typing import Any

from .code import cap_words

RULE = "infra/resource-change"

# Attributes that move cost. Leaf names (the last segment of a nested block path). Some only count on some types.
SIZE_ATTRS = {"instance_type", "instance_class", "node_type", "instance_types", "machine_type", "vm_size",
              "sku_name", "tier", "cache_node_type", "db_instance_class",
              # CloudFormation / CDK spellings
              "InstanceType", "DBInstanceClass", "CacheNodeType", "NodeType", "instanceType", "instanceClass",
              "cacheNodeType", "nodeType"}
SCALE_ATTRS = {"count", "desired_count", "desired_capacity", "desired_size", "min_size", "max_size", "min_capacity",
               "max_capacity", "read_capacity", "write_capacity", "num_cache_nodes", "num_cache_clusters",
               "replicas_per_node_group", "num_node_groups", "instance_count", "node_count", "allocated_storage",
               "max_allocated_storage", "provisioned_concurrent_executions", "reserved_concurrent_executions",
               "DesiredCount", "DesiredCapacity", "MinSize", "MaxSize", "NumCacheNodes", "ReadCapacityUnits",
               "WriteCapacityUnits", "AllocatedStorage", "ProvisionedConcurrentExecutions",
               "ReservedConcurrentExecutions", "desiredCount", "desiredCapacity", "minCapacity", "maxCapacity",
               "natGateways", "nat_gateways", "readCapacity", "writeCapacity", "allocatedStorage",
               "provisionedConcurrentExecutions", "reservedConcurrentExecutions", "numCacheNodes", "instances"}
OTHER_ATTRS = {"memory_size", "multi_az", "storage_type", "iops", "throughput", "billing_mode", "volume_size",
               "volume_type", "for_each", "ephemeral_storage", "storage_size", "architectures",
               "MemorySize", "Timeout", "MultiAZ", "StorageType", "Iops", "BillingMode", "Cpu", "Memory", "Size",
               "VolumeType", "memorySize", "multiAz", "storageType", "billingMode", "memoryLimitMiB",
               "memory_limit_mib", "cpu", "timeout"}
# leaf → resource-type prefixes it counts on (others: any type)
TYPE_LIMITED = {"timeout": ("aws_lambda", "AWS::Lambda", "AWS::Serverless", "lambda", "cdk"),
                "cpu": ("aws_ecs", "aws_batch", "aws_apprunner", "cdk"),
                "memory": ("aws_ecs", "aws_batch", "aws_apprunner"),
                "size": ("aws_ebs_volume",), "type": ("aws_ebs_volume",),
                "tier": ("google_", "azurerm_"), "instances": ("cdk",),
                "Cpu": ("AWS::ECS",), "Memory": ("AWS::ECS",), "Size": ("AWS::EC2::Volume",)}
COST_ATTRS = SIZE_ATTRS | SCALE_ATTRS | OTHER_ATTRS | set(TYPE_LIMITED)
MULTI_AZ = {"multi_az", "MultiAZ", "multiAz"}
PROVISIONED = {"provisioned_concurrent_executions", "ProvisionedConcurrentExecutions",
               "provisionedConcurrentExecutions"}
NAT_TYPES = {"aws_nat_gateway", "AWS::EC2::NatGateway", "ec2.NatGateway", "NatGateway", "CfnNatGateway"}
PROVISIONED_TYPES = {"aws_lambda_provisioned_concurrency_config"}

# Resource types that bill on their own (reported when added or removed even without a cost attribute).
BILLABLE = re.compile(
    r"^(aws_(instance|launch_template|launch_configuration|autoscaling_group|nat_gateway|eip|lb|alb|elb|"
    r"db_instance|rds_cluster|rds_cluster_instance|elasticache_\w+|lambda_function|"
    r"lambda_provisioned_concurrency_config|dynamodb_table|ebs_volume|ecs_service|eks_cluster|eks_node_group|"
    r"opensearch_domain|elasticsearch_domain|redshift_cluster|msk_cluster|kinesis_stream|"
    r"kinesis_firehose_delivery_stream|vpc_endpoint|ec2_transit_gateway\w*|vpn_connection|"
    r"cloudfront_distribution|sagemaker_endpoint\w*|emr_cluster|docdb_cluster\w*|neptune_cluster\w*|mq_broker|"
    r"fsx_\w+|efs_file_system|globalaccelerator_accelerator|memorydb_cluster|appautoscaling_target|"
    r"apprunner_service|batch_compute_environment|mwaa_environment|networkfirewall_firewall)|"
    r"google_(compute_instance|container_cluster|container_node_pool|sql_database_instance|redis_instance)|"
    r"azurerm_\w*(virtual_machine|kubernetes_cluster|sql_database|postgresql\w*|redis_cache|app_service_plan)\w*)$")


def counts_on(leaf: str, rtype: str) -> bool:
    if leaf not in COST_ATTRS:
        return False
    limit = TYPE_LIMITED.get(leaf)
    return limit is None or rtype.startswith(limit)


def show(v: Any) -> str:
    if v is None:
        return "unset"
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (dict, list)):
        s = json.dumps(v, sort_keys=True, default=str)
    else:
        s = str(v)
    s = " ".join(s.split())
    return s if len(s) <= 40 else s[:39] + "…"


def num(v: Any) -> float | None:
    if isinstance(v, bool) or v is None:
        return None
    if isinstance(v, (int, float)):
        return float(v)
    try:
        return float(str(v).strip().strip('"'))
    except ValueError:
        return None


def truthy(v: Any) -> bool:
    return v is True or str(v).strip().strip('"').lower() == "true"


SIZES = {"nano": 0.0, "micro": 1.0, "small": 2.0, "medium": 3.0, "large": 4.0, "xlarge": 5.0, "metal": 11.0}


def size_rank(v: Any) -> float | None:
    """Rank of an instance size: t3.micro → 1, m5.large → 4, db.r6g.2xlarge → 6, InstanceSize.XLARGE4 → 7."""
    if v is None:
        return None
    s = str(v).strip().strip('"').lower()
    m = re.search(r"instancesize\.(\w+)", s)
    seg = m.group(1) if m else s.rsplit(".", 1)[-1]
    if seg in SIZES:
        return SIZES[seg]
    m = re.fullmatch(r"(\d+)xlarge", seg) or re.fullmatch(r"xlarge(\d+)", seg)
    if m and int(m.group(1)) > 0:
        return SIZES["xlarge"] + math.log2(int(m.group(1)))
    return None


@dataclass
class AttrChange:
    path: str                     # dotted path: "root_block_device.volume_size"
    old: Any = None               # None: unset
    new: Any = None

    @property
    def leaf(self) -> str:
        return self.path.rsplit(".", 1)[-1]


@dataclass
class ResourceChange:
    kind: str                     # added | removed | modified
    rtype: str                    # "aws_instance", "variable", "module", "AWS::EC2::Instance", "cdk"
    name: str
    attrs: list[AttrChange] = field(default_factory=list)
    source: str = "terraform"     # terraform | tfvars | cdk | cloudformation
    line: int | None = None       # anchor (head) once located
    evidence: list[int] = field(default_factory=list)
    reasons: list[str] = field(default_factory=list)
    severity: str = "low"

    @property
    def label(self) -> str:
        if self.rtype in ("variable", "tfvars"):
            return f"var.{self.name}"
        if self.rtype == "module":
            return f"module.{self.name}"
        if self.source in ("cloudformation", "cdk"):
            return f"{self.name} ({self.rtype})"
        return f"{self.rtype}.{self.name}"


def var_leaf(name: str) -> str:
    """The cost attribute a variable name stands for: `db_instance_class` → `instance_class`."""
    low = name.lower()
    for key in sorted((k for k in COST_ATTRS if k.islower()), key=len, reverse=True):
        if low == key or low.endswith("_" + key) or low.startswith(key + "_") or f"_{key}_" in low:
            return key
    return name


def classify(rc: ResourceChange) -> ResourceChange:
    """Fill in rc.severity and rc.reasons (deterministic)."""
    reasons: list[str] = []
    is_nat = rc.rtype in NAT_TYPES or rc.rtype.endswith("NatGateway")
    if is_nat and rc.kind == "added":
        reasons.append("NAT gateways bill per hour plus per GB processed")
    if rc.rtype in PROVISIONED_TYPES and rc.kind == "added":
        reasons.append("provisioned concurrency bills every hour it's configured, used or not")
    for a in rc.attrs:
        leaf = var_leaf(rc.name) if rc.rtype in ("variable", "tfvars") else a.leaf
        if leaf in SIZE_ATTRS and rc.kind == "modified":
            ro, rn = size_rank(a.old), size_rank(a.new)
            if ro is not None and rn is not None and rn - ro >= 2:
                reasons.append(f"`{leaf}` goes up {rn - ro:g} sizes")
        if leaf in MULTI_AZ and truthy(a.new) and not truthy(a.old):
            reasons.append("Multi-AZ adds a standby instance (about double the instance cost)")
        if leaf in PROVISIONED and (num(a.new) or 0) > (num(a.old) or 0):
            reasons.append("provisioned concurrency bills every hour it's configured, used or not")
        if leaf in ("natGateways", "nat_gateways") and (num(a.new) or 0) > (num(a.old) or 0):
            reasons.append("more NAT gateways: each bills per hour plus per GB processed")
        elif is_nat and leaf in ("count", "for_each") and rc.kind == "modified":
            reasons.append("NAT gateway count changes: each bills per hour plus per GB processed")
        elif leaf in SCALE_ATTRS and leaf not in PROVISIONED and rc.kind == "modified":
            o = num(a.old) if a.old is not None else (1.0 if leaf == "count" else None)
            n = num(a.new)
            if o and n and n / o >= 2 and n - o >= 2:
                reasons.append(f"`{leaf}` goes from {o:g} to {n:g}")
    rc.reasons = list(dict.fromkeys(reasons))
    rc.severity = "medium" if rc.reasons else "low"
    return rc


def _bullet(a: AttrChange, kind: str) -> str:
    if kind == "added" or a.old is None and a.new is not None:
        return f"- `{a.path}` = `{show(a.new)}`" if kind == "added" else f"- `{a.path}`: unset → `{show(a.new)}`"
    if a.new is None:
        return f"- `{a.path}`: `{show(a.old)}` → unset"
    return f"- `{a.path}`: `{show(a.old)}` → `{show(a.new)}`"


def title(rc: ResourceChange) -> str:
    if rc.kind == "added":
        if rc.rtype in NAT_TYPES or rc.rtype.endswith("NatGateway"):
            return f"New NAT gateway {rc.label}: hourly plus per-GB charges"
        extra = next((f" ({a.leaf} {show(a.new)})" for a in rc.attrs if a.leaf in SIZE_ATTRS), "")
        return f"New {rc.label}{extra}"
    if rc.kind == "removed":
        return f"Removes {rc.label}"
    if len(rc.attrs) == 1:
        a = rc.attrs[0]
        if rc.rtype in ("variable", "tfvars"):
            return f"{rc.label}{' default' if rc.rtype == 'variable' else ''}: {show(a.old)} → {show(a.new)}"
        return f"{rc.label}: {a.leaf} {show(a.old)} → {show(a.new)}"
    names = ", ".join(dict.fromkeys(a.leaf for a in rc.attrs))
    return f"{rc.label}: {names} changed"


def body(rc: ResourceChange) -> str:
    verb = {"added": "adds", "removed": "removes", "modified": "changes cost-relevant settings on"}[rc.kind]
    lines = [f"This PR {verb} `{rc.label}`" + (":" if rc.attrs else ".")]
    lines += [_bullet(a, rc.kind) for a in rc.attrs[:6]]
    if len(rc.attrs) > 6:
        lines.append(f"- and {len(rc.attrs) - 6} more")
    if rc.reasons:
        lines.append("")
        lines.append("Why it matters: " + "; ".join(rc.reasons) + ".")
    lines.append("")
    if rc.kind == "removed":
        lines.append("Check nothing still depends on it.")
    else:
        lines.append("Is this sized for the expected load, and is the extra cost intended?")
    return cap_words("\n".join(lines))


def group_title(path: str, rcs: list[ResourceChange]) -> str:
    return f"{len(rcs)} cost-relevant resource changes in {path.rsplit('/', 1)[-1]}"


def group_body(rcs: list[ResourceChange]) -> str:
    lines = ["This PR changes these resources:"]
    for rc in rcs[:8]:
        what = {"added": "added", "removed": "removed"}.get(rc.kind) or ", ".join(
            f"{a.leaf} {show(a.old)} → {show(a.new)}" for a in rc.attrs[:2])
        lines.append(f"- `{rc.label}`: {what}")
    if len(rcs) > 8:
        lines.append(f"- and {len(rcs) - 8} more")
    reasons = list(dict.fromkeys(r for rc in rcs for r in rc.reasons))
    if reasons:
        lines += ["", "Why it matters: " + "; ".join(reasons[:3]) + "."]
    lines += ["", "Is the extra cost intended and sized for the expected load?"]
    return cap_words("\n".join(lines))
