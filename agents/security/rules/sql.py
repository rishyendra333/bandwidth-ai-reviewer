r"""security/sql-interpolation: SQL built from strings with values spliced in, passed to a query sink.

Python: f-strings, `%` formatting, `.format()` and `+` concatenation passed to `execute`, `executemany`,
`executescript`, `raw`, `text()`, `read_sql`. JS/TS: template literals with `${}` and `+` concatenation passed to
`query(`, `execute(`, `raw(`, `whereRaw(`, `$queryRawUnsafe(`, `$executeRawUnsafe(`. The string can be built
inline or in a variable assigned earlier in the same function. Parameterized calls (`execute(sql, params)` with a
plain literal), tagged templates (`sql\`...\``, Prisma `$queryRaw\`...\``) and values that are plainly constant
(UPPER_CASE names, numbers, `int(...)`, `?`/`%s` placeholder lists) produce no candidate.
"""

from __future__ import annotations

import re

from bwr.models import Candidate

from .common import REQUEST_ISH, Source, call_args, find_def_before, identifiers, is_plain_literal, looks_constant

RULE = "security/sql-interpolation"

SQL_KW = re.compile(
    r"(?is)\b(?:select\b.{0,400}?\bfrom|insert\s+into|update\s+[\w.\"`]+\s+set|delete\s+from|drop\s+(?:table|database)"
    r"|alter\s+table|create\s+table|truncate\s+table|where\s+\w|order\s+by|group\s+by|values\s*\()")

PY_SINK = re.compile(r"(?<![\w$])(?:[\w$.\])]+\.)?(?P<fn>executemany|executescript|execute|raw|text|read_sql_query|"
                     r"read_sql|extra)\s*\(")
JS_SINK = re.compile(r"(?<![\w$])(?:[\w$.\])]+\.)?(?P<fn>\$queryRawUnsafe|\$executeRawUnsafe|queryRawUnsafe|"
                     r"executeRawUnsafe|whereRaw|orderByRaw|havingRaw|joinRaw|query|execute|raw|unsafe)\s*\(")
STRICT_PY = {"execute", "executemany", "executescript"}          # interpolation alone is enough
STRICT_JS = {"$queryRawUnsafe", "$executeRawUnsafe", "queryRawUnsafe", "executeRawUnsafe", "unsafe"}

PY_ASSIGN = re.compile(r"^\s*(?P<name>[A-Za-z_]\w*)\s*(?::\s*[\w\[\], ]+)?\s*(?P<op>\+?=)(?!=)\s*(?P<rhs>\S.*)$")
JS_ASSIGN = re.compile(r"^\s*(?:(?:const|let|var)\s+)?(?P<name>[A-Za-z_$][\w$]*)\s*(?::\s*[\w<>\[\]| ]+)?\s*"
                       r"(?P<op>\+?=)(?![=>])\s*(?P<rhs>\S.*)$")
PLACEHOLDER_LIST = re.compile(r"""join\s*\(.*['"](?:\?|%s|\$\d*|:\w+)['"]|['"](?:\?|%s)\s*,?\s*['"]\s*\*""")


def _py_interpolations(expr: str) -> list[str] | None:
    """Spliced-in expressions if `expr` builds a string by interpolation, else None."""
    out: list[str] = []
    found = False
    for m in re.finditer(r"""(?<![\w])[rRbB]?[fF][rRbB]?("{3}|'{3}|"|')(.*?)\1""", expr, re.S):
        exprs = [e for e in re.findall(r"(?<!\{)\{([^{}]+)\}(?!\})", m.group(2))]
        if exprs:
            found = True
            out += [e.split("!")[0].split(":")[0] for e in exprs]
    m = re.search(r"""(?:"[^"\\\n]*(?:\\.[^"\\\n]*)*"|'[^'\\\n]*(?:\\.[^'\\\n]*)*')\s*%\s*(?P<rest>[^%\s].*)$""", expr, re.S)
    if m:
        found = True
        rest = m.group("rest").strip().strip("()").strip()
        out += [p for p in (x.strip() for x in rest.split(",")) if p]
    m = re.search(r"""["']\s*\.format\s*\(""", expr)
    if m:
        args = call_args(expr, m.end() - 1) or []
        found = True
        out += [a.split("=", 1)[-1] for a in args]
    if re.search(r"""["']\s*\+\s*[^\s"']|[^\s"'+]\s*\+\s*[rRbBfF]{0,2}["']""", expr):
        found = True
        stripped = re.sub(r"""[rRbBfF]{0,2}("{3}|'{3}|"|')(.*?)\1""", " ", expr, flags=re.S)
        out += [p.strip() for p in stripped.split("+") if p.strip() and p.strip() not in ("(", ")")]
    return out if found else None


def _js_interpolations(expr: str) -> list[str] | None:
    e = expr.strip()
    if re.match(r"[\w$.]+\s*`", e):          # tagged template: sql`...`, Prisma.sql`...`
        return None
    out: list[str] = []
    found = False
    for m in re.finditer(r"`([^`]*)`", e, re.S):
        exprs = re.findall(r"\$\{([^}]+)\}", m.group(1))
        if exprs:
            found = True
            out += exprs
    if re.search(r"""["'`]\s*\+\s*[^\s"'`]|[^\s"'`+]\s*\+\s*["'`]""", e):
        found = True
        stripped = re.sub(r"""("|'|`)(.*?)\1""", " ", e, flags=re.S)
        out += [p.strip() for p in stripped.split("+") if p.strip() and p.strip() not in ("(", ")")]
    return out if found else None


def _interp(src: Source, expr: str) -> list[str] | None:
    return _py_interpolations(expr) if src.lang == "python" else _js_interpolations(expr)


class _Assign:
    def __init__(self, name: str, line: int, end: int, rhs: str, exprs: list[str] | None, sqlish: bool):
        self.name, self.line, self.end, self.rhs, self.exprs, self.sqlish = name, line, end, rhs, exprs, sqlish


def _assignments(src: Source) -> dict[str, list[_Assign]]:
    pat = PY_ASSIGN if src.lang == "python" else JS_ASSIGN
    out: dict[str, list[_Assign]] = {}
    for n in range(1, len(src.lines) + 1):
        if src.is_comment(n):
            continue
        m = pat.match(src.code(n))
        if not m:
            continue
        text, end = src.window(n)
        rhs = text[text.find(m.group("rhs")[:20]):] if m.group("rhs")[:20] in text else m.group("rhs")
        name = m.group("name")
        prev = out.get(name, [])
        sqlish = bool(SQL_KW.search(rhs)) or (m.group("op") == "+=" and any(a.sqlish for a in prev))
        out.setdefault(name, []).append(_Assign(name, n, end, rhs, _interp(src, rhs), sqlish))
    return out


def _classify(src: Source, exprs: list[str], at: int, assigns: dict[str, list[_Assign]]) -> tuple[str, int | None]:
    """('constant' | 'request' | 'param' | 'unknown', source line)."""
    risky: list[tuple[str, int | None]] = []
    for e in exprs:
        e = e.strip()
        if not e or looks_constant(e):
            continue
        roots = identifiers(e)
        if not roots:
            continue
        if REQUEST_ISH.search(e):
            risky.append(("request", at))
            continue
        root = roots[0]
        prior = [a for a in assigns.get(root, []) if a.line < at]
        if prior and PLACEHOLDER_LIST.search(prior[-1].rhs):
            continue
        if prior and all(looks_constant(x) for x in [prior[-1].rhs]):
            continue
        src_line = find_def_before(src, at, root)
        if src_line is not None and REQUEST_ISH.search(src.line(src_line)):
            risky.append(("request", src_line))
        elif src_line is not None and re.search(r"\bdef\b|function|=>", src.line(src_line)):
            risky.append(("param", src_line))
        else:
            risky.append(("unknown", src_line))
    if not risky:
        return "constant", None
    for kind in ("request", "param", "unknown"):
        for k, ln in risky:
            if k == kind:
                return kind, ln
    return "unknown", None


EXAMPLE_INPUT = "' OR '1'='1"


def scan(src: Source) -> list[Candidate]:
    sink_re = PY_SINK if src.lang == "python" else JS_SINK
    strict = STRICT_PY if src.lang == "python" else STRICT_JS
    assigns = _assignments(src)
    out: list[Candidate] = []
    seen: set[int] = set()
    for n in range(1, len(src.lines) + 1):
        if src.is_comment(n):
            continue
        code = src.code(n)
        for m in sink_re.finditer(code):
            fn = m.group("fn")
            text, end = src.window(n)
            # find this match's '(' in the joined window
            offset = text.find(code[m.start():m.end()])
            if offset < 0:
                continue
            args = call_args(text, offset + (m.end() - m.start()) - 1)
            if not args:
                continue
            first = args[0]
            if is_plain_literal(first, src.lang):
                continue
            exprs = _interp(src, first)
            source_assign = None
            if exprs is None and re.fullmatch(r"[A-Za-z_$][\w$]*", first):
                prior = [a for a in assigns.get(first, []) if a.line < n]
                built = [a for a in prior if a.exprs is not None and a.sqlish]
                if not built:
                    continue
                source_assign = built[-1]
                exprs = [e for a in built for e in (a.exprs or [])]
                sql_text = " ".join(a.rhs for a in prior)
            else:
                sql_text = first
            if exprs is None:
                continue
            if fn not in strict and not SQL_KW.search(sql_text):
                continue
            if fn in ("query", "execute", "raw") and src.lang == "js" and not SQL_KW.search(sql_text):
                continue
            touched = src.touched(n, end) or (src.touched(source_assign.line, source_assign.end)
                                              if source_assign else [])
            if not touched:
                continue
            anchor = n if src.touched(n, end) else touched[0]
            if anchor in seen:
                continue
            kind, src_line = _classify(src, exprs, n, assigns)
            if kind == "constant":
                continue
            seen.add(anchor)
            spliced = next((e.strip() for e in exprs if e.strip() and not looks_constant(e)), exprs[0].strip())[:60]
            confidence = {"request": 0.93, "param": 0.88, "unknown": 0.8}[kind]
            severity = "critical" if kind == "request" else "high"
            if src.is_test:
                confidence -= 0.2
            evidence = [f"{src.path}:{n}"]
            if source_assign and source_assign.line != n:
                evidence.append(f"{src.path}:{source_assign.line}")
            if src_line and f"{src.path}:{src_line}" not in evidence:
                evidence.append(f"{src.path}:{src_line}")
            quotes = [q for q in (src.quote(k) for k in dict.fromkeys([n] + ([source_assign.line]
                                                                          if source_assign else []))) if q]
            where = (f"built at line {source_assign.line} and run at line {n}" if source_assign
                     else f"run at line {n}")
            origin = {"request": "request data", "param": "a function argument", "unknown": "a variable"}[kind]
            origin_at = f" (line {src_line})" if src_line else ""
            title = f"SQL query built by string interpolation of `{spliced}`"
            if src.lang == "python":
                fix = 'cursor.execute("SELECT * FROM users WHERE id = %s", (user_id,))  # driver binds the value'
            else:
                fix = 'await db.query("SELECT * FROM users WHERE id = $1", [userId]); // driver binds the value'
            body = (f"`{spliced}` comes from {origin}{origin_at} and is spliced into SQL that is {where} "
                    f"(`{fn}`). A value containing a quote changes the query itself, so an attacker can read or "
                    "modify other rows. Pass the value as a bound parameter instead of formatting it into the "
                    "string; for identifiers like column names, check against an allowlist.")
            detail = (f"Sink: `{fn}(...)` at {src.path}:{n}. "
                      + (f"Query string built at {src.path}:{source_assign.line}. " if source_assign else "")
                      + f"Interpolated: {', '.join(e.strip()[:40] for e in exprs[:4])}. Source: {origin}{origin_at}. "
                      "Confirm if the value can be attacker-controlled; demote if it's a constant, an int, or an "
                      "allowlisted identifier.")
            out.append(Candidate(
                rule=RULE, file=src.path, line=anchor,
                title=title, detail=detail, deterministic=True, severity=severity, confidence=round(confidence, 2),
                evidence=evidence,
                data={"body": body, "possible_fix": fix, "quotes": quotes, "kind": kind,
                      "example": f"With `{spliced}` = `{EXAMPLE_INPUT}`, the WHERE clause is always true and the "
                                 "query returns every row."}))
    return out
