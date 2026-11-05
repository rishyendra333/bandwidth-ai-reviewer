"""Stage 10 payload lint for suggestions and generated code (spec section 8).

A ```suggestion``` replaces the commented lines when someone clicks "Commit suggestion", so it must be exact and
harmless: a size cap; it covers only the commented lines; no URLs; no new imports; no exec/eval/subprocess or
shell calls; no encoded blobs; no secrets. Failures become a plain "Possible fix" (if they're only too big or
not exact) or are dropped.
"""

from __future__ import annotations

import re

from ..sdk.masking import find_secrets

MAX_LINES = 30
MAX_CHARS = 2_000
URL = re.compile(r"\b(?:https?|ftp|file)://", re.I)
IMPORT = re.compile(r"^\s*(?:import\s+\S|from\s+\S+\s+import\s|const\s+\w+\s*=\s*require\(|.*\brequire\(\s*['\"]|"
                    r"use\s+[A-Za-z_]|#include\b|using\s+[A-Z])")
DANGER = re.compile(r"\b(?:exec|eval|compile|__import__|os\.system|os\.popen|subprocess|child_process|execSync|"
                    r"spawnSync|Runtime\.getRuntime|ProcessBuilder|pickle\.loads|marshal\.loads|socket|"
                    r"curl|wget|powershell|bash\s+-c|sh\s+-c|new\s+Function)\b")
BLOB = re.compile(r"[A-Za-z0-9+/=_-]{80,}")


def lint_code(code: str, original: str = "", allow_imports: bool = False) -> list[str]:
    """Problems with a code payload. `original` is the code it replaces (imports already there are fine)."""
    problems = []
    lines = code.splitlines()
    if len(lines) > MAX_LINES or len(code) > MAX_CHARS:
        problems.append("too_large")
    if URL.search(code):
        problems.append("url")
    orig_imports = {ln.strip() for ln in original.splitlines() if IMPORT.match(ln)}
    if not allow_imports and any(IMPORT.match(ln) and ln.strip() not in orig_imports for ln in lines):
        problems.append("new_import")
    if DANGER.search(code) and not DANGER.search(original):
        problems.append("dangerous_call")
    if BLOB.search(code) and not BLOB.search(original):
        problems.append("encoded_blob")
    if find_secrets(code):
        problems.append("secret")
    return problems


SOFT = {"too_large"}   # still OK as a plain "Possible fix" snippet


def lint_suggestion(suggestion: str, original: str) -> tuple[str, list[str]]:
    """'ok' | 'possible_fix' | 'reject', with the problems found."""
    problems = lint_code(suggestion, original)
    if not problems:
        return "ok", []
    if set(problems) <= SOFT:
        return "possible_fix", problems
    return "reject", problems
