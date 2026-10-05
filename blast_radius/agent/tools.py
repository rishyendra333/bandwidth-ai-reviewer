"""Read-only tools for the agent. Everything is limited to the materialized head tree and the graph."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from ..context import ReviewContext
from ..graph.store import Graph
from ..graph.walk import walk_callers
from ..impact import search_text
from ..models import BlastRadiusFinding

OUTPUT_CAP = 8_000
READ_MAX_LINES = 200
GREP_MAX = 100

FINDING_SCHEMA = {
    "type": "object",
    "properties": {
        "file": {"type": "string", "description": "File of the changed symbol (must be in the diff)"},
        "line": {"type": "integer", "description": "Commentable line given in the packet for that symbol"},
        "severity": {"type": "string", "enum": ["critical", "high", "medium", "low", "info"]},
        "confidence": {"type": "number", "description": "0-1; 0.9+ only when the break is certain from code you read"},
        "change": {"type": "string", "enum": ["removed", "renamed", "moved", "signature", "behavior", "export", "contract"]},
        "symbol": {"type": "string", "description": "Qualified name of the changed symbol"},
        "title": {"type": "string"},
        "body": {"type": "string", "description": "What breaks, one concrete example (input -> wrong result), how to fix"},
        "affected": {"type": "array", "items": {"type": "string"},
                     "description": "Affected callers as 'path:line qualname'"},
    },
    "required": ["file", "line", "severity", "confidence", "change", "title", "body", "affected"],
}


def _spec(name: str, description: str, props: dict, required: list[str]) -> dict:
    return {"toolSpec": {"name": name, "description": description,
                         "inputSchema": {"json": {"type": "object", "properties": props, "required": required}}}}


GRAPH_TOOLS = [
    _spec("get_symbol", "Base and head definition of a symbol by id, qualified name or name.",
          {"symbol": {"type": "string"}}, ["symbol"]),
    _spec("get_callers", "Callers of a symbol, up to `depth` levels (1-3), with call-site lines.",
          {"symbol": {"type": "string"}, "depth": {"type": "integer"}}, ["symbol"]),
    _spec("get_callees", "What a symbol calls, with resolved targets.", {"symbol": {"type": "string"}}, ["symbol"]),
    _spec("find_references", "Graph references plus whole-word text matches in all files.",
          {"name": {"type": "string"}}, ["name"]),
    _spec("find_tests", "Tests within 3 levels of callers of a symbol.", {"symbol": {"type": "string"}}, ["symbol"]),
]
BASIC_TOOLS = [
    _spec("read_file", f"Read lines of a file at the PR head (max {READ_MAX_LINES} lines per call).",
          {"path": {"type": "string"}, "start_line": {"type": "integer"}, "end_line": {"type": "integer"}}, ["path"]),
    _spec("grep", f"Regex search over the PR head (max {GREP_MAX} matches). Optional path glob.",
          {"pattern": {"type": "string"}, "glob": {"type": "string"}}, ["pattern"]),
    _spec("get_diff", "This PR's diff for one file, with hunk headers.", {"path": {"type": "string"}}, ["path"]),
]
SUBMIT = _spec("submit_findings", "Finish the review. Call exactly once with every finding (may be empty).",
               {"findings": {"type": "array", "items": FINDING_SCHEMA}}, ["findings"])


@dataclass
class ToolBox:
    ctx: ReviewContext
    texts: dict[str, str]            # head files, already filtered (no symlinks, submodules, binaries)
    graph: Graph | None = None
    base_texts: dict[str, str] = field(default_factory=dict)
    calls: list[dict] = field(default_factory=list)

    def specs(self) -> list[dict]:
        tools = (GRAPH_TOOLS if self.graph is not None else []) + BASIC_TOOLS
        return tools + [SUBMIT]

    def run(self, name: str, args: dict) -> str:
        self.calls.append({"tool": name, "input": args})
        fn = getattr(self, f"t_{name}", None)
        if fn is None:
            return f"Unknown tool `{name}`."
        try:
            out = fn(**args)
        except TypeError as e:
            return f"Bad input for `{name}`: {e}"
        if len(out) > OUTPUT_CAP:
            out = out[:OUTPUT_CAP] + f"\n[truncated at {OUTPUT_CAP} characters]"
        return out

    # ---------- path safety ----------

    def _path(self, path: str) -> str | None:
        p = str(Path(path)).lstrip("/")
        if p.startswith("..") or "/../" in f"/{p}/" or p.startswith(".git/") or p == ".git":
            return None
        return p if p in self.texts else None

    # ---------- basic tools ----------

    def t_read_file(self, path: str, start_line: int = 1, end_line: int | None = None) -> str:
        p = self._path(path)
        if p is None:
            return f"`{path}` isn't a readable file in this PR's head."
        lines = self.texts[p].splitlines()
        start = max(1, int(start_line))
        end = min(len(lines), int(end_line) if end_line else start + READ_MAX_LINES - 1, start + READ_MAX_LINES - 1)
        return "\n".join(f"{i:5d}  {lines[i - 1]}" for i in range(start, end + 1)) or "(empty range)"

    def t_grep(self, pattern: str, glob: str | None = None) -> str:
        from ..globs import match
        try:
            rx = re.compile(pattern)
        except re.error as e:
            return f"Invalid regex: {e}"
        out = []
        for path, text in sorted(self.texts.items()):
            if glob and not match(path, [glob]):
                continue
            for i, line in enumerate(text.splitlines(), 1):
                if rx.search(line):
                    out.append(f"{path}:{i}: {line.strip()[:200]}")
                    if len(out) >= GREP_MAX:
                        return "\n".join(out) + f"\n[stopped at {GREP_MAX} matches]"
        return "\n".join(out) or "No matches."

    def t_get_diff(self, path: str) -> str:
        fd = self.ctx.files.get(path)
        return fd.patch if fd and fd.patch else f"No diff for `{path}` in this PR."

    # ---------- graph tools ----------

    def _one(self, symbol: str):
        rows = self.graph.find(symbol) if self.graph else []
        return rows

    def t_get_symbol(self, symbol: str) -> str:
        rows = self._one(symbol)
        if not rows:
            return f"No symbol `{symbol}` at the PR head (it may have been removed; try find_references)."
        out = []
        for r in rows[:5]:
            lines = self.texts.get(r["file"], "").splitlines()
            code = "\n".join(lines[r["header_start_line"] - 1:r["end_line"]][:80])
            out.append(f"{r['id']} ({r['kind']}, {r['in_degree']} callers)\n{r['file']}:{r['start_line']}\n```\n{code}\n```")
        if len(rows) > 5:
            out.append(f"{len(rows) - 5} more symbols share this name.")
        return "\n\n".join(out)

    def t_get_callers(self, symbol: str, depth: int = 1) -> str:
        rows = self._one(symbol)
        if not rows:
            return f"No symbol `{symbol}` at the PR head."
        out = []
        for r in rows[:3]:
            w = walk_callers(self.graph, r["id"], max(1, min(3, int(depth))), hub_threshold=20)
            out.append(f"Callers of {r['id']}" + (f" (hub: {w.hub_count} callers, samples only)" if w.hub else ""))
            for n in w.nodes:
                touched = " [changed in this PR]" if self.ctx.is_added_line(n.file, n.line) else ""
                out.append(f"- hop {n.hop} {n.file}:{n.line} {n.qualname} via {n.via} conf {n.confidence:.2f}{touched}")
            if not w.nodes:
                out.append("- none found")
        return "\n".join(out)

    def t_get_callees(self, symbol: str) -> str:
        rows = self._one(symbol)
        if not rows:
            return f"No symbol `{symbol}` at the PR head."
        callees = self.graph.callees_of(rows[0]["id"])
        return "\n".join(f"- line {c['line']}: {c['qualname']} ({c['dst_file']}) conf {c['confidence']:.2f}"
                         for c in callees) or "No resolved callees."

    def t_find_references(self, name: str) -> str:
        refs = self.graph.refs_by_name(name) if self.graph else []
        out = [f"- {r['file']}:{r['line']} {r['kind']}" + (f" on `{r['receiver']}`" if r["receiver"] else "")
               for r in refs[:60]]
        hits, capped = search_text(self.texts, name, {(r["file"], r["line"]) for r in refs}, cap=60)
        out += [f"- {f}:{ln} text: {t}" for f, ln, t in hits]
        if capped:
            out.append("[text matches capped]")
        return "\n".join(out) or f"No references to `{name}`."

    def t_find_tests(self, symbol: str) -> str:
        rows = self._one(symbol)
        if not rows:
            return f"No symbol `{symbol}` at the PR head."
        w = walk_callers(self.graph, rows[0]["id"], 3, hub_threshold=20)
        tests = [n for n in w.nodes if n.is_test]
        return "\n".join(f"- {n.file}:{n.line} {n.qualname}" + (" [file changed in this PR]" if n.file in self.ctx.files else "")
                         for n in tests) or "No tests reach this symbol."

    def t_submit_findings(self, findings: list) -> str:   # handled by the loop
        return "ok"


def validate_findings(raw: list) -> tuple[list[BlastRadiusFinding], list[str]]:
    ok, errors = [], []
    for i, f in enumerate(raw if isinstance(raw, list) else []):
        try:
            if isinstance(f, str):
                f = json.loads(f)
            f = {k: v for k, v in f.items() if k not in ("rule_id", "source", "finding_id", "reviewer")}
            ok.append(BlastRadiusFinding(rule_id=f"blast-radius/{f.get('change', 'behavior')}", source="model", **f))
        except Exception as e:  # pydantic.ValidationError, json errors, TypeError
            errors.append(f"finding {i}: {str(e).splitlines()[0][:200]}")
    if not isinstance(raw, list):
        errors.append("`findings` must be a list")
    return ok, errors
