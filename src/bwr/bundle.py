"""The run bundle: the only view of the code an agent gets (spec 4.4, 5.1).

A bundle is a git object store holding the base, head and merge-base commits, plus `context.json`. Agents read
files only through `Bundle.read()` and the SDK tools, which go through git objects: nothing is checked out, so
checkout filters, hooks, LFS and symlinks in a PR never run (symlinks and submodules aren't readable at all).
Paths are normalized and must name a regular file in the commit, so `../` and absolute paths can't escape.

Locally (`bwr review`), the git store is the user's repo. In AWS, Fetch writes a bare repo with the three
commits and Prepare adds `context.json`; the agent Lambda downloads both through presigned URLs.
"""

from __future__ import annotations

import json
import posixpath
import shutil
import tempfile
import threading
from pathlib import Path
from typing import Literal

from .code.gitio import MAX_FILE_BYTES, Git, GitError, decode, is_binary
from .models import ReviewContext

Side = Literal["head", "base"]


class Bundle:
    def __init__(self, git_dir: str | Path, ctx: ReviewContext, work_dir: str | Path | None = None):
        self.git_dir = Path(git_dir)
        self._local = threading.local()
        self._gits: list[Git] = []
        self._lock = threading.RLock()
        self.ctx = ctx
        self._own_work = work_dir is None
        self.work_dir = Path(work_dir or tempfile.mkdtemp(prefix="bwr-"))
        self.work_dir.mkdir(parents=True, exist_ok=True)
        self._text: dict[tuple[str, str], str | None] = {}
        self._graph = None
        self._diff_ctx = None

    @property
    def git(self) -> Git:
        """A git reader for the calling thread (one `git cat-file --batch` process can't be shared)."""
        g = getattr(self._local, "git", None)
        if g is None:
            g = Git(self.git_dir)
            self._local.git = g
            with self._lock:
                self._gits.append(g)
        return g

    # ---------- files ----------

    def sha(self, side: Side) -> str:
        return self.ctx.head if side == "head" else self.ctx.merge_base

    @staticmethod
    def normalize(path: str) -> str | None:
        """Repo-relative POSIX path, or None if it points outside the repo."""
        if not path or "\0" in path:
            return None
        path = path.replace("\\", "/")
        if path.startswith("/"):
            return None
        p = posixpath.normpath(path)
        if p in (".", "", "..") or p.startswith("../"):
            return None
        return p

    def files(self, side: Side = "head") -> list[str]:
        try:
            return sorted(self.git.tree(self.sha(side)))
        except Exception:   # noqa: BLE001 - a missing commit reads as an empty tree
            return []

    def exists(self, path: str, side: Side = "head") -> bool:
        p = self.normalize(path)
        return bool(p) and p in self._tree(side)

    def _tree(self, side: Side) -> dict:
        try:
            return self.git.tree(self.sha(side))
        except Exception:   # noqa: BLE001
            return {}

    def read(self, path: str, side: Side = "head") -> str | None:
        """Text of a regular file at the head (or merge base), or None: missing, binary, over 1 MB, or outside."""
        p = self.normalize(path)
        if p is None:
            return None
        key = (side, p)
        if key not in self._text:
            entry = self._tree(side).get(p)
            text = None
            if entry is not None:
                try:
                    data = self.git.blob(entry.blob)
                except GitError:
                    data = b""
                if data and len(data) <= MAX_FILE_BYTES and not is_binary(data):
                    text = decode(data)
                elif not data:
                    text = ""
            self._text[key] = text
        return self._text[key]

    def lines(self, path: str, side: Side = "head") -> list[str]:
        text = self.read(path, side)
        return text.splitlines() if text is not None else []

    def line(self, path: str, line: int, side: Side = "head") -> str | None:
        ls = self.lines(path, side)
        return ls[line - 1] if 1 <= line <= len(ls) else None

    def texts(self, paths: list[str] | None = None, side: Side = "head") -> dict[str, str]:
        out = {}
        for p in paths if paths is not None else self.files(side):
            t = self.read(p, side)
            if t is not None:
                out[p] = t
        return out

    # ---------- shared knowledge ----------

    def diff_context(self):
        """The parsed diff (`bwr.code.diff.DiffContext`): hunks, added and commentable lines per file."""
        with self._lock:
            if self._diff_ctx is None:
                from .code.diff import build_diff_context
                c = self.ctx
                self._diff_ctx = build_diff_context(self.git, c.repo, c.base, c.head, c.merge_base, c.title,
                                                    c.body, c.pr)
            return self._diff_ctx

    def graph(self, ignore: list[str] | None = None, test_globs: list[str] | None = None,
              entry_globs: list[str] | None = None):
        """The code graph at the head commit (tree-sitter tags), built once per bundle. Returns (Graph, index)."""
        with self._lock:
            return self._build_graph(ignore, test_globs, entry_globs)

    def _build_graph(self, ignore, test_globs, entry_globs):
        if self._graph is None:
            from .code.defaults import DEFAULT_TEST_GLOBS, ignores
            from .code.graph.build import build_graph
            self._graph = build_graph(self.git, self.ctx.head, self.ctx.repo, ignore or ignores(self.ctx.config.ignore_paths),
                                      test_globs or DEFAULT_TEST_GLOBS, entry_globs or [], workers=0)
        return self._graph

    # ---------- persistence ----------

    def save(self, dest: str | Path) -> Path:
        dest = Path(dest)
        dest.mkdir(parents=True, exist_ok=True)
        (dest / "context.json").write_text(self.ctx.model_dump_json())
        return dest

    @classmethod
    def load(cls, root: str | Path, work_dir: str | Path | None = None) -> Bundle:
        """A bundle directory: `context.json` plus a git store in `git/` (bare repo) or the directory itself."""
        root = Path(root)
        ctx = ReviewContext.model_validate_json((root / "context.json").read_text())
        git_dir = root / "git" if (root / "git").exists() else root
        return cls(git_dir, ctx, work_dir)

    def close(self) -> None:
        if self._graph is not None:
            try:
                self._graph[0].db.close()
            except Exception:   # noqa: BLE001
                pass
        for g in self._gits:
            try:
                g.close()
            except Exception:   # noqa: BLE001
                pass
        if self._own_work:
            shutil.rmtree(self.work_dir, ignore_errors=True)

    def __enter__(self) -> Bundle:
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def dump(self) -> str:
        return json.dumps(self.ctx.model_dump(), indent=1)
