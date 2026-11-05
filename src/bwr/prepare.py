"""Prepare: diff, changed symbols, config and limits for one review (spec 4.3 step 4).

Runs the same way locally (`bwr review`) and in the Prepare Lambda. It reads only git objects.
"""

from __future__ import annotations

import uuid
from pathlib import Path

from .bundle import Bundle
from .config import load_repo_config
from .models import ChangedSymbol, FileDiff, Hunk, Limits, ReviewContext

MAX_FILES = 150
MAX_CHANGED_LINES = 5000
STATUS = {"A": "added", "M": "modified", "D": "removed", "R": "renamed"}


def language_of(path: str) -> str | None:
    from blast_radius.graph.languages import language_for
    try:
        return language_for(path, b"")
    except Exception:   # noqa: BLE001
        return None


def build_diff(bundle: Bundle) -> tuple[dict[str, FileDiff], Limits]:
    """FileDiffs with RIGHT-side commentable lines, capped at the largest 150 files / 5,000 changed lines."""
    br = bundle.br_context()
    limits = Limits()
    files: dict[str, FileDiff] = {}
    size: dict[str, int] = {}
    for path, fd in br.files.items():
        size[path] = len(fd.added) + len(fd.removed_base)
        has_patch = bool(fd.hunks)
        data_side = "base" if fd.status == "D" else "head"
        binary = has_patch is False and bundle.read(path, data_side) is None and bundle.exists(path, data_side)
        files[path] = FileDiff(
            path=path, old_path=fd.old_path, status=STATUS.get(fd.status, "modified"), patch=fd.patch,
            hunks=[Hunk(source_start=h.source_start, source_len=h.source_len, target_start=h.target_start,
                        target_len=h.target_len, lines=list(h.target_lines)) for h in fd.hunks],
            added=sorted(fd.added), valid=sorted(fd.valid), has_patch=has_patch or fd.status == "D",
            language=language_of(path), binary=binary)
        if not has_patch and fd.status != "D":
            limits.summary_only_files.append(path)
    ranked = sorted(files, key=lambda p: -size[p])
    kept, total = [], 0
    for p in ranked:
        if len(kept) >= MAX_FILES or (kept and total + size[p] > MAX_CHANGED_LINES):
            limits.skipped_files.append(p)
            continue
        kept.append(p)
        total += size[p]
    if limits.skipped_files:
        limits.notes.append(f"This PR is large: the {len(kept)} largest files were reviewed; "
                            f"{len(limits.skipped_files)} more are listed in the summary.")
        for p in limits.skipped_files:
            files[p].has_patch = False
    return files, limits


def changed_symbols(bundle: Bundle) -> list[ChangedSymbol]:
    """Functions, methods and types whose signature or body changed (tree-sitter, base vs head)."""
    from blast_radius.changes import detect_changes
    from blast_radius.config import Config
    cfg = Config()
    try:
        cs = detect_changes(bundle.git, bundle.br_context(), bundle.ctx.repo, cfg.all_ignores, cfg.test_globs,
                            cfg.br.contract_globs)
    except Exception as e:   # noqa: BLE001 - symbol detection is best effort; agents fall back to the diff
        bundle.ctx.limits.notes.append(f"Changed-symbol detection failed ({type(e).__name__}); agents used the diff.")
        return []
    out = []
    for s in cs.symbols + cs.added:
        out.append(ChangedSymbol(
            name=s.name, qualname=s.qualname, kind=s.kind, file=s.file, language=s.lang,
            changes=sorted(s.classes) if s.classes else ["added"], start_line=s.head_line,
            end_line=None, old_text=s.old_header, new_text=s.new_header or ""))
    return out


def prepare(repo_path: str | Path, base: str, head: str, merge_base: str | None = None, repo: str = "local/repo",
            pr: int | None = None, title: str = "", body: str = "", author: str | None = None,
            config_path: str | None = None, run_id: str | None = None, known_agents: set[str] | None = None,
            html_url: str | None = None) -> Bundle:
    from blast_radius.gitio import Git
    git = Git(repo_path)
    base_sha, head_sha = git.resolve(base), git.resolve(head)
    mb = git.resolve(merge_base) if merge_base else git.merge_base(base_sha, head_sha)
    git.close()
    ctx = ReviewContext(run_id=run_id or f"r-{uuid.uuid4().hex[:8]}", repo=repo, pr=pr, base=base_sha,
                        head=head_sha, merge_base=mb, title=title, body=body, author=author, html_url=html_url)
    bundle = Bundle(repo_path, ctx)
    ctx.diff, limits = build_diff(bundle)
    ctx.limits = limits
    ctx.changed_symbols = changed_symbols(bundle)
    ctx.config = load_repo_config(bundle, known_agents or set(), config_path)
    return bundle
