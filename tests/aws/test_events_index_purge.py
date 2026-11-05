import json

from bwr.aws import s3 as s3u
from bwr.aws.handlers import events, index, purge


def _events(env, name, payload):
    return events.process({"delivery": "x", "event": name, "payload": payload}, env.deps)


REPO = {"id": 456, "full_name": "org/repo", "default_branch": "main", "clone_url": "https://github.com/org/repo.git"}


def test_pr_closed_collects_reactions_as_feedback(env, comment, fake_agg):
    env.run("issue_comment", comment("@bandwidth-reviewer review"), delivery="p1")
    bot = env.github.posted_reviews()[0]["comments"][0]
    env.github.reactions[bot["id"]] = [{"content": "+1", "user": {"login": "alice", "type": "User"}},
                                       {"content": "-1", "user": {"login": "bob", "type": "User"}},
                                       {"content": "heart", "user": {"login": "carol", "type": "User"}},
                                       {"content": "+1", "user": {"login": "x[bot]", "type": "Bot"}}]
    out = _events(env, "pull_request", {"action": "closed", "installation": {"id": 123}, "repository": REPO,
                                        "pull_request": {"number": 7}})
    assert out == "feedback:2"
    fb = env.store.feedback("org/repo")
    assert sorted((f["signal"], f["by"], f["agent"]) for f in fb) == [
        ("thumbs_down", "bob", "blast-radius"), ("thumbs_up", "alice", "blast-radius")]
    assert all(f["version"] == "1.2.0" for f in fb)


def test_thread_resolved_by_a_person_is_feedback(env):
    payload = {"action": "resolved", "installation": {"id": 123}, "repository": REPO, "pull_request": {"number": 7},
               "sender": {"login": "alice", "type": "User"},
               "thread": {"comments": [{"user": {"login": "bandwidth-reviewer[bot]"},
                                        "body": "**High · Blast radius** — x\n<!-- bwr:fp=abc -->"}]}}
    assert _events(env, "pull_request_review_thread", payload) == "feedback:resolved"
    payload["sender"] = {"login": "bandwidth-reviewer[bot]", "type": "Bot"}
    assert _events(env, "pull_request_review_thread", payload) == "ignored"
    assert [f["signal"] for f in env.store.feedback("org/repo")] == ["resolved"]


def test_push_to_default_branch_indexes(env, small_repo):
    _, _, head = small_repo
    push = {"ref": "refs/heads/main", "after": head, "installation": {"id": 123}, "repository": REPO}
    assert _events(env, "push", push) == "index"
    fn, payload = env.invoked[-1]
    assert fn == "bwr-index" and payload["sha"] == head and payload["raw_key"] == s3u.raw_key("org/repo", head)
    assert _events(env, "push", {**push, "ref": "refs/heads/feature"}) == "ignored"
    out = index.handler(payload, None, env.deps)
    assert out["graph_key"] == f"graphs/org/repo/{head}.sqlite"
    data = s3u.get_bytes(env.deps.s3, "bwr-knowledge", out["graph_key"])
    assert data[:16] == b"SQLite format 3\x00"
    assert env.store.get_index("org/repo")["sha"] == head
    assert env.store.get_setup("org/repo")["indexed_sha"] == head


def test_installation_allowlist_setup_and_uninstall_purge(env, small_repo):
    _, _, head = small_repo
    env.github.branches[("org/repo", "main")] = head
    created = {"action": "created", "installation": {"id": 123, "account": {"login": "org"}},
               "repositories": [{"id": 456, "full_name": "org/repo"}]}
    assert _events(env, "installation", created) == "installed"
    assert env.store.get_install(123)["allowed"] is True and env.store.get_install(123)["repos"] == ["org/repo"]
    assert env.invoked[-1][0] == "bwr-index"
    assert env.github.issue_comments == [] and env.github.posted_reviews() == []   # nothing posted on install
    evil = {"action": "created", "installation": {"id": 777, "account": {"login": "evil"}},
            "repositories": [{"id": 1, "full_name": "evil/x"}]}
    n = len(env.invoked)
    assert _events(env, "installation", evil) == "not_allowed"
    assert env.store.get_install(777)["allowed"] is False and len(env.invoked) == n
    removed = {"action": "removed", "installation": {"id": 123, "account": {"login": "org"}},
               "repositories_added": [], "repositories_removed": [{"id": 456, "full_name": "org/repo"}]}
    _events(env, "installation_repositories", removed)
    assert env.invoked[-1] == ("bwr-purge", {"repos": ["org/repo"]})
    deleted = {"action": "deleted", "installation": {"id": 123, "account": {"login": "org"}}, "repositories": []}
    assert _events(env, "installation", deleted) == "uninstalled"


def test_purge_deletes_all_versions_and_items(env, comment, fake_agg):
    env.run("issue_comment", comment("@bandwidth-reviewer review"), delivery="pg")
    s3 = env.deps.s3
    s3.put_object(Bucket="bwr-knowledge", Key="graphs/org/repo/abc.sqlite", Body=b"1")
    s3.put_object(Bucket="bwr-knowledge", Key="graphs/org/repo/abc.sqlite", Body=b"2")   # a second version
    s3.put_object(Bucket="bwr-knowledge", Key="graphs/other/repo/abc.sqlite", Body=b"keep")
    env.store.put_feedback("org/repo", "fp", "thumbs_up", "blast-radius", "1.2.0", by="a")
    env.store.put_fingerprint("other/repo", "fp", "posted")
    out = purge.handler({"repos": ["org/repo"]}, None, env.deps)
    assert out["purged"][0]["objects"] > 0 and out["purged"][0]["items"] > 0
    for bucket in ("bwr-runs", "bwr-knowledge"):
        v = s3.list_object_versions(Bucket=bucket)
        keys = [x["Key"] for x in v.get("Versions", []) + v.get("DeleteMarkers", [])]
        assert not [k for k in keys if "org/repo" in k or k.startswith("runs/")], keys
    assert s3.get_object(Bucket="bwr-knowledge", Key="graphs/other/repo/abc.sqlite")["Body"].read() == b"keep"
    assert env.store.query("REPO#org/repo") == [] and env.store.feedback("org/repo") == []
    assert env.store.scan_prefix("CLAIM#org/repo#") == []
    assert [i for i in env.store.scan_prefix("RUN#") if i.get("repo") == "org/repo"] == []
    assert env.store.fingerprints("other/repo")


def test_nightly_purge_of_deleted_installs(env):
    env.store.put_install(5, "gone", ["gone/repo"], allowed=True, deleted=True)
    env.store.put_fingerprint("gone/repo", "fp", "posted")
    out = purge.handler({}, None, env.deps)
    assert [p["repo"] for p in out["purged"]] == ["gone/repo"]
    assert env.store.get_install(5)["repos"] == [] and env.store.fingerprints("gone/repo") == {}
    json.dumps(out)
