"""Per-language knowledge, kept as data. Adding a language is a line in these tables."""

from __future__ import annotations

from pathlib import PurePosixPath

EXTENSIONS = {
    ".py": "python", ".pyi": "python",
    ".js": "javascript", ".mjs": "javascript", ".cjs": "javascript", ".jsx": "javascript",
    ".ts": "typescript", ".mts": "typescript", ".cts": "typescript", ".tsx": "tsx",
    ".go": "go", ".java": "java", ".kt": "kotlin", ".kts": "kotlin",
    ".rb": "ruby", ".rs": "rust", ".cs": "csharp", ".php": "php",
    ".c": "c", ".h": "c", ".cc": "cpp", ".cpp": "cpp", ".hpp": "cpp", ".swift": "swift", ".scala": "scala",
}
SHEBANGS = {"python": "python", "node": "javascript", "ruby": "ruby"}

# Languages whose bundled tags.scm only covers what's specific to them and relies on a base
# language's query for the rest (TypeScript upstream "inherits" JavaScript's tags).
TAG_EXTENDS = {"typescript": ["javascript"], "tsx": ["javascript"]}

# Grammars prefetched at install time. Others are indexed as text only unless added here.
PREFETCH = ["python", "javascript", "typescript", "tsx", "go", "java", "kotlin", "ruby", "rust", "csharp"]

# Child fields that hold a definition's body, tried in order. If none match, the indexer looks
# one level into a `value` (for `const f = () => ...`) and finally treats everything after the
# first line of the definition as the body.
BODY_FIELDS = ["body", "block", "consequence", "value"]

# Node types that wrap a definition together with its decorators or annotations.
DECORATED_WRAPPERS = {"decorated_definition"}

# A type checker or compiler would catch call-site breaks in these languages.
CI_CATCHABLE = {"typescript", "tsx", "go", "java", "kotlin", "rust", "csharp", "swift", "scala", "c", "cpp"}

# Lines that look like imports, used as the language-agnostic import proxy during resolution.
IMPORT_PREFIXES = ("import ", "from ", "export ", "use ", "require", "#include", "using ", "package ")

CAPTURE_KINDS = {
    "definition.function": "function", "definition.method": "method", "definition.class": "class",
    "definition.interface": "interface", "definition.module": "module", "definition.constant": "constant",
    "definition.type": "type", "definition.macro": "function", "definition.enum": "class",
    "reference.call": "call", "reference.class": "call", "reference.send": "call",
    "reference.type": "type", "reference.implementation": "inherit", "reference.module": "import",
}


def language_for(path: str, head: bytes = b"") -> str | None:
    lang = EXTENSIONS.get(PurePosixPath(path).suffix.lower())
    if lang:
        return lang
    if head.startswith(b"#!"):
        first = head.split(b"\n", 1)[0].decode("utf-8", "replace")
        for key, value in SHEBANGS.items():
            if key in first:
                return value
    return None


def module_keys(path: str) -> list[str]:
    """Ways other files might name this file in an import line."""
    p = PurePosixPath(path)
    stem_path = str(p.with_suffix(""))
    keys = {stem_path, stem_path.replace("/", "."), p.stem}
    if p.stem in ("index", "__init__", "mod"):
        keys.add(p.parent.name)
        keys.add(str(p.parent).replace("/", "."))
    return [k for k in keys if k and k != "."]
