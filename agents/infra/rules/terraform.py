"""Terraform: parse `.tf` / `.tfvars` with python-hcl2 at base and head and diff the cost-relevant parts.

Nothing runs: no `terraform`, no providers, no module downloads. `module` blocks are compared as data (their
inputs and `source`); the resources inside a remote module aren't visible and are reported as a note.
"""

from __future__ import annotations

import re
from typing import Any

from .cost import BILLABLE, PROVISIONED_TYPES, AttrChange, ResourceChange, classify, counts_on

COST_VAR_NAME = re.compile(r"(instance_type|instance_class|node_type|instance_size|machine_type|vm_size|memory|"
                           r"_size$|^size$|count$|capacity|concurrency|concurrent|multi_az|storage|desired|^min_|"
                           r"^max_|_min$|_max$|iops|billing_mode|replicas|nodes)", re.I)


class ParseError(Exception):
    pass


def parse(text: str) -> dict:
    """python-hcl2 → dict. Raises ParseError on anything it can't read."""
    import hcl2
    try:
        doc = hcl2.loads(text)
    except Exception as e:   # noqa: BLE001 - lark raises many types; all mean "can't parse"
        msg = " ".join(str(e).split())
        raise ParseError(f"{type(e).__name__}: {msg[:120]}") from e
    if not isinstance(doc, dict):
        raise ParseError("not an HCL body")
    return doc


def unquote(v: Any) -> Any:
    """python-hcl2 ≥ 7 keeps quotes on strings and wraps expressions in ${...}; normalize both."""
    if isinstance(v, str):
        s = v.strip()
        if len(s) >= 2 and s[0] == s[-1] == '"':
            s = s[1:-1]
        if s.startswith("${") and s.endswith("}") and s.count("${") == 1:
            s = s[2:-1]
        return s
    if isinstance(v, list):
        return [unquote(x) for x in v]
    if isinstance(v, dict):
        return {unquote(k): unquote(x) for k, x in v.items() if not str(k).startswith("__")}
    return v


def flatten(body: dict, prefix: str = "") -> dict[str, Any]:
    """Attributes and nested blocks as dotted paths. Nested blocks (lists of dicts) flatten; plain values don't."""
    out: dict[str, Any] = {}
    for k, v in body.items():
        k = str(unquote(k))
        if k.startswith("__"):
            continue
        path = f"{prefix}{k}"
        if isinstance(v, list) and v and all(isinstance(x, dict) and x.get("__is_block__") for x in v):
            for i, blk in enumerate(v):
                out.update(flatten(blk, f"{path}." if len(v) == 1 else f"{path}[{i}]."))
        elif isinstance(v, dict) and v.get("__is_block__"):
            out.update(flatten(v, f"{path}."))
        else:
            out[path] = unquote(v)
    return out


def blocks(doc: dict) -> dict[tuple[str, str], dict[str, Any]]:
    """(type, name) → flattened attributes, for resources, plus ("variable", n) defaults and ("module", n) inputs."""
    out: dict[tuple[str, str], dict[str, Any]] = {}
    for entry in doc.get("resource", []) or []:
        if not isinstance(entry, dict):
            continue
        for rtype, named in entry.items():
            if not isinstance(named, dict):
                continue
            for name, body in named.items():
                if isinstance(body, dict):
                    out[(str(unquote(rtype)), str(unquote(name)))] = flatten(body)
    for entry in doc.get("variable", []) or []:
        if isinstance(entry, dict):
            for name, body in entry.items():
                if isinstance(body, dict):
                    out[("variable", str(unquote(name)))] = {"default": unquote(body.get("default"))}
    for entry in doc.get("module", []) or []:
        if isinstance(entry, dict):
            for name, body in entry.items():
                if isinstance(body, dict):
                    out[("module", str(unquote(name)))] = flatten(body)
    return out


def tfvars(doc: dict) -> dict[tuple[str, str], dict[str, Any]]:
    return {("tfvars", str(k)): {"value": unquote(v)} for k, v in doc.items() if not str(k).startswith("__")}


def _cost_attrs(rtype: str, attrs: dict[str, Any]) -> dict[str, Any]:
    return {p: v for p, v in attrs.items() if counts_on(p.rsplit(".", 1)[-1].split("[")[0], rtype)}


def diff(base: dict[tuple[str, str], dict], head: dict[tuple[str, str], dict], source: str = "terraform",
         notes: list[str] | None = None, path: str = "") -> list[ResourceChange]:
    """Resource changes between two parsed files, classified."""
    out: list[ResourceChange] = []
    notes = notes if notes is not None else []
    for key in sorted(set(base) | set(head)):
        rtype, name = key
        b, h = base.get(key), head.get(key)
        if rtype in ("variable", "tfvars"):
            if not COST_VAR_NAME.search(name):
                continue
            field = "default" if rtype == "variable" else "value"
            old, new = (b or {}).get(field), (h or {}).get(field)
            if b is not None and h is not None and old != new and new is not None:
                out.append(ResourceChange("modified", rtype, name, [AttrChange(field, old, new)], source))
            continue
        if rtype == "module":
            src_b, src_h = (b or {}).get("source"), (h or {}).get("source")
            if h is not None and (b is None or src_b != src_h or (b or {}).get("version") != h.get("version")):
                notes.append(f"`module.{name}` in {path} {'is new' if b is None else 'changed source or version'} "
                             f"(source `{src_h}`): module sources aren't fetched, so resources inside it weren't "
                             "checked.")
            if b is not None and h is not None:
                attrs = [AttrChange(p, b.get(p), h.get(p)) for p in sorted(set(b) | set(h))
                         if p not in ("source", "version") and b.get(p) != h.get(p) and h.get(p) is not None
                         and (counts_on(p.rsplit(".", 1)[-1], "module") or COST_VAR_NAME.search(p))]
                if attrs:
                    out.append(ResourceChange("modified", "module", name, attrs, source))
            continue
        if b is None and h is not None:
            cost = _cost_attrs(rtype, h)
            if BILLABLE.match(rtype) or cost or rtype in PROVISIONED_TYPES:
                out.append(ResourceChange("added", rtype, name, [AttrChange(p, None, v) for p, v in cost.items()],
                                          source))
        elif h is None and b is not None:
            if BILLABLE.match(rtype) or _cost_attrs(rtype, b):
                out.append(ResourceChange("removed", rtype, name, [], source))
        else:
            cb, ch = _cost_attrs(rtype, b), _cost_attrs(rtype, h)
            attrs = [AttrChange(p, cb.get(p), ch.get(p)) for p in sorted(set(cb) | set(ch)) if cb.get(p) != ch.get(p)]
            if attrs:
                out.append(ResourceChange("modified", rtype, name, attrs, source))
    return [classify(rc) for rc in out]


# ---------- locating lines ----------

def _header_re(rc: ResourceChange) -> re.Pattern:
    n = re.escape(rc.name)
    if rc.rtype == "variable":
        return re.compile(rf'^\s*variable\s+"?{n}"?\s*\{{')
    if rc.rtype == "module":
        return re.compile(rf'^\s*module\s+"?{n}"?\s*\{{')
    if rc.rtype == "tfvars":
        return re.compile(rf'^\s*"?{n}"?\s*=')
    return re.compile(rf'^\s*resource\s+"?{re.escape(rc.rtype)}"?\s+"?{n}"?\s*\{{')


def block_range(lines: list[str], rc: ResourceChange) -> tuple[int, int] | None:
    """1-based (header line, closing line) of the block for `rc` in `lines`."""
    hre = _header_re(rc)
    for i, raw in enumerate(lines):
        if not hre.match(raw):
            continue
        if rc.rtype == "tfvars":
            return i + 1, i + 1
        depth = 0
        for k in range(i, len(lines)):
            s = re.sub(r'"(?:\\.|[^"\\])*"', '""', lines[k].split("#", 1)[0])
            depth += s.count("{") - s.count("}")
            if depth <= 0:
                return i + 1, k + 1
        return i + 1, len(lines)
    return None


def locate(rc: ResourceChange, head: list[str], base: list[str], added: set[int], valid: set[int],
           hunks: list, patch: str = "") -> None:
    """Set rc.line (an added line in the resource's block when there is one) and rc.evidence.

    A removed resource anchors on the commentable head line nearest to where its block used to be."""
    if rc.kind == "removed":
        rng = block_range(base, rc)
        bl = rng[0] if rng else 1
        if patch:
            from .cdk import parse_patch
            for hk in parse_patch(patch):
                at = hk["removed_at"].get(bl)
                if at is not None and hk["lines"]:
                    rc.line = min(hk["lines"], key=lambda x: (abs(x - at), x not in added, x))
                    rc.evidence = [rc.line]
                    return
        for h in hunks:
            if h.source_start <= bl <= h.source_start + max(h.source_len, 1) and h.lines:
                hl = [x for x in h.lines if x in added] or list(h.lines)
                rc.line = hl[0]
                rc.evidence = [rc.line]
                return
        rc.line = min(valid) if valid else None
        rc.evidence = [rc.line] if rc.line else []
        return
    rng = block_range(head, rc)
    if rng is None:
        rc.line = min(added) if added else None
        rc.evidence = [rc.line] if rc.line else []
        return
    start, end = rng
    hits: list[int] = []
    for a in rc.attrs:
        leaf = re.escape(a.leaf)
        for ln in range(start, end + 1):
            if re.match(rf'^\s*"?{leaf}"?\s*=', head[ln - 1]):
                hits.append(ln)
                break
    added_hits = [ln for ln in hits if ln in added]
    in_block_added = [ln for ln in range(start, end + 1) if ln in added]
    rc.line = (added_hits or in_block_added or [start])[0]
    rc.evidence = list(dict.fromkeys([rc.line] + hits[:3]))
