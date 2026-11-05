"""An in-memory GitHub with the same methods as `bwr.github.client.GitHub`, for tests and the local pipeline.

It records every call in `calls` and validates review anchors like GitHub does: a comment on a line that isn't
in the PR's RIGHT-side diff makes the whole review fail with HTTP 422.
"""

from __future__ import annotations

import itertools
import time
from dataclasses import dataclass, field

from .client import GitHubError

BOT = "bandwidth-reviewer[bot]"


@dataclass
class FakeGitHub:
    bot_login: str = BOT
    html: str = "https://github.com"
    permissions: dict[tuple[str, str], str] = field(default_factory=dict)       # (repo, user) → permission
    prs: dict[tuple[str, int], dict] = field(default_factory=dict)
    merge_bases: dict[tuple[str, str], str] = field(default_factory=dict)       # (repo, head) → merge base
    valid_lines: dict[tuple[str, int], dict[str, set[int]]] = field(default_factory=dict)
    issue_comments: list[dict] = field(default_factory=list)
    check_runs: dict[int, dict] = field(default_factory=dict)
    reviews: list[dict] = field(default_factory=list)
    review_comments: list[dict] = field(default_factory=list)
    resolved_threads: set[str] = field(default_factory=set)
    reactions: dict[int, list[dict]] = field(default_factory=dict)
    branches: dict[tuple[str, str], str] = field(default_factory=dict)
    calls: list[tuple[str, dict]] = field(default_factory=list)
    fail_next: dict[str, int] = field(default_factory=dict)                       # method → HTTP status, once

    def __post_init__(self):
        self._ids = itertools.count(1001)

    # ---------- setup helpers ----------

    def add_pr(self, repo: str, number: int, head_sha: str, base_sha: str, merge_base: str | None = None,
               author: str = "octocat", state: str = "open", labels: list[str] | None = None, base_ref: str = "main",
               title: str = "Test PR", body: str = "", valid_lines: dict[str, set[int]] | None = None,
               repo_id: int = 456) -> dict:
        pr = {"number": number, "state": state, "title": title, "body": body, "user": {"login": author},
              "labels": [{"name": n} for n in (labels or [])], "merged_at": None,
              "html_url": f"{self.html}/{repo}/pull/{number}",
              "head": {"sha": head_sha, "ref": "pr", "repo": {"full_name": repo, "id": repo_id}},
              "base": {"sha": base_sha, "ref": base_ref,
                       "repo": {"full_name": repo, "id": repo_id, "default_branch": base_ref,
                                "clone_url": f"{self.html}/{repo}.git", "html_url": f"{self.html}/{repo}"}}}
        self.prs[(repo, number)] = pr
        self.merge_bases[(repo, head_sha)] = merge_base or base_sha
        if valid_lines is not None:
            self.valid_lines[(repo, number)] = valid_lines
        return pr

    def set_permission(self, repo: str, user: str, permission: str) -> None:
        self.permissions[(repo, user)] = permission

    def _rec(self, _method: str, **kw) -> None:
        self.calls.append((_method, kw))
        status = self.fail_next.pop(_method, None)
        if status:
            raise GitHubError(status, "FAKE", _method, "injected failure")

    def called(self, name: str) -> list[dict]:
        return [kw for n, kw in self.calls if n == name]

    # ---------- repos, PRs ----------

    def permission(self, repo: str, user: str) -> str:
        self._rec("permission", repo=repo, user=user)
        return self.permissions.get((repo, user), "write" if user != "stranger" else "read")

    def has_write(self, repo: str, user: str) -> bool:
        return self.permission(repo, user) in ("admin", "write", "maintain")

    def get_repo(self, repo: str) -> dict:
        self._rec("get_repo", repo=repo)
        return {"full_name": repo, "id": 456, "default_branch": "main", "clone_url": f"{self.html}/{repo}.git",
                "html_url": f"{self.html}/{repo}"}

    def get_branch_sha(self, repo: str, branch: str) -> str:
        self._rec("get_branch_sha", repo=repo, branch=branch)
        return self.branches[(repo, branch)]

    def get_pr(self, repo: str, number: int) -> dict:
        self._rec("get_pr", repo=repo, number=number)
        try:
            return self.prs[(repo, int(number))]
        except KeyError:
            raise GitHubError(404, "GET", f"/repos/{repo}/pulls/{number}", "Not Found") from None

    def compare(self, repo: str, base: str, head: str) -> dict:
        self._rec("compare", repo=repo, base=base, head=head)
        if (repo, head) not in self.merge_bases:
            raise GitHubError(404, "GET", f"/repos/{repo}/compare", "Not Found")
        return {"merge_base_commit": {"sha": self.merge_bases[(repo, head)]}, "status": "ahead"}

    def list_pulls(self, repo: str, state: str = "closed", limit: int = 100) -> list[dict]:
        self._rec("list_pulls", repo=repo, state=state, limit=limit)
        return [p for (r, _), p in self.prs.items() if r == repo and (state == "all" or p["state"] == state)][:limit]

    def list_merged_prs(self, repo: str, limit: int = 50) -> list[dict]:
        self._rec("list_merged_prs", repo=repo, limit=limit)
        return [p for (r, _), p in self.prs.items() if r == repo and p.get("merged_at")][:limit]

    # ---------- issue comments ----------

    def create_issue_comment(self, repo: str, number: int, body: str) -> dict:
        self._rec("create_issue_comment", repo=repo, number=number, body=body)
        cid = next(self._ids)
        c = {"id": cid, "node_id": f"IC_{cid}", "body": body, "user": {"login": self.bot_login, "type": "Bot"},
             "repo": repo, "number": int(number), "minimized": False, "edits": [],
             "html_url": f"{self.html}/{repo}/pull/{number}#issuecomment-{cid}", "created_at": time.time()}
        self.issue_comments.append(c)
        return c

    def update_issue_comment(self, repo: str, comment_id: int, body: str) -> dict:
        self._rec("update_issue_comment", repo=repo, comment_id=comment_id, body=body)
        c = next(c for c in self.issue_comments if c["id"] == int(comment_id))
        c["edits"].append(c["body"])
        c["body"] = body
        return c

    def list_issue_comments(self, repo: str, number: int) -> list[dict]:
        self._rec("list_issue_comments", repo=repo, number=number)
        return [c for c in self.issue_comments if c["repo"] == repo and c["number"] == int(number)]

    def minimize_comment(self, node_id: str, classifier: str = "OUTDATED") -> bool:
        self._rec("minimize_comment", node_id=node_id, classifier=classifier)
        for c in self.issue_comments:
            if c["node_id"] == node_id:
                c["minimized"] = classifier
                return True
        return False

    # ---------- check runs ----------

    def create_check_run(self, repo: str, head_sha: str, name: str, status: str = "in_progress",
                         output: dict | None = None, external_id: str | None = None, details_url: str | None = None,
                         actions: list[dict] | None = None, conclusion: str | None = None) -> dict:
        self._rec("create_check_run", repo=repo, head_sha=head_sha, name=name, status=status, output=output,
                  external_id=external_id, actions=actions, conclusion=conclusion)
        cid = next(self._ids)
        self.check_runs[cid] = {"id": cid, "repo": repo, "head_sha": head_sha, "name": name, "status": status,
                                "conclusion": conclusion, "output": output, "external_id": external_id,
                                "actions": actions, "details_url": details_url, "history": []}
        return self.check_runs[cid]

    def update_check_run(self, repo: str, check_run_id: int, status: str | None = None,
                         conclusion: str | None = None, output: dict | None = None,
                         actions: list[dict] | None = None, details_url: str | None = None) -> dict:
        self._rec("update_check_run", repo=repo, check_run_id=check_run_id, status=status, conclusion=conclusion,
                  output=output, actions=actions)
        if conclusion == "failure":
            raise AssertionError("the bot must never conclude a check as failure")
        cr = self.check_runs[int(check_run_id)]
        cr["history"].append({k: cr[k] for k in ("status", "conclusion", "output")})
        for k, v in (("status", status), ("conclusion", conclusion), ("output", output), ("actions", actions),
                     ("details_url", details_url)):
            if v is not None:
                cr[k] = v
        if conclusion is not None:
            cr["status"] = "completed"
        return cr

    # ---------- reviews ----------

    def list_reviews(self, repo: str, number: int) -> list[dict]:
        self._rec("list_reviews", repo=repo, number=number)
        return [r for r in self.reviews if r["repo"] == repo and r["number"] == int(number)
                and r["state"] != "PENDING"]

    def create_review(self, repo: str, number: int, commit_id: str, body: str, comments: list[dict] | None = None,
                      event: str | None = "COMMENT") -> dict:
        self._rec("create_review", repo=repo, number=number, commit_id=commit_id, body=body,
                  comments=list(comments or []), event=event)
        valid = self.valid_lines.get((repo, int(number)))
        for c in comments or []:
            if c.get("side", "RIGHT") != "RIGHT":
                raise GitHubError(422, "POST", "reviews", "side must be RIGHT")
            if valid is not None:
                lines = valid.get(c["path"], set())
                if c["line"] not in lines or (c.get("start_line") and c["start_line"] not in lines):
                    raise GitHubError(422, "POST", "reviews", "Unprocessable Entity",
                                      [{"message": "Line could not be resolved"}])
        rid = next(self._ids)
        review = {"id": rid, "repo": repo, "number": int(number), "commit_id": commit_id, "body": body,
                  "state": "PENDING" if not event else "COMMENTED", "user": {"login": self.bot_login},
                  "html_url": f"{self.html}/{repo}/pull/{number}#pullrequestreview-{rid}", "comments": []}
        self.reviews.append(review)
        if event:
            for c in comments or []:
                cid = next(self._ids)
                rc = {"id": cid, "node_id": f"RC_{cid}", "repo": repo, "number": int(number),
                      "pull_request_review_id": rid, "in_reply_to_id": None, "user": {"login": self.bot_login},
                      **c}
                self.review_comments.append(rc)
                review["comments"].append(rc)
        return review

    def delete_pending_review(self, repo: str, number: int, review_id: int) -> None:
        self._rec("delete_pending_review", repo=repo, number=number, review_id=review_id)
        r = next(r for r in self.reviews if r["id"] == int(review_id))
        if r["state"] != "PENDING":
            raise GitHubError(422, "DELETE", "reviews", "only pending reviews can be deleted")
        self.reviews.remove(r)

    def update_review(self, repo: str, number: int, review_id: int, body: str) -> dict:
        self._rec("update_review", repo=repo, number=number, review_id=review_id, body=body)
        r = next(r for r in self.reviews if r["id"] == int(review_id))
        r["body"] = body
        return r

    # ---------- review comments and threads ----------

    def list_review_comments(self, repo: str, number: int) -> list[dict]:
        self._rec("list_review_comments", repo=repo, number=number)
        return [c for c in self.review_comments if c["repo"] == repo and c["number"] == int(number)]

    def get_review_comment(self, repo: str, comment_id: int) -> dict:
        self._rec("get_review_comment", repo=repo, comment_id=comment_id)
        try:
            return next(c for c in self.review_comments if c["id"] == int(comment_id))
        except StopIteration:
            raise GitHubError(404, "GET", "pulls/comments", "Not Found") from None

    def reply_review_comment(self, repo: str, number: int, comment_id: int, body: str) -> dict:
        self._rec("reply_review_comment", repo=repo, number=number, comment_id=comment_id, body=body)
        parent = next(c for c in self.review_comments if c["id"] == int(comment_id))
        cid = next(self._ids)
        rc = {"id": cid, "node_id": f"RC_{cid}", "repo": repo, "number": int(number), "path": parent.get("path"),
              "line": parent.get("line"), "body": body, "in_reply_to_id": int(comment_id),
              "user": {"login": self.bot_login}}
        self.review_comments.append(rc)
        return rc

    def add_review_comment(self, repo: str, number: int, body: str, user: str, in_reply_to: int | None = None,
                           path: str = "a.py", line: int = 1) -> dict:
        """A human's comment (test setup; not a GitHub API method)."""
        cid = next(self._ids)
        rc = {"id": cid, "node_id": f"RC_{cid}", "repo": repo, "number": int(number), "path": path, "line": line,
              "body": body, "in_reply_to_id": in_reply_to, "user": {"login": user}}
        self.review_comments.append(rc)
        return rc

    def review_comment_reactions(self, repo: str, comment_id: int) -> list[dict]:
        self._rec("review_comment_reactions", repo=repo, comment_id=comment_id)
        return list(self.reactions.get(int(comment_id), []))

    def review_threads(self, repo: str, number: int) -> list[dict]:
        self._rec("review_threads", repo=repo, number=number)
        out = []
        for c in self.review_comments:
            if c["repo"] == repo and c["number"] == int(number) and not c.get("in_reply_to_id"):
                tid = f"PRRT_{c['id']}"
                out.append({"id": tid, "isResolved": tid in self.resolved_threads,
                            "comments": [{"databaseId": c["id"], "body": c["body"], "author": c["user"]}]})
        return out

    def resolve_thread(self, thread_id: str) -> bool:
        self._rec("resolve_thread", thread_id=thread_id)
        self.resolved_threads.add(thread_id)
        return True

    # ---------- views for assertions ----------

    def posted_reviews(self, repo: str | None = None) -> list[dict]:
        return [r for r in self.reviews if r["state"] != "PENDING" and (repo is None or r["repo"] == repo)]

    def status_comments(self) -> list[dict]:
        return [c for c in self.issue_comments if "bwr:run=" in c["body"]]
