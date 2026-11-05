"""Fetch λ (spec 4.3 step 3; outside the VPC; never parses code).

Merge base and PR metadata from the compare API; base, head and merge base fetched as git objects into a bare repo
in /tmp (fork heads via `refs/pull/N/head`), with the token only in an `http.extraheader` for that one command;
the bare repo is tarred to `raw/<repo>/<head>.tar.gz`.
"""

from __future__ import annotations

from pathlib import Path

from ...github.client import GitHubError
from .. import s3 as s3u
from ..deps import Deps, get_deps
from ._common import ForcePushed, fetch_objects, has_commit, url_prefix_of


def handler(event, context=None, deps: Deps | None = None):
    deps = deps or get_deps()
    s = deps.settings
    repo, pr_n, head = event["repo"], int(event["pr"]), event["head_sha"]
    gh = deps.github(event["installation_id"], event["repo_id"])
    pr = gh.get_pr(repo, pr_n)
    base_sha = pr["base"]["sha"]
    try:
        cmp = gh.compare(repo, base_sha, head)
    except GitHubError as e:
        if e.status == 404:
            raise ForcePushed(f"{head[:7]} no longer exists") from None
        raise
    merge_base = cmp["merge_base_commit"]["sha"]
    base_repo = pr["base"].get("repo") or {}
    clone_url = base_repo.get("clone_url") or f"{s.html_base}/{repo}.git"
    if deps.git_remote is not None:
        remote, token = deps.git_remote(event)
        refspecs: list[str] = []
    else:
        remote, token = clone_url, deps.token(event["installation_id"], event["repo_id"])
        refspecs = [f"+refs/pull/{pr_n}/head:refs/bwr/pull"]
    work = Path(s.tmp_dir) / f"bwr-fetch-{event['run_id']}"
    s3u.wipe(work)
    try:
        git_dir = fetch_objects(work / "git", remote, [head, base_sha, merge_base], refspecs, token=token,
                                url_prefix=url_prefix_of(clone_url))
        token = None
        if not has_commit(git_dir, head):
            raise ForcePushed(f"{head[:7]} no longer exists")
        for sha in (base_sha, merge_base):
            if not has_commit(git_dir, sha):
                raise RuntimeError(f"couldn't fetch {sha[:7]}")
        key = s3u.raw_key(repo, head)
        s3u.put_bytes(deps.s3, s.runs_bucket, key, s3u.tar_dir(git_dir), "application/gzip")
    finally:
        s3u.wipe(work)
        work.rmdir()
    out = {"raw_key": key, "base_sha": base_sha, "head_sha": head, "merge_base": merge_base,
           "title": pr.get("title") or "", "body": pr.get("body") or "", "author": (pr.get("user") or {}).get("login"),
           "html_url": base_repo.get("html_url") or f"{s.html_base}/{repo}",
           "default_branch": base_repo.get("default_branch") or pr["base"].get("ref")}
    return {**event, "fetch": out}
