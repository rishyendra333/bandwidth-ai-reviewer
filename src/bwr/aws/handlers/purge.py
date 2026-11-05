"""Purge λ (spec 10): delete every S3 object version under the repo's prefixes and its DynamoDB items.

Invoked with {"repos": [...]} (uninstall / repos removed) or by the nightly schedule with no repos, which purges
the repos of installations marked deleted or not allowed."""

from __future__ import annotations

from .. import s3 as s3u
from ..deps import Deps, get_deps


def purge_repo(deps: Deps, repo: str) -> dict:
    s, store = deps.settings, deps.store
    n = 0
    for run_id in store.runs_of_repo(repo):
        n += s3u.delete_all_versions(deps.s3, s.runs_bucket, f"runs/{run_id}/")
        n += s3u.delete_all_versions(deps.s3, s.prompts_bucket, f"{run_id}/")
    n += s3u.delete_all_versions(deps.s3, s.runs_bucket, f"raw/{repo}/")
    n += s3u.delete_all_versions(deps.s3, s.runs_bucket, f"trees/{repo}/")
    for prefix in (f"graphs/{repo}/", f"profiles/{repo}/", f"conventions/{repo}/"):
        n += s3u.delete_all_versions(deps.s3, s.knowledge_bucket, prefix)
    items = store.purge_repo(repo)
    return {"repo": repo, "objects": n, "items": items}


def handler(event, context=None, deps: Deps | None = None):
    deps = deps or get_deps()
    repos = list((event or {}).get("repos") or ([event["repo"]] if (event or {}).get("repo") else []))
    installs = []
    if not repos:
        for item in deps.store.scan_prefix("INSTALL#"):
            if item.get("deleted") or not item.get("allowed"):
                repos.extend(item.get("repos") or [])
                installs.append(item)
    out = [purge_repo(deps, r) for r in dict.fromkeys(repos)]
    for item in installs:
        deps.store.put({**item, "repos": [], "purged": True})
    return {"purged": out}
