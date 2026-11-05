"""CloudFormation / SAM templates (light): parsed as data at base and head, intrinsic tags (!Ref, !Sub...) kept
as plain values. Same resource-change model as Terraform."""

from __future__ import annotations

import json
import re
from typing import Any

import yaml

from .cost import AttrChange, ResourceChange, classify

CFN_MARKER = re.compile(r"AWSTemplateFormatVersion|Transform:\s*['\"]?AWS::Serverless|\"Transform\"\s*:\s*\"AWS::Serverless")
CFN_EXT = (".yaml", ".yml", ".json", ".template")

BILLABLE_CFN = re.compile(r"^AWS::(EC2::(Instance|NatGateway|Volume|EIP|TransitGateway|VPCEndpoint)|RDS::DB\w+|"
                          r"Lambda::Function|Serverless::Function|DynamoDB::\w*Table|ElastiCache::\w+|"
                          r"AutoScaling::AutoScalingGroup|ECS::Service|EKS::(Cluster|Nodegroup)|"
                          r"ElasticLoadBalancingV2::LoadBalancer|OpenSearchService::Domain|Elasticsearch::Domain|"
                          r"Redshift::Cluster|MSK::Cluster|Kinesis::Stream|DocDB::\w+|Neptune::\w+|"
                          r"Serverless::Api|ApiGateway::RestApi|CloudFront::Distribution|EFS::FileSystem)$")
CFN_KEYS = {"InstanceType", "DBInstanceClass", "CacheNodeType", "NumCacheNodes", "MemorySize", "Timeout",
            "ReservedConcurrentExecutions", "ProvisionedConcurrentExecutions", "MinSize", "MaxSize",
            "DesiredCapacity", "MultiAZ", "AllocatedStorage", "StorageType", "Iops", "BillingMode",
            "ReadCapacityUnits", "WriteCapacityUnits", "DesiredCount", "Cpu", "Memory", "Size", "VolumeType",
            "NodeType", "InstanceTypes", "ShardCount"}


class _Loader(yaml.SafeLoader):
    pass


def _tag(loader, suffix, node):
    if isinstance(node, yaml.ScalarNode):
        return f"!{suffix} {loader.construct_scalar(node)}"
    if isinstance(node, yaml.SequenceNode):
        return {f"!{suffix}": loader.construct_sequence(node, deep=True)}
    return {f"!{suffix}": loader.construct_mapping(node, deep=True)}


_Loader.add_multi_constructor("!", _tag)


def is_template(path: str, text: str | None) -> bool:
    return bool(text) and path.lower().endswith(CFN_EXT) and bool(CFN_MARKER.search(text or ""))


def parse(path: str, text: str) -> dict:
    if path.lower().endswith(".json"):
        doc = json.loads(text)
    else:
        doc = yaml.load(text, Loader=_Loader)   # noqa: S506 - SafeLoader subclass: tags become plain data
    if not isinstance(doc, dict):
        raise ValueError("not a template")
    return doc


def _flatten(d: Any, prefix: str = "") -> dict[str, Any]:
    out: dict[str, Any] = {}
    if isinstance(d, dict):
        for k, v in d.items():
            if isinstance(v, dict) and not any(str(x).startswith("!") or str(x).startswith("Fn::") or x == "Ref"
                                               for x in v):
                out.update(_flatten(v, f"{prefix}{k}."))
            else:
                out[f"{prefix}{k}"] = v
    return out


def resources(doc: dict) -> dict[str, tuple[str, dict[str, Any]]]:
    out: dict[str, tuple[str, dict[str, Any]]] = {}
    for lid, r in (doc.get("Resources") or {}).items():
        if isinstance(r, dict):
            out[str(lid)] = (str(r.get("Type", "")), _flatten(r.get("Properties") or {}))
    glob = (doc.get("Globals") or {}).get("Function") if isinstance(doc.get("Globals"), dict) else None
    if isinstance(glob, dict):
        out["Globals"] = ("AWS::Serverless::Function", _flatten(glob))
    return out


def _cost(props: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in props.items() if k.rsplit(".", 1)[-1] in CFN_KEYS}


def diff(base: dict, head: dict) -> list[ResourceChange]:
    b, h = resources(base), resources(head)
    out = []
    for lid in sorted(set(b) | set(h)):
        if lid not in b:
            rtype, props = h[lid]
            cost = _cost(props)
            if BILLABLE_CFN.match(rtype) or cost:
                out.append(ResourceChange("added", rtype, lid, [AttrChange(k, None, v) for k, v in cost.items()],
                                          "cloudformation"))
        elif lid not in h:
            rtype, props = b[lid]
            if BILLABLE_CFN.match(rtype) or _cost(props):
                out.append(ResourceChange("removed", rtype, lid, [], "cloudformation"))
        else:
            cb, ch = _cost(b[lid][1]), _cost(h[lid][1])
            attrs = [AttrChange(k, cb.get(k), ch.get(k)) for k in sorted(set(cb) | set(ch)) if cb.get(k) != ch.get(k)]
            if attrs:
                out.append(ResourceChange("modified", h[lid][0], lid, attrs, "cloudformation"))
    return [classify(rc) for rc in out]


def locate(rc: ResourceChange, head: list[str], added: set[int], valid: set[int], hunks: list) -> None:
    hdr = re.compile(rf'^(\s*)"?{re.escape(rc.name)}"?\s*:')
    start = None
    ind = 0
    for i, raw in enumerate(head):
        m = hdr.match(raw)
        if m:
            start, ind = i + 1, len(m.group(1))
            break
    if rc.kind == "removed" or start is None:
        first_added = sorted(added)
        hunk_lines = [x for h in hunks for x in h.lines]
        rc.line = (first_added or hunk_lines or sorted(valid) or [None])[0]
        rc.evidence = [rc.line] if rc.line else []
        return
    end = len(head)
    for k in range(start, len(head)):
        raw = head[k]
        if raw.strip() and not raw.lstrip().startswith("#") and len(raw) - len(raw.lstrip()) <= ind \
                and not raw.strip().startswith(("}", "]")):
            end = k
            break
    hits = []
    for a in rc.attrs:
        rx = re.compile(rf'^\s*"?{re.escape(a.leaf)}"?\s*:')
        for ln in range(start, end + 1):
            if rx.match(head[ln - 1]):
                hits.append(ln)
                break
    in_block = [ln for ln in range(start, end + 1) if ln in added]
    rc.line = ([x for x in hits if x in added] or in_block or [start])[0]
    rc.evidence = list(dict.fromkeys([rc.line] + hits[:3]))
