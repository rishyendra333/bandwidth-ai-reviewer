"""The small slice of the GitHub API the reviewer needs. Only this module writes to GitHub."""

from __future__ import annotations

import re

import requests

API = "https://api.github.com"
FP_RE = re.compile(r"<!-- br:id=(BR-\d+) fp=(.*?) -->")
SHA_RE = re.compile(r"<!-- blast-radius:sha=([0-9a-f]{7,40}) -->")


class GitHubError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(f"GitHub API {status}: {message}")
        self.status = status


class GitHub:
    def __init__(self, token: str, repo: str):
        self.repo = repo
        self.s = requests.Session()
        self.s.headers.update({"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
                               "X-GitHub-Api-Version": "2022-11-28"})

    def _req(self, method: str, path: str, **kw):
        r = self.s.request(method, f"{API}{path}", timeout=30, **kw)
        if r.status_code >= 400:
            raise GitHubError(r.status_code, r.text[:300])
        return r.json() if r.text else None

    def _pages(self, path: str):
        page = 1
        while True:
            batch = self._req("GET", path, params={"per_page": 100, "page": page})
            yield from batch
            if len(batch) < 100:
                return
            page += 1

    # ---------- reads ----------

    def pr(self, number: int) -> dict:
        return self._req("GET", f"/repos/{self.repo}/pulls/{number}")

    def reviewed_shas(self, number: int) -> dict[str, str]:
        """head SHA -> review URL, for earlier blast radius reviews on this PR."""
        out = {}
        for rv in self._pages(f"/repos/{self.repo}/pulls/{number}/reviews"):
            m = SHA_RE.search(rv.get("body") or "")
            if m:
                out[m.group(1)] = rv.get("html_url", "")
        return out

    def feedback(self, number: int) -> list[dict]:
        """Earlier inline findings with their reactions and whether their thread was resolved."""
        resolved = self._resolved_comment_ids(number)
        out = []
        for c in self._pages(f"/repos/{self.repo}/pulls/{number}/comments"):
            m = FP_RE.search(c.get("body") or "")
            if not m:
                continue
            reactions = c.get("reactions") or {}
            out.append({"id": m.group(1), "fingerprint": m.group(2), "comment_id": c["id"],
                        "up": reactions.get("+1", 0), "down": reactions.get("-1", 0),
                        "resolved": c["id"] in resolved, "commit": c.get("original_commit_id"),
                        "url": c.get("html_url")})
        return out

    def _resolved_comment_ids(self, number: int) -> set[int]:
        owner, name = self.repo.split("/")
        q = """query($o:String!,$n:String!,$pr:Int!){repository(owner:$o,name:$n){pullRequest(number:$pr){
               reviewThreads(first:100){nodes{isResolved comments(first:1){nodes{databaseId}}}}}}}"""
        try:
            data = self._req("POST", "/graphql", json={"query": q, "variables": {"o": owner, "n": name, "pr": number}})
        except GitHubError:
            return set()
        threads = (((data or {}).get("data") or {}).get("repository") or {}).get("pullRequest") or {}
        ids = set()
        for t in (threads.get("reviewThreads") or {}).get("nodes", []):
            if t.get("isResolved"):
                ids.update(c["databaseId"] for c in t["comments"]["nodes"])
        return ids

    # ---------- writes ----------

    def create_review(self, number: int, commit_id: str, body: str, comments: list[dict]) -> dict:
        return self._req("POST", f"/repos/{self.repo}/pulls/{number}/reviews",
                         json={"commit_id": commit_id, "event": "COMMENT", "body": body, "comments": comments})

    def comment(self, number: int, body: str) -> dict:
        return self._req("POST", f"/repos/{self.repo}/issues/{number}/comments", json={"body": body})

    def react(self, comment_id: int, content: str) -> None:
        try:
            self._req("POST", f"/repos/{self.repo}/issues/comments/{comment_id}/reactions", json={"content": content})
        except GitHubError:
            pass   # reactions are best effort


def suppressed_fingerprints(feedback: list[dict]) -> set[str]:
    return {f["fingerprint"] for f in feedback if f["resolved"] or f["down"] > f["up"]}


def post_review(gh: GitHub, number: int, commit_id: str, body: str, comments: list[dict]) -> dict:
    """Post one review; if GitHub rejects an inline comment (422), move everything into the summary."""
    try:
        return gh.create_review(number, commit_id, body, comments)
    except GitHubError as e:
        if e.status != 422 or not comments:
            raise
        fallback = body + "\n\n---\n" + "\n\n".join(f"**`{c['path']}:{c['line']}`**\n\n{c['body']}" for c in comments)
        return gh.create_review(number, commit_id, fallback, [])
