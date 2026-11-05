"""Shared helpers for the security rules: language detection, comment detection, statement windows and a small
call-argument splitter that respects string literals. Pure Python, no model, no subprocesses."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from bwr.agent import is_test_path
from bwr.sdk.masking import find_secrets

PY_EXT = {"py", "pyi"}
JS_EXT = {"js", "jsx", "mjs", "cjs", "ts", "tsx", "mts", "cts"}
SKIP_DIRS = ("node_modules/", "vendor/", "dist/", "build/", ".venv/", "venv/", "site-packages/", "__pycache__/",
             "third_party/", ".git/")

# Values that come straight from a request or the process environment.
REQUEST_ISH = re.compile(
    r"\b(?:request|req|ctx\.request|event|params|query|body|args|form|GET|POST|FILES|json|payload|data|input|"
    r"argv|cookies|headers|user_input|raw)\b")


def lang_of(path: str, language: str | None = None) -> str | None:
    """'python', 'js' (JavaScript and TypeScript) or None."""
    if language == "python":
        return "python"
    if language in ("javascript", "typescript", "tsx", "jsx"):
        return "js"
    ext = path.rsplit(".", 1)[-1].lower() if "." in path else ""
    if ext in PY_EXT:
        return "python"
    if ext in JS_EXT:
        return "js"
    return None


def skipped_dir(path: str) -> bool:
    p = "/" + path
    return any(f"/{d}" in p for d in SKIP_DIRS)


@dataclass
class Source:
    path: str
    lang: str
    lines: list[str]
    added: set[int] = field(default_factory=set)
    valid: set[int] = field(default_factory=set)

    @property
    def is_test(self) -> bool:
        return is_test_path(self.path) or "fixture" in self.path.lower()

    def line(self, n: int) -> str:
        return self.lines[n - 1] if 1 <= n <= len(self.lines) else ""

    def is_comment(self, n: int) -> bool:
        s = self.line(n).lstrip()
        if self.lang == "python":
            return s.startswith("#")
        return s.startswith(("//", "/*", "*"))

    def code(self, n: int) -> str:
        """The line without a trailing comment (best effort; ignores comment markers inside strings)."""
        text = self.line(n)
        marker = "#" if self.lang == "python" else "//"
        out, quote, i = [], None, 0
        while i < len(text):
            ch = text[i]
            if quote:
                if ch == "\\":
                    out.append(text[i:i + 2])
                    i += 2
                    continue
                if ch == quote:
                    quote = None
            elif ch in "'\"`":
                quote = ch
            elif text.startswith(marker, i):
                break
            out.append(ch)
            i += 1
        return "".join(out)

    def window(self, n: int, max_lines: int = 15) -> tuple[str, int]:
        """The statement starting at line n: lines joined until brackets balance and strings close."""
        depth, end = 0, n
        parts = []
        for k in range(n, min(len(self.lines), n + max_lines - 1) + 1):
            text = self.code(k) if k == n or not self._in_string(parts) else self.line(k)
            parts.append(text)
            end = k
            joined = "\n".join(parts)
            depth = _depth(joined)
            if depth <= 0 and not self._in_string(parts):
                break
        return "\n".join(parts), end

    def _in_string(self, parts: list[str]) -> bool:
        joined = "\n".join(parts)
        if self.lang == "python":
            return joined.count('"""') % 2 == 1 or joined.count("'''") % 2 == 1
        return joined.count("`") % 2 == 1

    def quote(self, n: int) -> str | None:
        """A verbatim, secret-free quote of line n, or None."""
        s = self.line(n).strip()
        if not s or find_secrets(s):
            return None
        return s[:200] if len(s) <= 200 else None

    def touched(self, start: int, end: int) -> list[int]:
        return [k for k in range(start, end + 1) if k in self.added]


def _depth(text: str) -> int:
    depth, quote, i = 0, None, 0
    while i < len(text):
        ch = text[i]
        if quote:
            if ch == "\\":
                i += 2
                continue
            if text.startswith(quote, i):
                i += len(quote)
                quote = None
                continue
        else:
            if text.startswith('"""', i) or text.startswith("'''", i):
                quote = text[i:i + 3]
                i += 3
                continue
            if ch in "'\"`":
                quote = ch
            elif ch in "([{":
                depth += 1
            elif ch in ")]}":
                depth -= 1
        i += 1
    return depth


def call_args(text: str, open_idx: int) -> list[str] | None:
    """Split the arguments of the call whose '(' is at text[open_idx]. None if it doesn't close."""
    depth, quote, i, start = 0, None, open_idx, open_idx + 1
    args: list[str] = []
    while i < len(text):
        ch = text[i]
        if quote:
            if ch == "\\":
                i += 2
                continue
            if text.startswith(quote, i):
                i += len(quote)
                quote = None
                continue
            i += 1
            continue
        if text.startswith('"""', i) or text.startswith("'''", i):
            quote = text[i:i + 3]
            i += 3
            continue
        if ch in "'\"`":
            quote = ch
        elif ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth -= 1
            if depth == 0:
                last = text[start:i].strip()
                if last:
                    args.append(last)
                return args
        elif ch == "," and depth == 1:
            args.append(text[start:i].strip())
            start = i + 1
        i += 1
    return None


STRING_ONLY = re.compile(r"""^(?:[rRbBuU]{0,2}(?:"[^"\\]*(?:\\.[^"\\]*)*"|'[^'\\]*(?:\\.[^'\\]*)*')\s*)+$""")


def is_plain_literal(arg: str, lang: str) -> bool:
    """A string literal with no interpolation (or a number)."""
    a = arg.strip()
    if re.fullmatch(r"-?\d+(\.\d+)?", a):
        return True
    if lang == "js" and a.startswith("`") and a.endswith("`") and "${" not in a:
        return True
    return bool(STRING_ONLY.match(a))


def identifiers(expr: str) -> list[str]:
    """Root identifiers in an expression: `req.query.id` → `req`, `int(x)` → `int`, `x`."""
    return re.findall(r"(?<![\w$.'\"])([A-Za-z_$][\w$]*)", expr)


CONSTANT = re.compile(r"^(?:[A-Z][A-Z0-9_]*|-?\d+(?:\.\d+)?|True|False|None|true|false|null)$")
CASTS = re.compile(r"^(?:int|float|bool|len|Number|parseInt|parseFloat|uuid\.UUID|str\(int)\s*\(")


def looks_constant(expr: str) -> bool:
    e = expr.strip().strip("()").strip()
    if not e:
        return True
    if CONSTANT.match(e) or CASTS.match(e):
        return True
    # self.TABLE / cls.TABLE / settings.TABLE_NAME
    return bool(re.fullmatch(r"[\w$]+(?:\.[A-Z][A-Z0-9_]*)+", e))


def find_def_before(src: Source, line: int, name: str, limit: int = 120) -> int | None:
    """Line where `name` was last assigned, or was a parameter of the enclosing function, before `line`."""
    assign = re.compile(rf"(?<![\w$.])(?:(?:const|let|var)\s+)?{re.escape(name)}\s*(?::[^=]+)?=(?![=>])")
    param_py = re.compile(rf"^\s*(?:async\s+)?def\s+\w+\s*\((?:[^)]*[(,\s])?{re.escape(name)}\b")
    param_js = re.compile(rf"(?:function\b[^(]*|^|[=,(:]\s*(?:async\s*)?)\((?:[^)]*[,\s{{])?{re.escape(name)}\b[^)]*\)")
    for k in range(line, max(0, line - limit), -1):
        text = src.line(k)
        if k < line and assign.search(text):
            return k
        if src.lang == "python" and param_py.search(text):
            return k
        if src.lang == "js" and param_js.search(text) and ("=>" in text or "function" in text or "{" in text):
            return k
    return None
