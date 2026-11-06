"""Index a commit's files into symbols and references.

Parsing runs in worker processes. A file that takes longer than PARSE_SECONDS, or crashes
a native parser, costs only that worker: the pool is replaced and the file is recorded as
unparsed.
"""

from __future__ import annotations

import multiprocessing as mp
from dataclasses import dataclass, field

from ..gitio import MAX_FILE_BYTES, Git, decode, is_binary
from ..globs import match
from . import languages as L
from .extract import FileResult, extract, grammar_available

PARSE_SECONDS = 2.0
INLINE_BELOW = 40          # small batches parse in-process; the pool's startup cost isn't worth it


@dataclass
class IndexResult:
    files: dict[str, FileResult] = field(default_factory=dict)
    texts: dict[str, str] = field(default_factory=dict)       # every readable text file, for text search
    skipped: dict[str, str] = field(default_factory=dict)     # path -> reason
    text_only: set[str] = field(default_factory=set)          # code files indexed as text only
    partial: bool = False


def _work(args):
    path, data, lang, repo, test_globs, entry_globs = args
    return extract(path, data, lang, repo, test_globs, entry_globs)


def parse_many(items: list[tuple], workers: int | None = None) -> dict[str, FileResult]:
    """items: (path, data, lang, repo, test_globs, entry_globs)."""
    out: dict[str, FileResult] = {}
    if workers == 0 or (workers is None and len(items) < INLINE_BELOW):
        for it in items:
            out[it[0]] = _work(it)
        return out
    ctx = mp.get_context("spawn")
    n = workers or max(1, min(4, mp.cpu_count()))
    pending = list(items)
    while pending:
        pool = ctx.Pool(n)
        jobs = [(it, pool.apply_async(_work, (it,))) for it in pending]
        pending = []
        broken = False
        for i, (it, job) in enumerate(jobs):
            if broken:
                pending.append(it)
                continue
            try:
                out[it[0]] = job.get(timeout=PARSE_SECONDS + (5 if i == 0 else 0))
            except mp.TimeoutError:
                out[it[0]] = FileResult(path=it[0], lang=it[2], error=f"parse took longer than {PARSE_SECONDS:.0f}s")
                broken = True   # the worker may be stuck or dead; replace the pool
        pool.terminate()
        pool.join()
    return out


def index_commit(git: Git, sha: str, repo: str, ignore: list[str], test_globs: list[str],
                 entry_globs: list[str], max_files: int = 20_000, only: set[str] | None = None,
                 workers: int | None = None) -> IndexResult:
    res = IndexResult()
    items = []
    tree = git.tree(sha)
    paths = sorted(tree)
    if only is not None:
        paths = [p for p in paths if p in only]
        res.partial = True
    elif len(paths) > max_files:
        res.partial = True
        paths = paths[:max_files]
    for path in paths:
        if match(path, ignore):
            continue
        data = git.blob(tree[path].blob)
        if len(data) > MAX_FILE_BYTES:
            res.skipped[path] = "over 1 MB"
            continue
        if is_binary(data):
            res.skipped[path] = "binary"
            continue
        res.texts[path] = decode(data)
        lang = L.language_for(path, data[:200])
        if lang is None:
            continue
        if not grammar_available(lang):
            res.text_only.add(path)
            continue
        items.append((path, data, lang, repo, test_globs, entry_globs))
    res.files = parse_many(items, workers)
    for path, fr in res.files.items():
        if fr.error and not fr.syms:
            res.text_only.add(path)
    return res
