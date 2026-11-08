"""Tests that reach a function through a URL instead of a call.

Web tests usually call an endpoint (`client.post("/api/v3/checks/bulk/pause")`), and the framework's router hands
the request to the view. The code graph has no edge from the test to the view, so without this every routed view,
and every helper it calls, looked untested.

`RouteIndex` collects (handler name → URL paths and route names) from route declarations in the head:
  Django       path("checks/bulk/pause", views.bulk_pause, name="hc-api-bulk-pause")   (also re_path, url)
  Flask/FastAPI  @app.route("/quote") / @router.get("/items/{id}") directly above `def handler`
  Express, Go, Gin, chi   app.get("/quote", handler) / mux.HandleFunc("/quote", handler)
A test file reaches the handler if it contains the URL's fixed part (everything before the first parameter, at
least two path segments or 8 characters, so `"/"` or `"items/"` alone never count) or the route's name.
"""

from __future__ import annotations

import posixpath
import re

ROUTE_FILE = re.compile(r"(?:^|/)(?:urls|routes?|routing|router|app|server|main|api)\.(?:py|js|ts|mjs|go)$")
ROUTE_DIR = re.compile(r"(?:^|/)(?:routes|routers|urls)/[^/]+\.(?:py|js|ts|mjs|go)$")

STR = r"""(?:r|f|b)?(['"`])(?P<url>[^'"`\n]*)\1"""
# path("x/", views.handler, name="n")  /  re_path(r"^x/$", handler)  /  url(...)
DJANGO = re.compile(rf"\b(?:path|re_path|url)\(\s*{STR}\s*,\s*(?P<target>[\w.]+)(?P<rest>[^\n]*)")
NAME_KW = re.compile(r"""\bname\s*=\s*(['"])(?P<name>[^'"\n]+)\1""")
# app.get("/x", handler)  /  router.post('/x', auth, handler)  /  mux.HandleFunc("/x", handler)  /  r.GET(...)
CALL = re.compile(rf"\.(?:get|post|put|patch|delete|all|use|route|handle|handlefunc|any)\(\s*{STR}\s*,"
                  r"(?P<args>[^\n]*)", re.IGNORECASE)
# @app.route("/x") / @bp.get("/x") / @router.post("/x/{id}") above `def handler`
DECORATOR = re.compile(rf"^\s*@[\w.]+\.(?:route|get|post|put|patch|delete|api_route|websocket)\(\s*{STR}")
DEF = re.compile(r"^\s*(?:async\s+)?def\s+(?P<name>\w+)\s*\(")
IDENT = re.compile(r"[A-Za-z_$][\w$]*")
PARAM = re.compile(r"<[^>]*>|\{[^}]*\}|:\w+|\(\?P<|\[|\(|\*|\$|\\")
MIN_FIXED = 8


def fixed_part(url: str) -> str | None:
    """The URL before its first parameter, with the regex anchors and slashes trimmed; None if too generic."""
    u = url.lstrip("^").strip()
    m = PARAM.search(u)
    if m:
        u = u[:m.start()]
    u = u.strip("/").strip()
    if not u:
        return None
    segments = [s for s in u.split("/") if s]
    if len(segments) < 2 and len(u) < MIN_FIXED:
        return None
    return u


class RouteIndex:
    def __init__(self) -> None:
        self.urls: dict[str, set[str]] = {}      # handler name → fixed URL parts
        self.names: dict[str, set[str]] = {}     # handler name → route names (Django `name=`)

    def add(self, handler: str, url: str, name: str | None = None) -> None:
        part = fixed_part(url)
        if part:
            self.urls.setdefault(handler, set()).add(part)
        if name:
            self.names.setdefault(handler, set()).add(name)

    def handles(self, handler: str) -> bool:
        return handler in self.urls or handler in self.names

    def tests_reaching(self, handler: str, test_files: list[str], read) -> list[str]:
        """Test files that request one of the handler's URLs or name one of its routes."""
        needles = [(p, False) for p in sorted(self.urls.get(handler, ()))]
        needles += [(n, True) for n in sorted(self.names.get(handler, ()))]
        if not needles:
            return []
        out = []
        for f in test_files:
            text = read(f) or ""
            for needle, is_name in needles:
                if (re.search(rf"""['"]{re.escape(needle)}['"]""", text) if is_name else needle in text):
                    out.append(f)
                    break
        return out


def build(files: list[str], read, extra: list[str] | None = None) -> RouteIndex:
    """Index the route declarations in route-looking files, plus `extra` (the changed source files)."""
    idx = RouteIndex()
    seen = set()
    for path in [f for f in files if ROUTE_FILE.search(f) or ROUTE_DIR.search(f)] + list(extra or []):
        if path in seen:
            continue
        seen.add(path)
        text = read(path)
        if not text or len(text) > 2_000_000:
            continue
        _scan(idx, text, posixpath.splitext(path)[1])
    return idx


def _scan(idx: RouteIndex, text: str, ext: str) -> None:
    lines = text.splitlines()
    for i, line in enumerate(lines):
        if ext == ".py":
            m = DJANGO.search(line)
            if m:
                parts = m.group("target").split(".")
                if parts[-1] == "as_view" and len(parts) > 1:
                    parts = parts[:-1]   # views.BulkView.as_view() → BulkView
                target = parts[-1]
                if target not in {"include", "as_view"}:
                    nm = NAME_KW.search(m.group("rest"))
                    idx.add(target, m.group("url"), nm.group("name") if nm else None)
                continue
            m = DECORATOR.match(line)
            if m:
                for nxt in lines[i + 1:i + 8]:
                    d = DEF.match(nxt)
                    if d:
                        idx.add(d.group("name"), m.group("url"))
                        break
                    if not nxt.strip().startswith("@") and nxt.strip():
                        break
                continue
        m = CALL.search(line)
        if m:
            idents = [x for x in IDENT.findall(m.group("args")) if x not in {"function", "async", "req", "res"}]
            if idents:
                # the handler is the last plain identifier: middleware comes first
                idx.add(idents[-1].rsplit(".", 1)[-1], m.group("url"))
