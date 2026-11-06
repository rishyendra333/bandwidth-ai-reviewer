"""Turn one file into definitions (Sym) and references (Ref) using tree-sitter tags queries.

Language-agnostic: the only per-language inputs are the grammar, its tags.scm (plus any
query it extends), optional queries/<lang>/extra.scm, and the tables in languages.py.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from pathlib import Path

from ..symbols import Ref, Sym
from . import languages as L
from .params import ADAPTERS

MATCH_LIMIT = 20_000
QUERY_DIR = Path(__file__).parent / "queries"
ROUTE_RE = re.compile(r"@\s*[\w.]*\b(route|get|post|put|patch|delete|api_view|app\.\w+)\s*\(", re.I)
WS_RE = re.compile(r"\s+")

_LANG_CACHE: dict[str, tuple] = {}


class GrammarUnavailable(Exception):
    pass


@dataclass
class FileResult:
    path: str
    lang: str | None
    syms: list[Sym] = field(default_factory=list)
    refs: list[Ref] = field(default_factory=list)
    import_lines: list[str] = field(default_factory=list)
    parsed: bool = False
    error: str | None = None


def grammar_available(lang: str) -> bool:
    import tree_sitter_language_pack as pack
    try:
        return lang in pack.downloaded_languages()
    except Exception:
        return False


def _load(lang: str, allow_download: bool):
    if lang in _LANG_CACHE:
        return _LANG_CACHE[lang]
    import tree_sitter as ts
    import tree_sitter_language_pack as pack
    if not allow_download and not grammar_available(lang):
        raise GrammarUnavailable(lang)
    language = pack.get_language(lang)
    parts = []
    for name in [lang, *L.TAG_EXTENDS.get(lang, [])]:
        q = pack.get_tags_query(name)
        if q:
            parts.append(q)
    extra = QUERY_DIR / lang / "extra.scm"
    if extra.exists():
        parts.append(extra.read_text())
    query = ts.Query(language, "\n".join(parts)) if parts else None
    _LANG_CACHE[lang] = (language, query)
    return _LANG_CACHE[lang]


def _text(src: bytes, start: int, end: int) -> str:
    return src[start:end].decode("utf-8", "replace")


def _comment_ranges(node) -> list[tuple[int, int]]:
    out, stack = [], [node]
    while stack:
        n = stack.pop()
        if "comment" in n.type:
            out.append((n.start_byte, n.end_byte))
        else:
            stack.extend(n.children)
    return out


def _normalize(src: bytes, start: int, end: int, cut: list[tuple[int, int]]) -> str:
    pieces, pos = [], start
    for a, b in sorted(cut):
        if b <= start or a >= end:
            continue
        a, b = max(a, start), min(b, end)
        if a > pos:
            pieces.append(src[pos:a])
        pos = max(pos, b)
    if pos < end:
        pieces.append(src[pos:end])
    return WS_RE.sub(" ", b"".join(pieces).decode("utf-8", "replace")).strip()


def _hash(s: str) -> str:
    return hashlib.sha1(s.encode()).hexdigest()[:16]


def _find_body(node):
    for name in L.BODY_FIELDS:
        child = node.child_by_field_name(name)
        if child is None:
            continue
        if name == "value":
            inner = child.child_by_field_name("body")
            if inner is not None:
                return inner
            continue
        return child
    # e.g. `const f = () => ...` captured on the declaration: look one level down
    for child in node.named_children:
        if child.type in ("variable_declarator", "lexical_declaration"):
            found = _find_body(child)
            if found is not None:
                return found
    return None


def _receiver(name_node, src: bytes) -> str | None:
    parent = name_node.parent
    if parent is None:
        return None
    for fname in ("object", "operand", "receiver", "scope"):
        obj = parent.child_by_field_name(fname)
        if obj is not None and obj.id != name_node.id:
            return _text(src, obj.start_byte, obj.end_byte)[:60]
    return None


def _exported(lang: str, name: str, node) -> bool:
    if lang == "python":
        return not name.startswith("_")
    if lang == "go":
        return name[:1].isupper()
    if lang in ("javascript", "typescript", "tsx"):
        n = node
        while n is not None:
            if n.type == "export_statement":
                return True
            n = n.parent
        return False
    return True


def parse_bytes(lang: str, data: bytes, allow_download: bool = False):
    """Parse `data`. Returns (tree, query) or raises GrammarUnavailable.

    Time limits are enforced by the indexer's worker pool, which kills a worker that
    takes too long (tree-sitter 0.26's progress_callback crashes with these grammars).
    """
    import tree_sitter as ts
    language, query = _load(lang, allow_download)
    return ts.Parser(language).parse(data), query


def extract(path: str, data: bytes, lang: str, repo: str, test_globs: list[str] | None = None,
            entry_globs: list[str] | None = None, allow_download: bool = False) -> FileResult:
    from ..globs import match

    res = FileResult(path=path, lang=lang)
    text = data.decode("utf-8", "replace")
    res.import_lines = [ln.strip() for ln in text.splitlines() if ln.strip().startswith(L.IMPORT_PREFIXES)]
    try:
        tree, query = parse_bytes(lang, data, allow_download)
    except GrammarUnavailable:
        res.error = "grammar not available"
        return res
    res.parsed = not tree.root_node.has_error
    if tree.root_node.has_error:
        res.error = "syntax error"
    if query is None:
        return res

    import tree_sitter as ts
    cursor = ts.QueryCursor(query, match_limit=MATCH_LIMIT)
    defs: list[tuple] = []     # (node, name, kind)
    refs: list[tuple] = []     # (node, name_node, kind)
    for _pattern, caps in cursor.matches(tree.root_node):
        names = caps.get("name", [])
        for cap, nodes in caps.items():
            kind = L.CAPTURE_KINDS.get(cap)
            if kind is None or not names:
                continue
            node, name_node = nodes[0], names[0]
            if cap.startswith("definition."):
                defs.append((node, _text(data, name_node.start_byte, name_node.end_byte), kind))
            else:
                refs.append((node, name_node, kind))

    is_test_file = bool(test_globs) and match(path, test_globs)
    is_entry_file = bool(entry_globs) and match(path, entry_globs)
    module_id = f"{repo}:{path}:<module>"
    res.syms.append(Sym(
        id=module_id, name="<module>", qualname="<module>", kind="module", file=path, lang=lang,
        start_line=1, end_line=text.count("\n") + 1, header_start_line=1, header_hash="", body_hash="",
        header_text="", body_text="", exported=False, is_test=is_test_file, is_entry=True,
    ))

    # Deduplicate definitions captured by more than one pattern, outermost first.
    seen, uniq = set(), []
    for node, name, kind in sorted(defs, key=lambda d: (d[0].start_byte, -d[0].end_byte)):
        if node.id in seen:
            continue
        seen.add(node.id)
        uniq.append((node, name, kind))
    by_id = {node.id: (node, name, kind) for node, name, kind in uniq}
    comments = _comment_ranges(tree.root_node)
    def_ranges = [(n.start_byte, n.end_byte) for n, _, _ in uniq]
    adapter = ADAPTERS.get(lang)

    qual: dict[int, str] = {}
    kinds: dict[int, str] = {}
    sym_for_node: dict[int, str] = {}
    counts: dict[str, int] = {}
    for node, name, kind in uniq:
        parent = node.parent
        parent_def = None
        while parent is not None:
            if parent.id in by_id:
                parent_def = parent.id
                break
            parent = parent.parent
        if parent_def is not None and kinds.get(parent_def) in ("class", "interface") and kind == "function":
            kind = "method"
        q = f"{qual[parent_def]}.{name}" if parent_def is not None else name
        qual[node.id], kinds[node.id] = q, kind
        counts[q] = counts.get(q, 0) + 1

    for node, name, _ in uniq:
        q, kind = qual[node.id], kinds[node.id]
        header_start = node.start_byte
        if node.parent is not None and node.parent.type in L.DECORATED_WRAPPERS:
            header_start = node.parent.start_byte
        body = _find_body(node)
        if body is not None and body.start_byte >= node.start_byte:
            body_start, body_end = body.start_byte, body.end_byte
        else:
            nl = data.find(b"\n", node.start_byte, node.end_byte)
            body_start = nl + 1 if nl != -1 else node.end_byte
            body_end = node.end_byte
        nested = [(a, b) for a, b in def_ranges if a > node.start_byte and b <= node.end_byte
                  and (a, b) != (node.start_byte, node.end_byte)]
        header = _normalize(data, header_start, body_start, comments)
        body_norm = _normalize(data, body_start, body_end, comments + nested)
        sym_id = f"{repo}:{path}:{q}"
        if counts[q] > 1:
            sym_id += f"@{node.start_byte}"
        header_raw = _text(data, header_start, body_start).rstrip()
        params = None
        if adapter is not None and kind in ("function", "method"):
            params = adapter[0](node, data, kind == "method")
        sym = Sym(
            id=sym_id, name=name, qualname=q, kind=kind, file=path, lang=lang,
            start_line=node.start_point[0] + 1, end_line=node.end_point[0] + 1,
            header_start_line=data.count(b"\n", 0, header_start) + 1,
            header_hash=_hash(header), body_hash=_hash(body_norm),
            header_text=header_raw[:400], body_text=body_norm,
            exported=_exported(lang, name, node), is_test=is_test_file or name.startswith("test"),
            is_entry=bool(ROUTE_RE.search(header_raw)) or name == "main" or (is_entry_file and "." not in q),
            params=params,
        )
        sym_for_node[node.id] = sym_id
        res.syms.append(sym)

    for node, name_node, kind in refs:
        parent, src_id = node, module_id
        while parent is not None:
            if parent.id in sym_for_node and parent.id != node.id:
                src_id = sym_for_node[parent.id]
                break
            parent = parent.parent
        args = None
        if adapter is not None and kind == "call":
            args = adapter[1](node, data)
        res.refs.append(Ref(
            src=src_id, name=_text(data, name_node.start_byte, name_node.end_byte), kind=kind, file=path,
            line=name_node.start_point[0] + 1, col=name_node.start_point[1],
            receiver=_receiver(name_node, data), args=args,
        ))
    return res
