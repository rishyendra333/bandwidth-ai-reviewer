"""Read-only tools over the run bundle (spec 5.3).

Pure Python, no subprocesses besides git object reads. Every path is normalized and must name a regular file
at the reviewed commit. `grep` uses RE2 when installed (linear time); otherwise Python `re` with a pattern
check that rejects nested quantifiers, and a per-line length cap. Results are masked for secrets and capped
at 8,000 characters. Each agent's manifest lists the tools it may call; others aren't offered to the model.
"""

from __future__ import annotations

import fnmatch
import json
import re
from collections.abc import Callable
from typing import Any

from ..bundle import Bundle
from .masking import mask

try:  # pragma: no cover - depends on the optional wheel
    import re2 as _re2   # type: ignore[import-not-found]
except Exception:   # noqa: BLE001
    _re2 = None

OUTPUT_CAP = 8_000
READ_MAX_LINES = 200
GREP_MAX = 100
LINE_CAP = 2_000
NESTED_QUANTIFIER = re.compile(r"\((?:[^()\\]|\\.)*[+*}](?:[^()\\]|\\.)*\)[+*{]")

# The schema the model fills in submit_findings. Agents may extend `properties` (see AgentSDK.loop).
FINDING_PROPS: dict[str, Any] = {
    "rule": {"type": "string", "description": "Rule ID from your instructions, e.g. security/sql-interpolation"},
    "file": {"type": "string", "description": "Repo-relative file of the problem (a changed file)"},
    "line": {"type": "integer", "description": "A line added or changed in this PR, at the head"},
    "end_line": {"type": "integer"},
    "severity": {"type": "string", "enum": ["critical", "high", "medium", "low"]},
    "confidence": {"type": "number", "description": "0-1. 0.9+ only when the code you read proves it"},
    "title": {"type": "string", "description": "≤ 100 characters, states the problem"},
    "body": {"type": "string", "description": "What's wrong, why it matters, how to fix; ≤ 120 words"},
    "example": {"type": "string", "description": "A concrete input and the wrong result"},
    "suggestion": {"type": "string", "description": "Exact replacement for line..end_line, only if certain"},
    "evidence": {"type": "array", "items": {"type": "string"},
                 "description": "Locations you read that prove it, as path:line"},
    "quotes": {"type": "array", "items": {"type": "string"},
               "description": "Exact code lines you rely on, copied from read_file output"},
    "symbol": {"type": "string"},
    "affected": {"type": "array", "items": {"type": "string"}, "description": "path:line name of affected code"},
    "question": {"type": "boolean", "description": "true when you can't prove it from the code you can see"},
}
FINDING_REQUIRED = ["rule", "file", "line", "severity", "confidence", "title", "body", "evidence"]


def spec(name: str, description: str, props: dict, required: list[str]) -> dict:
    return {"toolSpec": {"name": name, "description": description,
                         "inputSchema": {"json": {"type": "object", "properties": props, "required": required}}}}


def submit_spec(extra_props: dict | None = None, extra_required: list[str] | None = None) -> dict:
    props = {**FINDING_PROPS, **(extra_props or {})}
    return spec("submit_findings",
                "Finish the review. Call exactly once with every finding (an empty list is fine).",
                {"findings": {"type": "array", "items": {"type": "object", "properties": props,
                                                         "required": FINDING_REQUIRED + (extra_required or [])}}},
                ["findings"])


TOOL_SPECS: dict[str, dict] = {
    "read_file": spec("read_file", f"Read lines of a file at the PR head (max {READ_MAX_LINES} lines per call). "
                      "side='base' reads the merge-base version.",
                      {"path": {"type": "string"}, "start_line": {"type": "integer"}, "end_line": {"type": "integer"},
                       "side": {"type": "string", "enum": ["head", "base"]}}, ["path"]),
    "grep": spec("grep", f"Regex search over the PR head (max {GREP_MAX} matches). Optional path glob.",
                 {"pattern": {"type": "string"}, "glob": {"type": "string"}}, ["pattern"]),
    "list_dir": spec("list_dir", "Files and folders directly under a folder at the PR head.",
                     {"path": {"type": "string"}}, []),
    "get_diff": spec("get_diff", "This PR's diff for one file, with hunk headers.", {"path": {"type": "string"}},
                     ["path"]),
    "get_symbol": spec("get_symbol", "Definition of a function, method or class at the head, by name or qualified "
                       "name, with its location.", {"symbol": {"type": "string"}}, ["symbol"]),
    "get_callers": spec("get_callers", "Callers of a symbol, up to `depth` levels (1-3), with call-site lines.",
                        {"symbol": {"type": "string"}, "depth": {"type": "integer"}}, ["symbol"]),
    "find_references": spec("find_references", "Code references plus whole-word text matches across the repo.",
                            {"name": {"type": "string"}}, ["name"]),
    "find_tests": spec("find_tests", "Test functions that call a symbol, directly or within 3 levels.",
                       {"symbol": {"type": "string"}}, ["symbol"]),
    "get_conventions": spec("get_conventions", "This repo's numbered conventions (C-01, …).", {}, []),
    "get_auth_pattern": spec("get_auth_pattern", "How this repo protects routes (decorators, middleware), from the "
                             "repo profile.", {}, []),
    "get_contract": spec("get_contract", "An API contract file (OpenAPI, protobuf, JSON Schema) at the head, with "
                         "the code that uses each field.", {"path": {"type": "string"}}, ["path"]),
}


def _cap(text: str) -> str:
    text = mask(text)
    return text if len(text) <= OUTPUT_CAP else text[:OUTPUT_CAP] + "\n…(truncated)"


def compile_pattern(pattern: str):
    if len(pattern) > 300:
        raise ValueError("pattern is too long (max 300 characters)")
    if _re2 is not None:
        return _re2.compile(pattern)
    if NESTED_QUANTIFIER.search(pattern):
        raise ValueError("nested quantifiers like (a+)+ aren't allowed")
    return re.compile(pattern)


class ToolBox:
    """The tools one agent may call. `extra` adds agent-specific tools: name → (spec, handler(input) -> str)."""

    def __init__(self, bundle: Bundle, allowed: list[str], knowledge: dict[str, Any] | None = None,
                 extra: dict[str, tuple[dict, Callable[[dict], str]]] | None = None):
        self.bundle = bundle
        self.allowed = [t for t in allowed if t in TOOL_SPECS or (extra and t in extra)]
        self.knowledge = knowledge or {}
        self.extra = extra or {}
        self.calls: list[str] = []

    def specs(self, submit: dict | None = None) -> list[dict]:
        out = [self.extra[t][0] if t in self.extra else TOOL_SPECS[t] for t in self.allowed]
        out.append(submit or submit_spec())
        return out

    def run(self, name: str, args: dict) -> str:
        self.calls.append(name)
        if name not in self.allowed:
            return f"error: tool `{name}` isn't available to this agent"
        try:
            if name in self.extra:
                return _cap(self.extra[name][1](args or {}))
            return _cap(getattr(self, f"_t_{name}")(**(args or {})))
        except TypeError as e:
            return f"error: bad arguments for {name}: {e}"
        except Exception as e:   # noqa: BLE001 - a tool error goes back to the model, not up the stack
            return f"error: {type(e).__name__}: {str(e)[:200]}"

    # ---------- files ----------

    def _t_read_file(self, path: str, start_line: int = 1, end_line: int | None = None, side: str = "head") -> str:
        side = "base" if side == "base" else "head"
        p = Bundle.normalize(path)
        text = self.bundle.read(p or "", side) if p else None
        if text is None:
            return f"error: `{path}` isn't a readable text file at the {side} commit"
        lines = text.splitlines()
        start = max(1, int(start_line or 1))
        end = min(len(lines), int(end_line or start + READ_MAX_LINES - 1), start + READ_MAX_LINES - 1)
        body = "\n".join(f"{i:5d}  {lines[i - 1][:LINE_CAP]}" for i in range(start, end + 1))
        more = f"\n(file has {len(lines)} lines)" if end < len(lines) else ""
        return f"{p} ({side}) lines {start}-{end}:\n{body}{more}"

    def _t_grep(self, pattern: str, glob: str | None = None) -> str:
        rx = compile_pattern(pattern)
        hits = []
        for path in self.bundle.files("head"):
            if glob and not fnmatch.fnmatch(path, glob):
                continue
            text = self.bundle.read(path)
            if not text:
                continue
            for i, line in enumerate(text.splitlines(), 1):
                if rx.search(line[:LINE_CAP]):
                    hits.append(f"{path}:{i}: {line.strip()[:200]}")
                    if len(hits) >= GREP_MAX:
                        return "\n".join(hits) + f"\n(stopped at {GREP_MAX} matches)"
        return "\n".join(hits) or "no matches"

    def _t_list_dir(self, path: str = "") -> str:
        prefix = (Bundle.normalize(path) + "/") if path and Bundle.normalize(path) else ""
        entries = set()
        for f in self.bundle.files("head"):
            if f.startswith(prefix):
                rest = f[len(prefix):]
                entries.add(rest.split("/", 1)[0] + ("/" if "/" in rest else ""))
        return "\n".join(sorted(entries)[:300]) or "empty or not a folder"

    def _t_get_diff(self, path: str) -> str:
        d = self.bundle.ctx.diff.get(Bundle.normalize(path) or "")
        if d is None:
            return f"`{path}` isn't changed in this PR. Changed files: " + ", ".join(self.bundle.ctx.changed_files(True))
        return d.patch[:OUTPUT_CAP] if d.patch else f"{path}: {d.status}, no text diff (binary or too large)"

    # ---------- code graph ----------

    def _graph(self):
        return self.bundle.graph()[0]

    def _t_get_symbol(self, symbol: str) -> str:
        rows = self._graph().find(symbol)
        if not rows:
            return f"no symbol named `{symbol}`"
        out = []
        for r in rows[:5]:
            lines = self.bundle.lines(r["file"])
            body = "\n".join(f"{i:5d}  {lines[i - 1]}" for i in range(r["start_line"], min(r["end_line"], len(lines),
                                                                                             r["start_line"] + 80) + 1))
            out.append(f"{r['qualname']} ({r['kind']}) {r['file']}:{r['start_line']}-{r['end_line']}\n{body}")
        return "\n\n".join(out)

    def _t_get_callers(self, symbol: str, depth: int = 1) -> str:
        from blast_radius.graph.walk import walk_callers
        g = self._graph()
        rows = g.find(symbol)
        if not rows:
            return f"no symbol named `{symbol}`"
        out = []
        for r in rows[:3]:
            res = walk_callers(g, r["id"], max(1, min(int(depth or 1), 3)), hub_threshold=20, node_cap=60)
            out.append(f"callers of {r['qualname']} ({r['file']}):")
            out += [f"  hop {n.hop}: {n.file}:{n.line} {n.qualname} (via {n.via}, confidence {n.confidence:.2f}"
                    f"{', test' if n.is_test else ''})" for n in res.nodes] or ["  none found"]
            if res.hub:
                out.append(f"  ({res.hub_count} callers: a shared helper; only a sample is shown)")
        return "\n".join(out)

    def _t_find_references(self, name: str) -> str:
        if not re.fullmatch(r"[A-Za-z_][\w.$]{0,120}", name or ""):
            return "error: give a plain identifier"
        g = self._graph()
        refs = [f"{r['file']}:{r['line']} ({r['kind']})" for r in g.refs_by_name(name.split(".")[-1])][:60]
        rx = re.compile(rf"\b{re.escape(name.split('.')[-1])}\b")
        text_hits = []
        for path in self.bundle.files("head"):
            t = self.bundle.read(path)
            if not t:
                continue
            for i, line in enumerate(t.splitlines(), 1):
                if rx.search(line[:LINE_CAP]):
                    text_hits.append(f"{path}:{i}: {line.strip()[:160]}")
                    if len(text_hits) >= GREP_MAX:
                        break
        return "code references:\n" + ("\n".join(refs) or "none") + "\n\ntext matches:\n" + ("\n".join(text_hits) or "none")

    def _t_find_tests(self, symbol: str) -> str:
        from blast_radius.graph.walk import walk_callers
        g = self._graph()
        rows = g.find(symbol)
        if not rows:
            return f"no symbol named `{symbol}`"
        tests = []
        for r in rows[:3]:
            for n in walk_callers(g, r["id"], 3, hub_threshold=50, node_cap=200).nodes:
                if n.is_test:
                    tests.append(f"{n.file}:{n.line} {n.qualname} (hop {n.hop})")
        return "\n".join(sorted(set(tests))) or f"no tests reach `{symbol}`"

    # ---------- knowledge ----------

    def _t_get_conventions(self) -> str:
        conv = self.knowledge.get("text") or self.knowledge.get("conventions")
        if isinstance(conv, dict):
            conv = conv.get("text")
        return conv if isinstance(conv, str) and conv.strip() else "no conventions are set up for this repo"

    def _t_get_auth_pattern(self) -> str:
        auth = (self.knowledge.get("repo_profile") or {}).get("auth_pattern")
        return json.dumps(auth, indent=1) if auth else "no auth pattern is known for this repo"

    def _t_get_contract(self, path: str) -> str:
        p = Bundle.normalize(path)
        text = self.bundle.read(p or "") if p else None
        if text is None:
            return f"`{path}` isn't a readable file at the head"
        return f"{p}:\n{text[:OUTPUT_CAP]}"
