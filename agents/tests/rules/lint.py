"""Payload lint for generated tests (spec 8, stage 10, applied early by the agent).

A generated test is shown to reviewers as code they may paste into the repo, so it gets the same treatment as
a suggestion: a size cap, no URLs, no imports beyond the repo's own modules, its test framework and a few
stdlib basics, no process/network/dynamic-code calls, no encoded blobs and no secrets. `lint_test` returns a
list of problems; an empty list means the test passes. The lint never runs or imports the code: Python is
parsed with `ast` (parse only), other languages are checked with regexes.
"""

from __future__ import annotations

import ast
import re

from bwr.sdk.masking import find_secrets

MAX_LINES = 80

PY_STDLIB = {"os", "os.path", "re", "json", "math", "datetime", "pathlib", "typing", "decimal", "dataclasses",
             "unittest", "unittest.mock", "__future__"}
PY_FRAMEWORKS = {"pytest": {"pytest"}, "unittest": {"unittest", "unittest.mock"}}
JS_FRAMEWORKS = {"vitest": {"vitest"}, "jest": {"jest", "@jest/globals"}}
JS_BASICS = {"node:assert", "assert", "node:test"}
GO_STDLIB = {"testing", "fmt", "strings", "errors", "math", "time", "reflect", "sort", "strconv", "regexp",
             "encoding/json", "path/filepath", "bytes", "context"}

URL = re.compile(r"(?i)\b(?:https?|ftp|file|wss?)://|\bwww\.[a-z0-9-]+\.[a-z]{2,}")
BLOB = re.compile(r"[A-Za-z0-9+/=_-]{80,}")
# Dangerous calls in any language. Patterns, not execution: the lint only reads text.
BANNED = [
    (re.compile(r"(?<![\w.])eval\s*\("), "calls eval"),
    (re.compile(r"(?<![\w.])exec\s*\("), "calls exec"),
    (re.compile(r"(?<![\w.])compile\s*\("), "calls compile"),
    (re.compile(r"__import__|\bimportlib\b"), "imports modules dynamically"),
    (re.compile(r"\bsubprocess\b"), "uses subprocess"),
    (re.compile(r"\bos\s*\.\s*(?:system|popen|exec\w*|spawn\w*|fork|kill)\b"), "runs a shell or process"),
    (re.compile(r"\bsocket\b"), "opens sockets"),
    (re.compile(r"\brequests\b|\burllib\b|\bhttpx\b|\baiohttp\b|http\.client"), "makes network calls"),
    (re.compile(r"child_process|\bexecSync\b|\bspawnSync\b|\bnew\s+Function\s*\("), "runs a shell or process"),
    (re.compile(r"\bfetch\s*\(|\bXMLHttpRequest\b|\baxios\b"), "makes network calls"),
    (re.compile(r'"os/exec"|"net(?:/[a-z]+)?"|"syscall"|"unsafe"'), "imports a process or network package"),
    (re.compile(r"\bpickle\b|\bmarshal\b|\bctypes\b"), "uses unsafe serialization or native code"),
]


def _py_imports(code: str) -> tuple[list[str], str | None]:
    try:
        tree = ast.parse(code)
    except SyntaxError as e:
        return [], f"isn't valid Python ({e.msg} at line {e.lineno})"
    mods = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            mods += [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            if node.level and node.level > 0:
                continue   # relative import: the repo's own package
            mods.append(node.module or "")
    return mods, None


def _py_allowed(mod: str, own: set[str], framework: str | None) -> bool:
    allowed = PY_STDLIB | PY_FRAMEWORKS.get(framework or "pytest", set()) | {"pytest"}
    if mod in allowed or mod.startswith("pytest."):
        return True
    return bool(mod) and mod.split(".")[0] in own


JS_IMPORT = re.compile(r"""(?:\bimport\s+(?:[\s\S]*?\s+from\s+)?|\brequire\s*\(\s*|\bimport\s*\(\s*)['"]([^'"]+)['"]""")


def _js_allowed(mod: str, own: set[str], framework: str | None) -> bool:
    if mod.startswith(("./", "../", "@/", "~/")):
        return True
    allowed = JS_BASICS | JS_FRAMEWORKS.get(framework or "", set()) | {"vitest", "jest", "@jest/globals"}
    return mod in allowed or mod in own


GO_IMPORT_BLOCK = re.compile(r"\bimport\s*\(([^)]*)\)", re.S)
GO_IMPORT_ONE = re.compile(r'\bimport\s+(?:[\w.]+\s+)?"([^"]+)"')


def _go_imports(code: str) -> list[str]:
    mods = [m.group(1) for m in GO_IMPORT_ONE.finditer(code)]
    for block in GO_IMPORT_BLOCK.finditer(code):
        mods += re.findall(r'"([^"]+)"', block.group(1))
    return mods


def lint_test(code: str, language: str | None, own_modules: set[str] | None = None, framework: str | None = None,
              symbol: str | None = None) -> list[str]:
    """Problems with a generated test, or [] if it may be shown. `own_modules` are the repo's importable roots
    (Python top-level packages, JS package names, the Go module path)."""
    own = set(own_modules or ())
    problems: list[str] = []
    if not code or not code.strip():
        return ["is empty"]
    lines = code.strip("\n").splitlines()
    if len(lines) > MAX_LINES:
        problems.append(f"is {len(lines)} lines (max {MAX_LINES})")
    if "```" in code:
        problems.append("contains a code fence")
    if URL.search(code):
        problems.append("contains a URL")
    if BLOB.search(code):
        problems.append("contains an encoded blob")
    if find_secrets(code):
        problems.append("contains something that looks like a secret")
    for rx, why in BANNED:
        if rx.search(code):
            problems.append(why)
    lang = (language or "").lower()
    if lang == "python":
        mods, err = _py_imports(code)
        if err:
            problems.append(err)
        bad = sorted({m for m in mods if not _py_allowed(m, own, framework)})
        if bad:
            problems.append("imports modules outside the repo and its test framework: " + ", ".join(bad[:5]))
    elif lang in ("typescript", "javascript", "tsx"):
        bad = sorted({m for m in JS_IMPORT.findall(code) if not _js_allowed(m, own, framework)})
        if bad:
            problems.append("imports modules outside the repo and its test framework: " + ", ".join(bad[:5]))
    elif lang == "go":
        bad = sorted({m for m in _go_imports(code)
                      if m not in GO_STDLIB and not any(m == o or m.startswith(o + "/") for o in own)})
        if bad:
            problems.append("imports packages outside the repo and the standard basics: " + ", ".join(bad[:5]))
    else:
        problems.append(f"no import check for language {language!r}")
    if symbol and not re.search(rf"\b{re.escape(symbol.split('.')[-1])}\b", code):
        problems.append(f"doesn't call `{symbol}`")
    return list(dict.fromkeys(problems))
