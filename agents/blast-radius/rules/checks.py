"""Deterministic findings: no model call, repeatable, cheap."""

from __future__ import annotations

import json

from .config import Settings
from bwr.code.diff import DiffContext
from bwr.code.graph import languages as L
from bwr.code.graph.params import ADAPTERS
from bwr.code.graph.store import Graph
from .models import BlastRadiusFinding, ContractChange, Impact

NAME_CHANGES = {"removed", "renamed", "moved"}


def _ci(lang_of_file: str | None) -> bool:
    return lang_of_file in L.CI_CATCHABLE


def removed_still_used(impacts: list[Impact]) -> list[BlastRadiusFinding]:
    out = []
    for imp in impacts:
        s = imp.symbol
        cls = s.classes & NAME_CHANGES
        if not cls:
            continue
        change = sorted(cls)[0]
        old = s.old_name or s.name
        users = [n for n in imp.stale if not n.touched]
        config_hits = [(f, ln, t) for f, ln, t in imp.text_hits if L.language_for(f) is None]
        if not users and not config_hits:
            continue
        verb = {"removed": "was removed", "renamed": f"was renamed to `{s.name}`",
                "moved": f"was moved to `{s.file}`"}[change]
        lines = [f"- `{n.file}:{n.line}` `{n.qualname}`" for n in users]
        lines += [f"- `{f}:{ln}` (config/text): `{t}`" for f, ln, t in config_hits]
        body = (f"`{old}` {verb}, but {len(lines)} place(s) outside this PR still refer to it by its old "
                f"{'location' if change == 'moved' else 'name'}:\n\n" + "\n".join(lines)
                + "\n\nUpdate these references, or keep the old name as an alias until they're migrated.")
        out.append(BlastRadiusFinding(
            rule_id="blast-radius/removed-still-used", file=s.file, line=s.anchor_line or 0,
            severity="high", confidence=0.95 if users else 0.8, source="rule", change=change,
            title=f"`{old}` {verb} but is still referenced", body=body, symbol=s.qualname,
            affected=[f"{n.file}:{n.line} {n.qualname}" for n in users] + [f"{f}:{ln}" for f, ln, _ in config_hits],
            evidence=[f"{n.file}:{n.line}" for n in users] + [f"{f}:{ln}" for f, ln, _ in config_hits],
            ci_catchable=bool(users) and all(_ci(L.language_for(n.file)) for n in users) and not config_hits,
        ))
    return out


def arity_mismatch(graph: Graph, impacts: list[Impact]) -> list[BlastRadiusFinding]:
    out = []
    for imp in impacts:
        s = imp.symbol
        adapter = ADAPTERS.get(s.lang)
        if "signature" not in s.classes or adapter is None or not s.new_params:
            continue
        broken = []
        for n in imp.direct:
            if n.touched or n.confidence < 0.5:
                continue
            row = graph.db.execute(
                "SELECT args FROM refs WHERE file = ? AND line = ? AND name = ? AND kind = 'call' LIMIT 1",
                (n.file, n.line, s.name),
            ).fetchone()
            if not row or not row["args"]:
                continue
            why = adapter[2](s.new_params, json.loads(row["args"]))
            if why:
                broken.append((n, why))
        if not broken:
            continue
        body = (f"The signature of `{s.qualname}` changed:\n\n```\n- {s.old_header.strip()}\n+ {s.new_header.strip()}\n```\n\n"
                "These call sites outside this PR no longer match it:\n\n"
                + "\n".join(f"- `{n.file}:{n.line}` `{n.qualname}` {why}" for n, why in broken)
                + "\n\nUpdate the callers, or give the new parameter a default.")
        out.append(BlastRadiusFinding(
            rule_id="blast-radius/arity-mismatch", file=s.file, line=s.anchor_line or 0, severity="high",
            confidence=0.9, source="rule", change="signature", symbol=s.qualname,
            title=f"{len(broken)} caller(s) of `{s.name}` don't match its new signature", body=body,
            affected=[f"{n.file}:{n.line} {n.qualname}" for n, _ in broken],
            evidence=[f"{n.file}:{n.line}" for n, _ in broken], ci_catchable=False,
        ))
    return out


def contract_field_removed(ctx: DiffContext, contracts: list[ContractChange]) -> list[BlastRadiusFinding]:
    out = []
    for c in contracts:
        uses = [(f, ln, t) for f, ln, t in c.uses if not ctx.is_added_line(f, ln)]
        if not uses:
            continue
        what = f"Field `{c.field}`" if c.field else "Operation"
        body = (f"{what} of `{c.method} {c.path}` was removed from the contract (`{c.key}`), "
                f"but code in this repo still uses it:\n\n"
                + "\n".join(f"- `{f}:{ln}`: `{t}`" for f, ln, t in uses)
                + "\n\nUpdate these clients and servers, or deprecate the field first and remove it later.")
        out.append(BlastRadiusFinding(
            rule_id="blast-radius/contract-field-removed", file=c.file, line=c.anchor_line or 0,
            severity="high", confidence=0.8, source="rule", change="contract", contract_key=c.key,
            symbol=c.key, title=f"{what} removed from `{c.method} {c.path}` is still used",
            body=body, affected=[f"{f}:{ln}" for f, ln, _ in uses], evidence=[f"{f}:{ln}" for f, ln, _ in uses],
        ))
    return out


def run_checks(cfg: Settings, graph: Graph, ctx: DiffContext, impacts: list[Impact],
               contracts: list[ContractChange]) -> list[BlastRadiusFinding]:
    checks = cfg.checks
    found = []
    if checks.enabled("contract-field-removed"):
        found += contract_field_removed(ctx, contracts)
    if checks.enabled("removed-still-used"):
        found += removed_still_used(impacts)
    if checks.enabled("arity-mismatch"):
        found += arity_mismatch(graph, impacts)
    return found
