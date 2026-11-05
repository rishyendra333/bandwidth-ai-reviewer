"""Which test framework a repo uses, where a new test would go, and which import roots belong to the repo.

Detected from the files at the head commit only (test files' imports, package.json, go.mod)."""

from __future__ import annotations

import json
import posixpath
import re

from bwr.agent import is_test_path

PY_UNITTEST = re.compile(r"^\s*class\s+\w+\(\s*(?:unittest\.)?TestCase\s*\)", re.M)
PY_PYTEST = re.compile(r"^\s*import\s+pytest|^from\s+pytest\b|^def\s+test_\w+\s*\(", re.M)
JS_LANGS = {"typescript", "javascript", "tsx"}


def family(language: str | None, path: str = "") -> str | None:
    lang = (language or "").lower()
    ext = path.rsplit(".", 1)[-1].lower() if "." in path else ""
    if lang == "python" or ext == "py":
        return "python"
    if lang in JS_LANGS or ext in {"ts", "tsx", "js", "jsx", "mjs", "cjs"}:
        return "typescript" if ext in {"ts", "tsx"} or lang in {"typescript", "tsx"} else "javascript"
    if lang == "go" or ext == "go":
        return "go"
    return None


def _ext_family(path: str) -> str | None:
    return family(None, path)


def detect_framework(bundle, language: str | None, path: str = "") -> str | None:
    """pytest | unittest | vitest | jest | go test, or None for languages without a generator."""
    fam = family(language, path)
    files = bundle.files("head")
    tests = [f for f in files if is_test_path(f)]
    if fam == "python":
        uni = pyt = 0
        for f in tests:
            if not f.endswith(".py"):
                continue
            t = bundle.read(f) or ""
            uni += bool(PY_UNITTEST.search(t))
            pyt += bool(PY_PYTEST.search(t))
        return "unittest" if uni and not pyt else "pytest"
    if fam in ("typescript", "javascript"):
        for f in tests:
            if _ext_family(f) in ("typescript", "javascript"):
                t = bundle.read(f) or ""
                if re.search(r"""from\s+['"]vitest['"]""", t):
                    return "vitest"
                if re.search(r"""from\s+['"]@jest/globals['"]|\bjest\.\w+\(""", t):
                    return "jest"
        pkg = bundle.read("package.json") or ""
        try:
            data = json.loads(pkg) if pkg else {}
        except json.JSONDecodeError:
            data = {}
        deps = {**(data.get("devDependencies") or {}), **(data.get("dependencies") or {})}
        if "vitest" in deps:
            return "vitest"
        return "jest"
    if fam == "go":
        return "go test"
    return None


def own_modules(bundle, language: str | None, path: str = "") -> set[str]:
    """Import roots that belong to this repo: Python top-level packages and modules, the package.json name, the
    Go module path."""
    fam = family(language, path)
    files = bundle.files("head")
    out: set[str] = set()
    if fam == "python":
        for f in files:
            if not f.endswith(".py"):
                continue
            parts = f.split("/")
            if parts[0] in ("src", "lib") and len(parts) > 1:
                parts = parts[1:]
            out.add(parts[0][:-3] if len(parts) == 1 else parts[0])
        out.discard("conftest")
        out.discard("setup")
    elif fam in ("typescript", "javascript"):
        try:
            name = json.loads(bundle.read("package.json") or "{}").get("name")
        except (json.JSONDecodeError, AttributeError):
            name = None
        if isinstance(name, str) and name:
            out.add(name)
    elif fam == "go":
        m = re.search(r"^module\s+(\S+)", bundle.read("go.mod") or "", re.M)
        if m:
            out.add(m.group(1))
    return out


def python_module(path: str) -> str:
    p = path[:-3] if path.endswith(".py") else path
    parts = p.split("/")
    if parts[0] in ("src", "lib") and len(parts) > 1:
        parts = parts[1:]
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def suggested_test_path(path: str, framework: str | None, existing: str | None = None) -> str:
    if existing:
        return existing
    d, name = posixpath.split(path)
    stem = name.rsplit(".", 1)[0]
    ext = name.rsplit(".", 1)[-1] if "." in name else ""
    if framework in ("pytest", "unittest"):
        return f"tests/test_{stem}.py"
    if framework == "go test":
        return posixpath.join(d, f"{stem}_test.go")
    if framework in ("vitest", "jest"):
        return posixpath.join(d, f"{stem}.test.{ext or 'ts'}")
    return posixpath.join(d, f"test_{name}")


def closest_test_file(bundle, path: str, reaching: list[str] | None = None) -> str | None:
    """The reaching test file seen most often, else the test file named after the module, else the test file
    sharing the longest folder prefix with the same language."""
    if reaching:
        counts: dict[str, int] = {}
        for f in reaching:
            counts[f] = counts.get(f, 0) + 1
        return sorted(counts, key=lambda f: (-counts[f], f))[0]
    fam = _ext_family(path)
    stem = posixpath.basename(path).rsplit(".", 1)[0].lower()
    tests = [f for f in bundle.files("head") if is_test_path(f) and _ext_family(f) == fam]
    if not tests:
        return None
    named = [f for f in tests if re.search(rf"(?:^|[/_.]){re.escape(stem)}(?:[_.]|$)",
                                           posixpath.basename(f).lower().rsplit(".", 1)[0])]
    pool = named or tests
    src_parts = path.split("/")[:-1]

    def shared(f: str) -> int:
        n = 0
        for a, b in zip(src_parts, f.split("/")[:-1], strict=False):
            if a != b:
                break
            n += 1
        return n
    return sorted(pool, key=lambda f: (-shared(f), len(f), f))[0]
