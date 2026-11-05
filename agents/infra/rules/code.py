"""Small, dependency-free code helpers: function ranges, loops and call text for Python and JS/TS.

These are heuristics over text (no tree-sitter needed). They only have to be good enough to say "this added
line is inside function F, inside a loop, inside an async request handler"; the judge checks the rest.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

PY_EXT = {"py"}
JS_EXT = {"ts", "tsx", "js", "jsx", "mjs", "cjs", "mts", "cts"}


def lang_of(path: str, language: str | None = None) -> str | None:
    """'python', 'js' (JavaScript and TypeScript) or None."""
    if language == "python":
        return "python"
    if language in ("typescript", "javascript", "tsx"):
        return "js"
    ext = path.rsplit(".", 1)[-1].lower() if "." in path else ""
    if ext in PY_EXT:
        return "python"
    if ext in JS_EXT:
        return "js"
    return None


def cap_words(text: str, limit: int = 120) -> str:
    """Trim prose to `limit` words, keeping line breaks (bullets) intact."""
    out, n = [], 0
    for line in text.split("\n"):
        words = line.split(" ")
        visible = [w for w in words if w]
        if n + len(visible) <= limit:
            out.append(line)
            n += len(visible)
            continue
        room = limit - n
        if room > 0:
            kept, c = [], 0
            for w in words:
                if w:
                    if c >= room:
                        break
                    c += 1
                kept.append(w)
            out.append(" ".join(kept).rstrip() + " …")
        break
    return "\n".join(out).strip()


_STR = re.compile(r"'(?:\\.|[^'\\])*'|\"(?:\\.|[^\"\\])*\"|`(?:\\.|[^`\\])*`")


def strip_code(line: str, lang: str) -> str:
    """The line with string literals blanked and trailing comments removed (for brace and keyword checks)."""
    s = _STR.sub(lambda m: m.group(0)[0] + " " * (len(m.group(0)) - 2) + m.group(0)[-1], line)
    if lang == "python":
        i = s.find("#")
    else:
        i = s.find("//")
    return s[:i] if i != -1 else s


def indent_of(line: str) -> int:
    return len(line.expandtabs(4)) - len(line.expandtabs(4).lstrip())


@dataclass
class Func:
    name: str
    start: int                    # 1-based line of the def / function header
    end: int                      # 1-based last line of the body
    is_async: bool = False
    header: str = ""              # decorators + signature text
    params: str = ""
    decorators: list[str] = field(default_factory=list)

    def contains(self, line: int) -> bool:
        return self.start <= line <= self.end


# ---------- Python ----------

PY_DEF = re.compile(r"^(\s*)(async\s+)?def\s+(\w+)\s*\(")


def python_functions(lines: list[str]) -> list[Func]:
    out: list[Func] = []
    for i, raw in enumerate(lines):
        m = PY_DEF.match(raw)
        if not m:
            continue
        ind = indent_of(raw)
        decorators = []
        j = i - 1
        while j >= 0 and lines[j].strip().startswith("@"):
            decorators.insert(0, lines[j].strip())
            j -= 1
        # signature may span lines: balance parentheses until the closing ':'
        depth, sig_end, k = 0, i, i
        while k < len(lines) and k < i + 30:
            s = strip_code(lines[k], "python")
            depth += s.count("(") - s.count(")")
            if depth <= 0 and s.rstrip().endswith(":"):
                sig_end = k
                break
            k += 1
        sig = " ".join(x.strip() for x in lines[i:sig_end + 1])
        params = sig[sig.find("(") + 1: sig.rfind(")")] if ")" in sig else ""
        end = sig_end
        k = sig_end + 1
        while k < len(lines):
            s = lines[k]
            if not s.strip() or s.lstrip().startswith("#"):
                k += 1
                continue
            if indent_of(s) <= ind:
                break
            end = k
            k += 1
        out.append(Func(m.group(3), i + 1, end + 1, bool(m.group(2)), "\n".join(decorators + [sig]), params,
                        decorators))
    return out


# ---------- JavaScript / TypeScript ----------

JS_CONTROL = {"if", "for", "while", "switch", "catch", "with", "return", "function", "else", "do", "try"}
JS_FUNC = re.compile(r"\bfunction\b\s*\*?\s*(\w*)\s*(?:<[^>]*>)?\s*\(")
JS_ARROW = re.compile(r"(?:(\w+)\s*[:=]\s*)?(?:\basync\s+)?(?:\(([^()]*)\)|(\w+))\s*(?::\s*[^=;{]+)?=>")
JS_METHOD = re.compile(r"^\s*(?:(?:public|private|protected|static|readonly|override|export|default|async|get|set)\s+)*"
                       r"(\w+)\s*(?:<[^>]*>)?\s*\(([^)]*)\)\s*(?::\s*[^{=]+)?\{")


def _js_block_end(lines: list[str], i: int, col: int) -> int | None:
    """Line (0-based) where the `{` block opening at or after (i, col) closes; None if no brace follows soon."""
    depth = 0
    opened = False
    for k in range(i, min(len(lines), i + 4000)):
        s = strip_code(lines[k], "js")
        start = col if k == i else 0
        for ch in s[start:]:
            if ch == "{":
                depth += 1
                opened = True
            elif ch == "}":
                depth -= 1
                if opened and depth == 0:
                    return k
        if not opened and k >= i + 3:
            return None
    return len(lines) - 1 if opened else None


def js_functions(lines: list[str]) -> list[Func]:
    out: list[Func] = []
    for i, raw in enumerate(lines):
        s = strip_code(raw, "js")
        found = []
        for m in JS_FUNC.finditer(s):
            found.append((m.start(), m.group(1) or "<anonymous>", "", m.end()))
        for m in JS_ARROW.finditer(s):
            found.append((m.start(), m.group(1) or "<arrow>", m.group(2) or m.group(3) or "", m.end()))
        mm = JS_METHOD.match(s)
        if mm and mm.group(1) not in JS_CONTROL:
            found.append((mm.start(1), mm.group(1), mm.group(2), mm.end() - 1))
        for start, name, params, after in found:
            if not params and "(" in s[start:after]:
                params = s[s.find("(", start) + 1: s.find(")", start)] if ")" in s[start:] else ""
            rest = s[after:].lstrip()
            is_async = bool(re.search(r"\basync\b", s[max(0, start - 40): after]))
            if rest.startswith("{") or (not rest and i + 1 < len(lines) and lines[i + 1].strip().startswith("{")) \
                    or JS_FUNC.match(s[start:]) or (mm and start == mm.start(1)):
                end = _js_block_end(lines, i, after)
                if end is None:
                    end = i
            else:
                end = i      # expression-bodied arrow: count the line itself
                depth = 0
                for k in range(i, min(len(lines), i + 30)):
                    t = strip_code(lines[k], "js")
                    depth += t.count("(") - t.count(")")
                    end = k
                    if depth <= 0:
                        break
            out.append(Func(name, i + 1, end + 1, is_async, raw.strip(), params))
    return out


def functions(lang: str, lines: list[str]) -> list[Func]:
    return python_functions(lines) if lang == "python" else js_functions(lines)


def enclosing(funcs: list[Func], line: int) -> list[Func]:
    """Functions containing `line`, innermost first."""
    return sorted((f for f in funcs if f.contains(line)), key=lambda f: (-f.start, f.end))


# ---------- loops ----------

PY_LOOP = re.compile(r"^\s*(async\s+)?for\s+(.+?)\s+in\s+(.+):\s*(#.*)?$")
PY_COMPREHENSION = re.compile(r"\bfor\s+[\w, ()]+\s+in\s+")
SMALL_RANGE = re.compile(r"range\(\s*\d{1,2}\s*\)")
RETRY_NAME = re.compile(r"\b(attempt|retry|retries|tries|try_)\w*\b")


def python_loop(lines: list[str], line: int, func: Func) -> int | None:
    """1-based line of the `for` loop whose body contains `line` (inside `func`), or None.

    `while` loops aren't counted (they're usually pagination or polling), and neither are small retry loops."""
    cur = indent_of(lines[line - 1])
    for k in range(line - 1, func.start - 1, -1):
        raw = lines[k - 1]
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        ind = indent_of(raw)
        if ind >= cur:
            continue
        cur = ind
        m = PY_LOOP.match(raw)
        if m:
            target, it = m.group(2), m.group(3)
            if SMALL_RANGE.search(it) or RETRY_NAME.search(target):
                return None
            return k
        if PY_DEF.match(raw):
            return None
    return None


def python_comprehension_before(line_text: str, col: int) -> bool:
    """`[fetch(x) for x in xs]`: the call sits in a comprehension on the same line."""
    s = strip_code(line_text, "python")
    m = PY_COMPREHENSION.search(s, col)
    return bool(m) and any(b in s[:col] for b in "[({")


JS_LOOP_OPEN = re.compile(r"\b(for|while)\s*(await\s*)?\(|\.(forEach|map|flatMap|reduce|filter|some|every|"
                          r"forEachAsync)\s*\(")


def js_loop(lines: list[str], line: int, col: int, func: Func) -> int | None:
    """1-based line of a loop (for/while/.map/.forEach...) enclosing (line, col) within `func`, or None."""
    stack: list[tuple[int, bool]] = []
    for k in range(func.start, line + 1):
        s = strip_code(lines[k - 1], "js")
        if k == line:
            s = s[:col]
        last = 0
        for idx, ch in enumerate(s):
            if ch == "{":
                stack.append((k, bool(JS_LOOP_OPEN.search(s[last:idx]))))
            elif ch == "}":
                if stack:
                    stack.pop()
                last = idx + 1
        if k == line and JS_LOOP_OPEN.search(s):      # ids.map(id => fetch(id)) on one line
            return k
    for k, is_loop in reversed(stack):
        if is_loop:
            return k
    return None


# ---------- calls ----------

def call_text(lines: list[str], line: int, col: int, max_lines: int = 15) -> str:
    """The call starting at (line, col) up to its closing parenthesis (or `max_lines`), as one string."""
    depth = 0
    out = []
    started = False
    for k in range(line, min(len(lines), line + max_lines - 1) + 1):
        raw = lines[k - 1]
        seg = raw[col:] if k == line else raw
        clean = strip_code(seg, "js")
        for i, ch in enumerate(clean):
            if ch == "(":
                depth += 1
                started = True
            elif ch == ")":
                depth -= 1
                if started and depth == 0:
                    out.append(seg[:i + 1])
                    return " ".join(x.strip() for x in out)
        out.append(seg)
    return " ".join(x.strip() for x in out)


def top_level_args(call: str) -> int:
    """Number of top-level arguments in `name(a, b, c)`."""
    i = call.find("(")
    if i == -1:
        return 0
    body = strip_code(call[i + 1: call.rfind(")") if call.rfind(")") > i else len(call)], "js")
    if not body.strip():
        return 0
    depth, n = 0, 1
    for ch in body:
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth -= 1
        elif ch == "," and depth == 0:
            n += 1
    return n


# ---------- request paths ----------

PY_ROUTE_DECORATOR = re.compile(r"@\w*(?:\.\w+)*\.(route|get|post|put|patch|delete|api_route|websocket)\b|"
                                r"@(api_view|action|require_http_methods|login_required|csrf_exempt)\b")
PY_HANDLER_PARAM = re.compile(r"\b(request|req)\b\s*(?::|,|\)|$)|\bevent\b\s*,\s*\bcontext\b")
PY_HANDLER_PATH = re.compile(r"(^|/)(views?|handlers?|routes?|api|endpoints?|controllers?)(/|\.py$|_)")
JS_ROUTE = re.compile(r"\b(app|router|server|api|fastify|route)\.(get|post|put|patch|delete|all|use|route|handle)\s*\(")
JS_HANDLER_PARAM = re.compile(r"\(\s*(req|request|ctx|event)\b[^)]*\)|\b(req|request)\s*:\s*\w*Request")
JS_NEXT_HANDLER = re.compile(r"export\s+(async\s+)?function\s+(GET|POST|PUT|PATCH|DELETE|handler)\b|"
                             r"export\s+(const|default)\s+\w*[Hh]andler\b")


def is_request_handler(lang: str, path: str, funcs: list[Func], text: str) -> bool:
    """Any of the enclosing functions looks like an HTTP/Lambda request handler."""
    for f in funcs:
        if lang == "python":
            if any(PY_ROUTE_DECORATOR.search(d) for d in f.decorators):
                return True
            if PY_HANDLER_PARAM.search(f.params) or f.name in ("handler", "lambda_handler"):
                return True
        else:
            if JS_ROUTE.search(f.header) or JS_HANDLER_PARAM.search("(" + f.params + ")") \
                    or JS_NEXT_HANDLER.search(f.header) or f.name.lower().endswith("handler"):
                return True
    if lang == "python" and PY_HANDLER_PATH.search(path.lower()):
        return True
    return False
