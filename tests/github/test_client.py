import inspect
import json

import pytest

from bwr.github.client import GitHub, GitHubError
from bwr.github.fake import FakeGitHub


class _Resp:
    def __init__(self, status, data=None, headers=None, text=None):
        self.status_code = status
        self._data = data
        self.headers = headers or {}
        self.content = b"" if data is None else json.dumps(data).encode()
        self.text = text if text is not None else self.content.decode()

    def json(self):
        if self._data is None:
            raise ValueError("no body")
        return self._data


class _Session:
    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = []

    def request(self, method, url, headers=None, json=None, params=None, timeout=None):
        self.calls.append({"method": method, "url": url, "headers": headers, "json": json, "params": dict(params or {})})
        r = self.responses.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


def _gh(*responses, token="ghs_abcdefghijklmnopqrstuvwxyz0123"):
    s = _Session(*responses)
    return GitHub(token, session=s, sleep=lambda _s: None), s


def test_headers():
    gh, s = _gh(_Resp(200, {"number": 1}))
    gh.get_pr("o/r", 1)
    h = s.calls[0]["headers"]
    assert h["Accept"] == "application/vnd.github+json"
    assert h["X-GitHub-Api-Version"] == "2022-11-28"
    assert h["Authorization"] == "Bearer ghs_abcdefghijklmnopqrstuvwxyz0123"
    assert s.calls[0]["url"] == "https://api.github.com/repos/o/r/pulls/1"


def test_token_callable_is_lazy():
    calls = []
    gh = GitHub(lambda: calls.append(1) or "t", session=_Session(_Resp(200, {})), sleep=lambda _s: None)
    assert calls == []
    gh.get_repo("o/r")
    assert calls == [1]


def test_retries_5xx_and_secondary_rate_limit():
    gh, s = _gh(_Resp(502, {"message": "bad gateway"}),
                _Resp(403, {"message": "You have exceeded a secondary rate limit"}, {"Retry-After": "1"}),
                _Resp(429, {"message": "slow down"}), _Resp(200, {"ok": True}))
    assert gh.get("/x") == {"ok": True}
    assert len(s.calls) == 4


def test_retries_connection_errors_then_gives_up():
    gh, s = _gh(*[ConnectionError("reset")] * 5)
    with pytest.raises(GitHubError) as e:
        gh.get("/x")
    assert e.value.status == 0 and len(s.calls) == 5


def test_4xx_is_not_retried_and_error_has_no_token():
    gh, s = _gh(_Resp(422, {"message": "Validation Failed token ghs_abcdefghijklmnopqrstuvwxyz0123",
                            "errors": [{"message": "Line could not be resolved"}]}))
    with pytest.raises(GitHubError) as e:
        gh.create_review("o/r", 1, "abc", "body", [])
    assert e.value.status == 422 and len(s.calls) == 1
    assert "ghs_" not in str(e.value)


def test_plain_403_is_not_retried():
    gh, s = _gh(_Resp(403, {"message": "Resource not accessible by integration"}))
    with pytest.raises(GitHubError):
        gh.get("/x")
    assert len(s.calls) == 1


def test_permission_levels():
    gh, _ = _gh(_Resp(200, {"permission": "write"}), _Resp(404, {"message": "Not Found"}),
                _Resp(200, {"permission": "read"}))
    assert gh.has_write("o/r", "a")
    assert gh.permission("o/r", "b") == "none"
    assert not gh.has_write("o/r", "c")


def test_pagination():
    gh, s = _gh(_Resp(200, [{"id": i} for i in range(100)]), _Resp(200, [{"id": 100}]))
    assert len(gh.list_issue_comments("o/r", 1)) == 101
    assert [c["params"]["page"] for c in s.calls] == [1, 2]


def test_check_run_never_failure_and_review_payload():
    gh, s = _gh(_Resp(200, {}), _Resp(200, {"id": 9}))
    gh.update_check_run("o/r", 5, conclusion="failure", output={"title": "t", "summary": "s"})
    assert s.calls[0]["json"]["conclusion"] == "neutral" and s.calls[0]["json"]["status"] == "completed"
    gh.create_review("o/r", 1, "abc123", "body", [{"path": "a.py", "line": 3, "side": "RIGHT", "body": "x"}])
    assert s.calls[1]["json"] == {"commit_id": "abc123", "body": "body", "event": "COMMENT",
                                  "comments": [{"path": "a.py", "line": 3, "side": "RIGHT", "body": "x"}]}


def test_graphql_minimize_and_threads():
    gh, s = _gh(_Resp(200, {"data": {"minimizeComment": {"minimizedComment": {"isMinimized": True}}}}),
                _Resp(200, {"data": {"repository": {"pullRequest": {"reviewThreads": {
                    "pageInfo": {"hasNextPage": False},
                    "nodes": [{"id": "T1", "isResolved": False, "comments": {"nodes": [
                        {"databaseId": 5, "body": "b", "author": {"login": "x"}}]}}]}}}}}),
                _Resp(200, {"data": {"resolveReviewThread": {"thread": {"isResolved": True}}}}),
                _Resp(200, {"errors": [{"message": "nope"}]}))
    assert gh.minimize_comment("IC_1")
    assert s.calls[0]["url"] == "https://api.github.com/graphql"
    assert s.calls[0]["json"]["variables"] == {"id": "IC_1", "c": "OUTDATED"}
    threads = gh.review_threads("o/r", 3)
    assert threads == [{"id": "T1", "isResolved": False, "comments": [{"databaseId": 5, "body": "b",
                                                                       "author": {"login": "x"}}]}]
    assert gh.resolve_thread("T1")
    with pytest.raises(GitHubError):
        gh.resolve_thread("T2")


def test_ghes_graphql_url():
    s = _Session(_Resp(200, {"data": {}}))
    GitHub("t", api="https://ghe.example.com/api/v3", session=s).graphql("{x}")
    assert s.calls[0]["url"] == "https://ghe.example.com/api/graphql"


def test_fake_matches_client_signatures():
    """FakeGitHub must stay a drop-in for GitHub: same public methods, same parameter names."""
    skip = {"request", "get", "paginate", "graphql"}
    for name, fn in inspect.getmembers(GitHub, inspect.isfunction):
        if name.startswith("_") or name in skip:
            continue
        fake = getattr(FakeGitHub, name, None)
        assert fake is not None, f"FakeGitHub is missing {name}"
        assert list(inspect.signature(fn).parameters) == list(inspect.signature(fake).parameters), name
