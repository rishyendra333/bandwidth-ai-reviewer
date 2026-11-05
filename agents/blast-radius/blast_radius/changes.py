"""Compare base and head versions of changed files and classify each changed symbol."""

from __future__ import annotations

import difflib
from dataclasses import dataclass, field

from .context import ReviewContext
from .gitio import MAX_FILE_BYTES, Git, decode, is_binary
from .globs import match
from .graph import languages as L
from .graph.extract import FileResult, grammar_available
from .graph.indexer import parse_many
from .models import ChangedSymbol, Sym

SIMILAR = 0.8


@dataclass
class ChangeSet:
    symbols: list[ChangedSymbol] = field(default_factory=list)
    added: list[ChangedSymbol] = field(default_factory=list)
    contract_files: list[str] = field(default_factory=list)
    unparsed: list[str] = field(default_factory=list)        # changed code files that failed to parse
    other_files: list[str] = field(default_factory=list)     # changed non-code, non-contract files
    skipped: dict[str, str] = field(default_factory=dict)


def _similar(a: str, b: str) -> float:
    if not a and not b:
        return 1.0
    return difflib.SequenceMatcher(None, a, b, autojunk=False).ratio()


def _lines(text: str, start: int, end: int) -> list[str]:
    return text.splitlines()[start - 1:end]


def _body_diff(old_text: str, old: Sym | None, new_text: str, new: Sym | None) -> str:
    a = _lines(old_text, old.header_start_line, old.end_line) if old else []
    b = _lines(new_text, new.header_start_line, new.end_line) if new else []
    diff = list(difflib.unified_diff(a, b, "before", "after", lineterm="", n=2))
    return "\n".join(diff[:120])


def detect_changes(git: Git, ctx: ReviewContext, repo: str, ignore: list[str], test_globs: list[str],
                   contract_globs: list[str], head_results: dict[str, FileResult] | None = None) -> ChangeSet:
    cs = ChangeSet()
    items, plan = [], []
    for path, fd in sorted(ctx.files.items()):
        if match(path, ignore):
            continue
        if match(path, contract_globs):
            cs.contract_files.append(path)
            continue
        old_path = fd.old_path if fd.status in ("M", "R", "D") else None
        new_path = path if fd.status != "D" else None
        old_data = git.read(ctx.merge_base, old_path) if old_path else None
        new_data = git.read(ctx.head, new_path) if new_path else None
        sample = new_data or old_data or b""
        if len(sample) > MAX_FILE_BYTES or is_binary(sample):
            cs.skipped[path] = "binary or over 1 MB"
            continue
        old_lang = L.language_for(old_path, (old_data or b"")[:200]) if old_path else None
        new_lang = L.language_for(new_path, (new_data or b"")[:200]) if new_path else None
        lang = new_lang or old_lang
        if lang is None or not grammar_available(lang):
            cs.other_files.append(path)
            continue
        if old_lang and new_lang and old_lang != new_lang:   # language changed: deleted + added
            old_data = None
            old_path = None
        plan.append((path, old_path, new_path, lang, old_data, new_data))
        if old_data is not None:
            items.append((f"base::{old_path}", old_data, lang, repo, test_globs, []))
        if new_data is not None and not (head_results and new_path in head_results):
            items.append((f"head::{new_path}", new_data, lang, repo, test_globs, []))

    parsed = parse_many(items)
    removed_all: list[tuple[Sym, str, str, str]] = []   # (sym, old_text, path, lang)
    added_all: list[tuple[Sym, str, str, str]] = []

    for path, old_path, new_path, lang, old_data, new_data in plan:
        old_res = parsed.get(f"base::{old_path}") if old_path else None
        new_res = (head_results or {}).get(new_path) if new_path else None
        if new_path and new_res is None:
            new_res = parsed.get(f"head::{new_path}")
        if (old_res and old_res.error) or (new_res and new_res.error):
            cs.unparsed.append(path)
            continue
        old_text = decode(old_data) if old_data is not None else ""
        new_text = decode(new_data) if new_data is not None else ""
        old_syms = {(s.qualname, s.kind): s for s in (old_res.syms if old_res else []) if s.kind != "module"}
        new_syms = {(s.qualname, s.kind): s for s in (new_res.syms if new_res else []) if s.kind != "module"}
        # `function` vs `method` can flip when nesting changes; match on qualname as a fallback
        for key in list(old_syms):
            if key not in new_syms:
                alt = next((k for k in new_syms if k[0] == key[0] and k not in old_syms), None)
                if alt:
                    new_syms[key] = new_syms.pop(alt)

        for key, new in new_syms.items():
            old = old_syms.get(key)
            if old is None:
                added_all.append((new, new_text, path, lang))
                continue
            classes = set()
            if old.header_hash != new.header_hash:
                classes.add("signature")
            if old.body_hash != new.body_hash:
                classes.add("behavior")
            if old.exported != new.exported:
                classes.add("export")
            if not classes:
                continue
            cs.symbols.append(ChangedSymbol(
                qualname=new.qualname, name=new.name, kind=new.kind, file=path, old_file=old_path, lang=lang,
                classes=classes, head_id=new.id, head_line=new.start_line, base_line=old.start_line,
                old_header=old.header_text, new_header=new.header_text,
                body_diff=_body_diff(old_text, old, new_text, new),
                anchor_line=ctx.anchor_in_range(path, new.header_start_line, new.end_line),
                new_params=new.params, old_params=old.params,
            ))
        for key, old in old_syms.items():
            if key not in new_syms:
                removed_all.append((old, old_text, path, lang))

    # Renames (same file) and moves (other file): a removed symbol whose body reappears.
    used_added: set[str] = set()
    for old, old_text, path, lang in removed_all:
        match_new, cls = None, "removed"
        best = SIMILAR
        for new, new_text, npath, _ in added_all:
            if new.id in used_added or new.kind != old.kind:
                continue
            same_file = npath == path
            if not same_file and new.qualname != old.qualname:
                continue
            score = _similar(old.body_text, new.body_text)
            if score >= best:
                best, match_new = score, (new, new_text, npath)
                cls = "renamed" if same_file else "moved"
        if match_new:
            new, new_text, npath = match_new
            used_added.add(new.id)
            cs.symbols.append(ChangedSymbol(
                qualname=new.qualname, name=new.name, kind=new.kind, file=npath, old_file=path, lang=lang,
                classes={cls}, head_id=new.id, old_name=old.name, head_line=new.start_line,
                base_line=old.start_line, old_header=old.header_text, new_header=new.header_text,
                body_diff=_body_diff(old_text, old, new_text, new),
                anchor_line=ctx.anchor_in_range(npath, new.header_start_line, new.end_line),
                new_params=new.params, old_params=old.params,
            ))
        else:
            cs.symbols.append(ChangedSymbol(
                qualname=old.qualname, name=old.name, kind=old.kind, file=path, old_file=path, lang=lang,
                classes={"removed"}, head_id=None, old_name=old.name, base_line=old.start_line,
                old_header=old.header_text, body_diff=_body_diff(old_text, old, "", None),
                anchor_line=ctx.anchor_for_base_line(path, old.start_line), old_params=old.params,
            ))
    for new, _new_text, npath, lang in added_all:
        if new.id not in used_added:
            cs.added.append(ChangedSymbol(
                qualname=new.qualname, name=new.name, kind=new.kind, file=npath, old_file=None, lang=lang,
                classes={"added"}, head_id=new.id, head_line=new.start_line, new_header=new.header_text,
            ))
    return cs
