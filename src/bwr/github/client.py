"""A small GitHub REST + GraphQL client for the handlers (spec 4.2, 4.3).

- `requests.Session` is injectable (tests pass a fake).
- Retries 5xx, connection errors and rate limits (429, or 403 with "rate limit" / `Retry-After`) with backoff.
- The token comes from a callable, so the broker is only called when a request is made. It is sent only in the
  `Authorization` header and never appears in errors or logs.
"""

from __future__ import annotations

import logging
import random
import re
import time
from collections.abc import Callable, Iterator
from typing import Any

log = logging.getLogger("bwr.github")

DEFAULT_API = "https://api.github.com"
API_VERSION = "2022-11-28"
_TOKENISH = re.compile(r"(gh[pousr]_[A-Za-z0-9]{20,}|ghs_[A-Za-z0-9]+|Bearer\s+\S+|token\s+\S+)", re.I)


def redact(text: str) -> str:
    return _TOKENISH.sub("[redacted]", text or "")


class GitHubError(RuntimeError):
    def __init__(self, status: int, method: str, path: str, message: str = "", errors: Any = None):
        self.status, self.method, self.path = status, method, path
        self.message = redact(str(message))[:300]
        self.errors = errors
        super().__init__(f"GitHub {method} {path}: HTTP {status} {self.message}".strip())


class GitHub:
    def __init__(self, token: str | Callable[[], str] | None, api: str = DEFAULT_API, session=None,
                 max_attempts: int = 5, sleep: Callable[[float], None] = time.sleep, timeout: float = 20):
        self._token = token
        self.api = api.rstrip("/")
        if session is None:
            import requests
            session = requests.Session()
        self.session = session
        self.max_attempts = max_attempts
        self.sleep = sleep
        self.timeout = timeout

    # ---------- transport ----------

    def _headers(self) -> dict[str, str]:
        h = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": API_VERSION,
             "User-Agent": "bandwidth-reviewer"}
        tok = self._token() if callable(self._token) else self._token
        if tok:
            h["Authorization"] = f"Bearer {tok}"
        return h

    @staticmethod
    def _retry_after(resp) -> float | None:
        ra = resp.headers.get("Retry-After") if resp is not None else None
        if ra:
            try:
                return min(float(ra), 60.0)
            except ValueError:
                return None
        if resp is not None and resp.headers.get("X-RateLimit-Remaining") == "0":
            reset = resp.headers.get("X-RateLimit-Reset")
            if reset and reset.isdigit():
                return max(0.0, min(float(reset) - time.time(), 60.0))
        return None

    @staticmethod
    def _rate_limited(resp) -> bool:
        if resp.status_code == 429:
            return True
        if resp.status_code == 403:
            try:
                text = resp.text.lower()
            except Exception:   # noqa: BLE001
                text = ""
            return "rate limit" in text or "Retry-After" in resp.headers or \
                resp.headers.get("X-RateLimit-Remaining") == "0"
        return False

    def request(self, method: str, path: str, json: Any = None, params: dict | None = None,
                ok: tuple[int, ...] = (200, 201, 202, 204), raw: bool = False):
        url = path if path.startswith("http") else f"{self.api}{path}"
        shown = path.split("?")[0]
        last_err: Exception | None = None
        for attempt in range(1, self.max_attempts + 1):
            try:
                resp = self.session.request(method, url, headers=self._headers(), json=json, params=params,
                                            timeout=self.timeout)
            except Exception as e:   # noqa: BLE001 - connection reset, DNS, timeout
                last_err = GitHubError(0, method, shown, type(e).__name__)
                if attempt == self.max_attempts:
                    raise last_err from None
                self.sleep(self._backoff(attempt))
                continue
            if resp.status_code in ok:
                if raw:
                    return resp
                if resp.status_code == 204 or not resp.content:
                    return None
                return resp.json()
            retryable = resp.status_code >= 500 or self._rate_limited(resp)
            if retryable and attempt < self.max_attempts:
                wait = self._retry_after(resp)
                self.sleep(wait if wait is not None else self._backoff(attempt))
                continue
            try:
                data = resp.json()
                msg, errors = data.get("message", ""), data.get("errors")
            except Exception:   # noqa: BLE001
                msg, errors = "", None
            raise GitHubError(resp.status_code, method, shown, msg, errors)
        raise last_err or GitHubError(0, method, shown, "no response")

    @staticmethod
    def _backoff(attempt: int) -> float:
        return min(30.0, (2 ** (attempt - 1))) * (0.5 + random.random() / 2)

    def get(self, path: str, **kw):
        return self.request("GET", path, **kw)

    def paginate(self, path: str, params: dict | None = None, limit: int | None = None, key: str | None = None
                 ) -> Iterator[dict]:
        params = dict(params or {})
        params.setdefault("per_page", 100)
        page, seen = 1, 0
        while True:
            params["page"] = page
            data = self.get(path, params=params)
            items = (data or {}).get(key, []) if key else (data or [])
            for it in items:
                yield it
                seen += 1
                if limit is not None and seen >= limit:
                    return
            if len(items) < params["per_page"]:
                return
            page += 1

    def graphql(self, query: str, variables: dict | None = None) -> dict:
        # github.com: https://api.github.com/graphql · GitHub Enterprise Server: https://host/api/graphql
        url = (self.api[:-len("/v3")] if self.api.endswith("/v3") else self.api) + "/graphql"
        data = self.request("POST", url, json={"query": query, "variables": variables or {}})
        if data and data.get("errors"):
            raise GitHubError(200, "POST", "/graphql", "; ".join(str(e.get("message", "")) for e in data["errors"]))
        return (data or {}).get("data") or {}

    # ---------- repos, PRs ----------

    def permission(self, repo: str, user: str) -> str:
        """admin | write | read | none (maintain counts as write, triage as read)."""
        try:
            data = self.get(f"/repos/{repo}/collaborators/{user}/permission")
        except GitHubError as e:
            if e.status == 404:
                return "none"
            raise
        return (data or {}).get("permission") or "none"

    def has_write(self, repo: str, user: str) -> bool:
        return self.permission(repo, user) in ("admin", "write", "maintain")

    def get_repo(self, repo: str) -> dict:
        return self.get(f"/repos/{repo}")

    def get_branch_sha(self, repo: str, branch: str) -> str:
        return self.get(f"/repos/{repo}/branches/{branch}")["commit"]["sha"]

    def get_pr(self, repo: str, number: int) -> dict:
        return self.get(f"/repos/{repo}/pulls/{int(number)}")

    def compare(self, repo: str, base: str, head: str) -> dict:
        return self.get(f"/repos/{repo}/compare/{base}...{head}", params={"per_page": 1})

    def list_pulls(self, repo: str, state: str = "closed", limit: int = 100) -> list[dict]:
        return list(self.paginate(f"/repos/{repo}/pulls", {"state": state, "sort": "updated",
                                                            "direction": "desc"}, limit=limit))

    def list_merged_prs(self, repo: str, limit: int = 50) -> list[dict]:
        out = []
        for pr in self.paginate(f"/repos/{repo}/pulls", {"state": "closed", "sort": "updated",
                                                          "direction": "desc"}, limit=limit * 3):
            if pr.get("merged_at"):
                out.append(pr)
                if len(out) >= limit:
                    break
        return out

    # ---------- issue comments ----------

    def create_issue_comment(self, repo: str, number: int, body: str) -> dict:
        return self.request("POST", f"/repos/{repo}/issues/{int(number)}/comments", json={"body": body})

    def update_issue_comment(self, repo: str, comment_id: int, body: str) -> dict:
        return self.request("PATCH", f"/repos/{repo}/issues/comments/{int(comment_id)}", json={"body": body})

    def list_issue_comments(self, repo: str, number: int) -> list[dict]:
        return list(self.paginate(f"/repos/{repo}/issues/{int(number)}/comments"))

    def minimize_comment(self, node_id: str, classifier: str = "OUTDATED") -> bool:
        q = ("mutation($id: ID!, $c: ReportedContentClassifiers!) { minimizeComment(input: {subjectId: $id, "
             "classifier: $c}) { minimizedComment { isMinimized } } }")
        data = self.graphql(q, {"id": node_id, "c": classifier})
        return bool(((data.get("minimizeComment") or {}).get("minimizedComment") or {}).get("isMinimized"))

    # ---------- check runs ----------

    def create_check_run(self, repo: str, head_sha: str, name: str, status: str = "in_progress",
                         output: dict | None = None, external_id: str | None = None, details_url: str | None = None,
                         actions: list[dict] | None = None, conclusion: str | None = None) -> dict:
        body: dict[str, Any] = {"name": name, "head_sha": head_sha, "status": status}
        for k, v in (("output", output), ("external_id", external_id), ("details_url", details_url),
                     ("actions", actions), ("conclusion", conclusion)):
            if v is not None:
                body[k] = v
        return self.request("POST", f"/repos/{repo}/check-runs", json=body)

    def update_check_run(self, repo: str, check_run_id: int, status: str | None = None,
                         conclusion: str | None = None, output: dict | None = None,
                         actions: list[dict] | None = None, details_url: str | None = None) -> dict:
        if conclusion == "failure":
            conclusion = "neutral"   # never red (spec 3.3)
        body: dict[str, Any] = {}
        for k, v in (("status", status), ("conclusion", conclusion), ("output", output), ("actions", actions),
                     ("details_url", details_url)):
            if v is not None:
                body[k] = v
        if conclusion is not None:
            body["status"] = "completed"
        return self.request("PATCH", f"/repos/{repo}/check-runs/{int(check_run_id)}", json=body)

    # ---------- reviews ----------

    def list_reviews(self, repo: str, number: int) -> list[dict]:
        return list(self.paginate(f"/repos/{repo}/pulls/{int(number)}/reviews"))

    def create_review(self, repo: str, number: int, commit_id: str, body: str, comments: list[dict] | None = None,
                      event: str | None = "COMMENT") -> dict:
        """event=None creates a PENDING review (visible only to the bot); `delete_pending_review` removes it."""
        payload: dict[str, Any] = {"commit_id": commit_id, "body": body, "comments": list(comments or [])}
        if event:
            payload["event"] = event
        return self.request("POST", f"/repos/{repo}/pulls/{int(number)}/reviews", json=payload)

    def delete_pending_review(self, repo: str, number: int, review_id: int) -> None:
        self.request("DELETE", f"/repos/{repo}/pulls/{int(number)}/reviews/{int(review_id)}")

    def update_review(self, repo: str, number: int, review_id: int, body: str) -> dict:
        return self.request("PUT", f"/repos/{repo}/pulls/{int(number)}/reviews/{int(review_id)}", json={"body": body})

    # ---------- review comments and threads ----------

    def list_review_comments(self, repo: str, number: int) -> list[dict]:
        return list(self.paginate(f"/repos/{repo}/pulls/{int(number)}/comments"))

    def get_review_comment(self, repo: str, comment_id: int) -> dict:
        return self.get(f"/repos/{repo}/pulls/comments/{int(comment_id)}")

    def reply_review_comment(self, repo: str, number: int, comment_id: int, body: str) -> dict:
        return self.request("POST", f"/repos/{repo}/pulls/{int(number)}/comments/{int(comment_id)}/replies",
                            json={"body": body})

    def review_comment_reactions(self, repo: str, comment_id: int) -> list[dict]:
        return list(self.paginate(f"/repos/{repo}/pulls/comments/{int(comment_id)}/reactions"))

    def review_threads(self, repo: str, number: int) -> list[dict]:
        """[{id, isResolved, comments: [{databaseId, body, author}]}] (first comment of each thread)."""
        owner, name = repo.split("/", 1)
        q = ("query($o: String!, $n: String!, $pr: Int!, $after: String) { repository(owner: $o, name: $n) { "
             "pullRequest(number: $pr) { reviewThreads(first: 100, after: $after) { pageInfo { hasNextPage "
             "endCursor } nodes { id isResolved comments(first: 1) { nodes { databaseId body author { login } } } "
             "} } } } }")
        out, after = [], None
        for _ in range(20):
            data = self.graphql(q, {"o": owner, "n": name, "pr": int(number), "after": after})
            rt = (((data.get("repository") or {}).get("pullRequest") or {}).get("reviewThreads") or {})
            for node in rt.get("nodes") or []:
                out.append({"id": node["id"], "isResolved": node.get("isResolved", False),
                            "comments": (node.get("comments") or {}).get("nodes") or []})
            page = rt.get("pageInfo") or {}
            if not page.get("hasNextPage"):
                break
            after = page.get("endCursor")
        return out

    def resolve_thread(self, thread_id: str) -> bool:
        q = "mutation($id: ID!) { resolveReviewThread(input: {threadId: $id}) { thread { isResolved } } }"
        data = self.graphql(q, {"id": thread_id})
        return bool(((data.get("resolveReviewThread") or {}).get("thread") or {}).get("isResolved"))
