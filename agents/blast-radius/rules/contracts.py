"""Contract changes: OpenAPI / JSON Schema diffs, contract keys, and uses in code.

A contract key looks like `openapi/messaging.yaml#POST /v1/bulk/response.segments`. A use in
code needs the operation's path (templates normalized) and, for a field, the field name within
FIELD_WINDOW lines of it in the same file. A bare field name on its own is never a use.
"""

from __future__ import annotations

import re

import yaml

from bwr.code.diff import DiffContext
from bwr.code.gitio import Git, decode
from bwr.code.graph import languages as L
from .models import ContractChange

METHODS = ("get", "put", "post", "delete", "patch", "head", "options")
FIELD_WINDOW = 30
MAX_DEPTH = 6


def _resolve_refs(node, root, seen=()):
    if isinstance(node, dict):
        ref = node.get("$ref")
        if isinstance(ref, str) and ref.startswith("#/") and ref not in seen:
            target = root
            for part in ref[2:].split("/"):
                target = target.get(part, {}) if isinstance(target, dict) else {}
            return _resolve_refs(target, root, (*seen, ref))
        return {k: _resolve_refs(v, root, seen) for k, v in node.items()}
    if isinstance(node, list):
        return [_resolve_refs(v, root, seen) for v in node]
    return node


def _fields(schema, prefix: str, depth: int = 0) -> list[str]:
    out = []
    if not isinstance(schema, dict) or depth > MAX_DEPTH:
        return out
    if schema.get("type") == "array" and "items" in schema:
        return _fields(schema["items"], prefix, depth + 1)
    for name, sub in (schema.get("properties") or {}).items():
        out.append(f"{prefix}.{name}")
        out.extend(_fields(sub, f"{prefix}.{name}", depth + 1))
    return out


def openapi_keys(doc: dict) -> dict[str, tuple[str, str, str | None]]:
    """key suffix -> (method, path, field path or None)."""
    keys = {}
    if not isinstance(doc, dict):
        return keys
    doc = _resolve_refs(doc, doc)
    for path, ops in (doc.get("paths") or {}).items():
        if not isinstance(ops, dict):
            continue
        for method, op in ops.items():
            if method not in METHODS or not isinstance(op, dict):
                continue
            base = f"{method.upper()} {path}"
            keys[base] = (method.upper(), path, None)
            body = ((op.get("requestBody") or {}).get("content") or {})
            for media in body.values():
                for f in _fields((media or {}).get("schema"), "request"):
                    keys[f"{base}/{f}"] = (method.upper(), path, f)
            for resp in (op.get("responses") or {}).values():
                for media in ((resp or {}).get("content") or {}).values():
                    for f in _fields((media or {}).get("schema"), "response"):
                        keys[f"{base}/{f}"] = (method.upper(), path, f)
    return keys


def path_regex(path: str) -> re.Pattern:
    """`/v1/users/{id}` matches `/v1/users/{id}`, `/v1/users/${id}` and `"/v1/users/" + id`."""
    segs = [s for s in path.split("/") if s]
    parts, tail_template = [], False
    for i, seg in enumerate(segs):
        if seg.startswith("{") and seg.endswith("}"):
            if i == len(segs) - 1:
                tail_template = True
                break
            parts.append(r"[^/\s'\"`]+")
        else:
            parts.append(re.escape(seg))
    literal = "/" + "/".join(parts)
    if tail_template:
        # a templated last segment: `${id}`, `{id}`, or a closing quote followed by concatenation
        return re.compile(literal + r"/(?:[^/\s'\"`]+|['\"`])")
    return re.compile(literal + r"(?![\w/-])")


def find_uses(texts: dict[str, str], path: str, field: str | None,
              skip_files: set[str]) -> list[tuple[str, int, str]]:
    rx = path_regex(path)
    leaf = field.split(".")[-1] if field else None
    leaf_rx = re.compile(r"(?<![\w-])" + re.escape(leaf) + r"(?![\w-])") if leaf else None
    uses = []
    for file, text in sorted(texts.items()):
        if file in skip_files or L.language_for(file) is None:
            continue   # uses must be in code
        lines = text.splitlines()
        path_lines = [i for i, ln in enumerate(lines) if rx.search(ln)]
        if not path_lines:
            continue
        if leaf_rx is None:
            uses.extend((file, i + 1, lines[i].strip()[:160]) for i in path_lines)
            continue
        for i, ln in enumerate(lines):
            if leaf_rx.search(ln) and any(abs(i - p) <= FIELD_WINDOW for p in path_lines) and i not in path_lines:
                uses.append((file, i + 1, ln.strip()[:160]))
    return uses


def contract_changes(git: Git, ctx: DiffContext, files: list[str],
                     head_texts: dict[str, str]) -> tuple[list[ContractChange], list[str]]:
    """Returns (removed keys with their uses, files that couldn't be parsed as OpenAPI)."""
    changes, raw = [], []
    for path in files:
        fd = ctx.files[path]
        if not path.endswith((".yaml", ".yml", ".json")):
            raw.append(path)
            continue
        try:
            old_b = git.read(ctx.merge_base, fd.old_path) if fd.old_path else None
            new_b = git.read(ctx.head, path) if fd.status != "D" else None
            old_doc = yaml.safe_load(decode(old_b)) if old_b else {}
            new_doc = yaml.safe_load(decode(new_b)) if new_b else {}
        except yaml.YAMLError:
            raw.append(path)
            continue
        if not (isinstance(old_doc, dict) and ("openapi" in old_doc or "swagger" in old_doc or "paths" in old_doc)):
            raw.append(path)
            continue
        old_keys, new_keys = openapi_keys(old_doc), openapi_keys(new_doc or {})
        removed = sorted(set(old_keys) - set(new_keys))
        removed_ops = {k for k in removed if old_keys[k][2] is None}
        old_text = decode(old_b) if old_b else ""
        for k in removed:
            method, p, field = old_keys[k]
            if field and f"{method} {p}" in removed_ops:
                continue   # the whole operation is gone; report it once
            leaf = (field or p).split(".")[-1].split("/")[-1]
            base_line = next((i + 1 for i, ln in enumerate(old_text.splitlines()) if leaf in ln), 1)
            cc = ContractChange(file=path, key=f"{path}#{k}", kind="field" if field else "operation",
                                path=p, method=method, field=field,
                                anchor_line=ctx.anchor_for_base_line(path, base_line))
            cc.uses = find_uses(head_texts, p, field, skip_files={path})
            changes.append(cc)
    return changes, raw
