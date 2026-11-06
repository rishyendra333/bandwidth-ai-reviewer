"""Build a Graph for one commit: index → store → resolve."""

from __future__ import annotations

from pathlib import Path

from ... import __version__
from ..gitio import Git
from .indexer import IndexResult, index_commit
from .resolve import resolve
from .store import SCHEMA_VERSION, Graph


def build_graph(git: Git, sha: str, repo: str, ignore: list[str], test_globs: list[str],
                entry_globs: list[str], out: str | Path = ":memory:", only: set[str] | None = None,
                workers: int | None = None) -> tuple[Graph, IndexResult]:
    from importlib.metadata import version

    idx = index_commit(git, sha, repo, ignore, test_globs, entry_globs, only=only, workers=workers)
    graph = Graph(out)
    graph.set_meta(schema_version=SCHEMA_VERSION, repo=repo, commit_sha=sha, indexer_version=__version__,
                   grammar_pack_version=version("tree-sitter-language-pack"), partial=str(idx.partial))
    for path, fr in sorted(idx.files.items()):
        graph.add_file(path, fr.lang, fr.parsed, fr.error, fr.import_lines)
        graph.add_symbols(fr.syms)
        graph.add_refs(fr.refs)
    for path in sorted(idx.text_only - set(idx.files)):
        graph.add_file(path, None, False, "grammar not available", [])
    graph.commit()
    resolve(graph)
    return graph, idx
