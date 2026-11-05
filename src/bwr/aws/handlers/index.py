"""Index λ (spec 6; in the VPC): build the code graph for the default branch's head from the raw bare repo and
store `graph.sqlite` in the knowledge bucket (`graphs/<repo>/<sha>.sqlite`); record the latest indexed SHA."""

from __future__ import annotations

import shutil
from pathlib import Path

from .. import s3 as s3u
from ..deps import Deps, get_deps


def handler(event, context=None, deps: Deps | None = None):
    from blast_radius.config import Config
    from blast_radius.gitio import Git
    from blast_radius.graph.build import build_graph

    deps = deps or get_deps()
    s = deps.settings
    repo, sha = event["repo"], event["sha"]
    work = Path(s.tmp_dir) / f"bwr-index-{sha[:12]}"
    s3u.wipe(work)
    try:
        s3u.untar(s3u.get_bytes(deps.s3, s.runs_bucket, event.get("raw_key") or s3u.raw_key(repo, sha)), work / "git")
        git = Git(work / "git")
        cfg = Config()
        out = work / "graph.sqlite"
        graph, idx = build_graph(git, sha, repo, cfg.all_ignores, cfg.test_globs, [], out=out, workers=0)
        try:
            graph.db.close()
        except Exception:   # noqa: BLE001
            pass
        git.close()
        key = s3u.graph_key(repo, sha)
        s3u.put_bytes(deps.s3, s.knowledge_bucket, key, out.read_bytes(), "application/vnd.sqlite3")
    finally:
        shutil.rmtree(work, ignore_errors=True)
    deps.store.set_index(repo, sha, key)
    deps.store.put_setup(repo, indexed_sha=sha)
    return {"repo": repo, "sha": sha, "graph_key": key, "files": len(getattr(idx, "files", {}) or {})}
