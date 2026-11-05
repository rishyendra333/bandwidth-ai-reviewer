import base64
import subprocess

from bwr.aws.handlers import _common, learner


def test_learner_replies_or_reports_absence(env, agents_dir, tmp_path):
    gh = env.github
    pr = gh.add_pr("org/repo", 3, "a" * 40, "b" * 40, state="closed")
    pr["merged_at"] = "2026-10-01T00:00:00Z"
    for i, who in enumerate(["alice", "bob", "carol", "alice"]):
        c = gh.add_review_comment("org/repo", 3, "Please use the shared HTTP client instead of requests.get here",
                                  user=who, line=i + 1)
        c["author_association"] = "MEMBER"
    out = learner.handler({"installation_id": 123, "repo": "org/repo", "repo_id": 456, "pr": 7}, None, env.deps)
    assert out["comments"] == 4
    body = gh.issue_comments[-1]["body"]
    import pathlib
    real = pathlib.Path(__file__).resolve().parents[2] / "agents" / "conventions" / "learner.py"
    if not real.exists():
        assert not out["proposed"] and "isn't available" in body
        return
    assert "isn't available" in body
    (agents_dir / "conventions").symlink_to(real.parent)
    out = learner.handler({"installation_id": 123, "repo": "org/repo", "repo_id": 456, "pr": 7}, None, env.deps)
    body = gh.issue_comments[-1]["body"]
    assert out["proposed"] and "<details><summary>Proposed conventions.md</summary>" in body


def test_fetch_token_only_in_extraheader(monkeypatch, tmp_path):
    seen = []
    real_run = subprocess.run

    def spy(cmd, **kw):
        seen.append(cmd)
        return real_run(["true"], **{k: v for k, v in kw.items() if k in ("capture_output",)})
    monkeypatch.setattr(_common.subprocess, "run", spy)
    _common.fetch_objects(tmp_path / "g", "https://github.com/org/repo.git", ["a" * 40], ["+refs/pull/7/head:x"],
                          token="ghs_SECRET", url_prefix="https://github.com/")
    fetches = [c for c in seen if "fetch" in c]
    assert fetches
    basic = base64.b64encode(b"x-access-token:ghs_SECRET").decode()
    for c in fetches:
        assert f"http.https://github.com/.extraheader=AUTHORIZATION: basic {basic}" in c
        assert not any("ghs_SECRET" in a for a in c)  # the raw token never appears
        assert "https://github.com/org/repo.git" in c                      # the URL carries no credentials
    assert not [c for c in seen if "config" in c and "--add" in c]


def test_git_errors_hide_the_header(tmp_path):
    import pytest
    (tmp_path / "g").mkdir()
    with pytest.raises(_common.ReviewError) as e:
        _common.git(tmp_path / "g", "fetch", "/nonexistent/repo", "main", token="ghs_SECRET")
    assert "ghs_SECRET" not in str(e.value) and "basic" not in str(e.value)
