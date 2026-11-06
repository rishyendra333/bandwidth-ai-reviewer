"""Impact analysis: who depends on each changed symbol, and the packet the agent starts from."""

from __future__ import annotations

import json
import re
from pathlib import PurePosixPath

from bwr.code.changes import ChangeSet
from .config import Settings
from bwr.code.diff import DiffContext
from bwr.code.graph import languages as L
from bwr.code.graph.resolve import SELF_RECEIVERS, imports_file
from bwr.code.graph.store import Graph
from bwr.code.graph.walk import walk_callers
from bwr.code.symbols import CallerNode, SymbolChange

from .models import ContractChange, Impact

TEXT_HIT_CAP = 200
# Non-code files whose text can reference code by name. Docs (md, rst, txt) mention names all the time
# without depending on them, so they're never searched.
CONFIG_EXTS = (".yaml", ".yml", ".json", ".toml", ".ini", ".cfg", ".conf", ".properties", ".xml", ".env",
               ".sql", ".sh", ".bash", ".tf", ".hcl", ".gradle", ".j2", ".tmpl", ".html")
PACKET_CHAR_BUDGET = 60_000   # ~15k tokens
NAME_CHANGES = {"removed", "renamed", "moved"}
TEXT_SEARCH_CLASSES = {"removed", "renamed", "moved", "signature"}


def search_text(texts: dict[str, str], name: str, skip: set[tuple[str, int]], cap: int = TEXT_HIT_CAP,
                only_non_code: bool = False) -> tuple[list[tuple[str, int, str]], bool]:
    rx = re.compile(r"(?<![\w])" + re.escape(name) + r"(?![\w])")
    hits, capped = [], False
    for file, text in sorted(texts.items()):
        is_code = L.language_for(file) is not None
        if (only_non_code and is_code) or (not is_code and not file.lower().endswith(CONFIG_EXTS)):
            continue
        if name not in text:
            continue
        for i, line in enumerate(text.splitlines(), 1):
            if (file, i) in skip or not rx.search(line):
                continue
            if is_code and line.strip().startswith(L.IMPORT_PREFIXES):
                continue
            if len(hits) >= cap:
                capped = True
                break
            hits.append((file, i, line.strip()[:160]))
    return hits, capped


def stale_refs(graph: Graph, ctx: DiffContext, sym: SymbolChange) -> list[CallerNode]:
    """Head references that still point at a removed, renamed or moved symbol's old name."""
    name = sym.old_name or sym.name
    old_file = sym.old_file or sym.file
    out = []
    for ref in graph.refs_by_name(name):
        if ctx.is_added_line(ref["file"], ref["line"]):
            continue
        if ref["kind"] in ("type", "inherit") and sym.kind not in ("class", "interface", "type"):
            continue
        edges = graph.edges_for_ref(ref["id"])
        if any(e["rank"] <= 2 for e in edges):
            continue   # a definition with this name is still in the same file or an imported file
        related = (
            ref["file"] == old_file
            or imports_file(graph.imports_of(ref["file"]), old_file)
            or PurePosixPath(ref["file"]).parent == PurePosixPath(old_file).parent
        )
        if not related:
            continue
        receiver = (ref["receiver"] or "").split(".")[-1]
        if receiver and receiver not in SELF_RECEIVERS and receiver != PurePosixPath(old_file).stem:
            continue
        src = graph.symbol(ref["src"])
        out.append(CallerNode(
            id=ref["src"], qualname=src["qualname"] if src else "<module>", file=ref["file"], line=ref["line"],
            hop=1, via=name, confidence=0.95, is_test=bool(src and src["is_test"]),
            is_entry=bool(src and src["is_entry"]),
        ))
    return out


def analyze(graph: Graph, ctx: DiffContext, cs: ChangeSet, texts: dict[str, str], cfg: Settings) -> list[Impact]:
    br = cfg
    impacts = []
    from bwr.code.globs import match
    for sym in cs.symbols:
        if match(sym.file, cfg.test_globs) or sym.name.startswith("test"):
            continue   # tests changed by the PR are listed separately, not analyzed for callers
        imp = Impact(symbol=sym)
        depth = br.max_behavior_depth if "behavior" in sym.classes else 1
        if sym.classes & NAME_CHANGES:
            for n in stale_refs(graph, ctx, sym):
                (imp.tests if n.is_test else imp.stale).append(n)
        if sym.head_id:
            w = walk_callers(graph, sym.head_id, depth, br.hub_threshold)
            imp.hub, imp.hub_count = w.hub, w.hub_count
            if w.capped:
                imp.notes.append(f"{w.capped} more callers not shown")
            for n in w.nodes:
                n.touched = ctx.is_added_line(n.file, n.line)
                if n.is_test:
                    imp.tests.append(n)
                elif n.hop == 1:
                    imp.direct.append(n)
                else:
                    imp.indirect.append(n)
                if n.is_entry and n.qualname != "<module>":
                    imp.entry_points.append(n)
            if depth < 3:
                seen = {t.id for t in imp.tests}
                for n in walk_callers(graph, sym.head_id, 3, br.hub_threshold).nodes:
                    if n.is_test and n.id not in seen:
                        imp.tests.append(n)
        if sym.classes & TEXT_SEARCH_CLASSES:
            name = sym.old_name or sym.name
            skip = {(r["file"], r["line"]) for r in graph.refs_by_name(name)}
            skip |= {(sym.file, sym.head_line or 0)}
            hits, capped = search_text(texts, name, skip)
            imp.text_hits = [h for h in hits if not ctx.is_added_line(h[0], h[1])]
            if capped:
                imp.notes.append(f"text search for `{name}` stopped at {TEXT_HIT_CAP} matches")
        impacts.append(imp)
    return impacts


# ---------- packet ----------

def _snippet(texts: dict[str, str], file: str, line: int, around: int = 3) -> str:
    lines = texts.get(file, "").splitlines()
    lo, hi = max(1, line - around), min(len(lines), line + around)
    return "\n".join(f"{i:5d}  {lines[i - 1]}" for i in range(lo, hi + 1))


def build_packet(ctx: DiffContext, impacts: list[Impact], contracts: list[ContractChange],
                 det_findings: list, cs: ChangeSet, texts: dict[str, str]) -> str:
    def render(detail: int) -> str:
        out = [f"PR title: {ctx.title or '(none)'}", f"PR description: {(ctx.body or '(none)')[:1500]}", ""]
        out.append("## Changed symbols")
        for i, imp in enumerate(impacts, 1):
            s = imp.symbol
            out.append(f"\n### {i}. `{s.qualname}` in {s.file} ({s.lang}) — change: {', '.join(sorted(s.classes))}")
            if s.old_name and s.old_name != s.name:
                out.append(f"Old name: `{s.old_name}`" + (f" in {s.old_file}" if s.old_file != s.file else ""))
            if s.anchor_line:
                out.append(f"Commentable line for findings about this symbol: {s.file}:{s.anchor_line}")
            else:
                out.append("No commentable line in the diff for this symbol (findings go to the summary).")
            out.append("```diff\n" + (s.body_diff or "(no textual diff)") + "\n```")
            if imp.hub:
                out.append(f"Hub: {imp.hub_count} callers; only samples are listed.")
            not_updated = imp.not_updated
            out.append(f"Direct callers not updated by this PR ({len(not_updated)}):")
            for n in not_updated:
                out.append(f"- {n.file}:{n.line} `{n.qualname}` (confidence {n.confidence:.2f}"
                           f"{', entry point' if n.is_entry else ''})")
                if detail >= 2:
                    out.append("```\n" + _snippet(texts, n.file, n.line) + "\n```")
            touched = [n for n in imp.direct if n.touched]
            if touched:
                out.append("Callers this PR already updated: " + ", ".join(f"{n.file}:{n.line}" for n in touched))
            if detail >= 1 and imp.indirect:
                out.append("Indirect callers:")
                out.extend(f"- hop {n.hop}: {n.file}:{n.line} `{n.qualname}` via `{n.via}`" for n in imp.indirect)
            if imp.tests:
                out.append("Tests reaching it: " + ", ".join(
                    f"{n.file}:{n.line}{' (changed in this PR)' if n.touched or n.file in ctx.files else ''}"
                    for n in imp.tests[:12]))
            if imp.text_hits:
                out.append("Text matches outside the graph (strings, config, comments):")
                out.extend(f"- {f}:{ln} {t}" for f, ln, t in imp.text_hits[:20])
        if contracts:
            out.append("\n## Contract changes")
            for c in contracts:
                out.append(f"- Removed `{c.key}`; uses in code: "
                           + (", ".join(f"{f}:{ln}" for f, ln, _ in c.uses) or "none found"))
        if cs.unparsed:
            out.append("\n## Changed files that couldn't be parsed (raw diff)")
            for p in cs.unparsed:
                out.append(f"### {p}\n```diff\n{ctx.files[p].patch[:4000]}\n```")
        if cs.other_files:
            out.append("\n## Other changed files: " + ", ".join(cs.other_files[:30]))
        if det_findings:
            out.append("\n## Findings already made by rules (don't repeat them)")
            out.extend(f"- {f.rule_id} {f.file}:{f.line} {f.title}" for f in det_findings)
        return "\n".join(out)

    for detail in (2, 1, 0):
        text = render(detail)
        if len(text) <= PACKET_CHAR_BUDGET:
            return text
    return text[:PACKET_CHAR_BUDGET] + "\n\n[packet truncated]"


def impact_summary_json(impacts: list[Impact]) -> list[dict]:
    return [{
        "symbol": i.symbol.qualname, "file": i.symbol.file, "classes": sorted(i.symbol.classes),
        "direct_not_updated": [f"{n.file}:{n.line} {n.qualname}" for n in i.not_updated],
        "indirect": [f"{n.file}:{n.line} {n.qualname}" for n in i.indirect],
        "tests": [f"{n.file}:{n.line} {n.qualname}" for n in i.tests],
        "hub": i.hub, "text_hits": len(i.text_hits),
    } for i in impacts]


def dumps(obj) -> str:
    return json.dumps(obj, indent=2, default=str)
