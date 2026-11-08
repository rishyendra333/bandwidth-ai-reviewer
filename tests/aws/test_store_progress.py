from bwr.aws.handlers import progress
from bwr.aws.store import claim_key


def test_claim_state_machine(env):
    st = env.store
    key = claim_key("org/repo", 7, "h" * 40, ["security", "blast-radius"])
    assert key == f"CLAIM#org/repo#7#{'h' * 40}#blast-radius,security"
    assert st.claim(key, "r-1") == (True, None)
    ok, existing = st.claim(key, "r-2")
    assert not ok and existing["run_id"] == "r-1" and existing["state"] == "dispatching"
    assert st.claim(key, "r-1")[0]                     # the same run re-claims (retry)
    assert st.set_claim(key, state="running", expect_run="r-1")
    assert not st.set_claim(key, state="done", expect_run="r-2")
    st.set_claim(key, state="done")
    assert not st.claim(key, "r-3")[0]
    assert st.claim(key, "r-3", overwrite_done=True)[0]   # --full
    assert st.free_claim(key, "r-3")
    assert st.claim(key, "r-4")[0]                     # failed claims are free


def test_quota_and_notice(env):
    st = env.store
    assert st.take_quota("user", "u", 2, day="2026-11-05")
    assert st.take_quota("user", "u", 2, day="2026-11-05")
    assert not st.take_quota("user", "u", 2, day="2026-11-05")
    assert st.take_quota("user", "u", 2, day="2026-11-06")
    assert st.notice_once("org/repo", 7, "x") and not st.notice_once("org/repo", 7, "x")


def test_delivery(env):
    assert not env.store.seen_delivery("d")
    assert env.store.record_delivery("d") and not env.store.record_delivery("d")
    item = env.store.get("DELIVERY#d", "DELIVERY")
    assert item["ttl"] - item["received"] == 7 * 86400


def _run(env):
    gh = env.github
    sc = gh.create_issue_comment("org/repo", 7, "Reviewing\n\n<!-- bwr:run=r-p1 -->")
    cr = gh.create_check_run("org/repo", "h" * 40, "Bandwidth Reviewer")
    env.store.put_run("r-p1", repo="org/repo", repo_id=456, installation_id=123, pr=7, head="h" * 40,
                      agents=["security", "blast-radius"], states={"security": "running", "blast-radius": "running"},
                      status_comment_id=sc["id"], check_run_id=cr["id"])
    return sc, cr


def test_progress_renders_full_status_and_skips_stale(env):
    sc, cr = _run(env)
    out = progress.handler({"run_id": "r-p1", "result": {"agent": "security", "status": "ok"}}, None, env.deps)
    assert out["seq"] == 1
    body = env.github.issue_comments[0]["body"]
    assert "security ✓ · blast-radius running" in body and body.rstrip().endswith("<!-- bwr:run=r-p1 -->")
    assert env.github.check_runs[cr["id"]]["status"] == "in_progress"
    assert "security ✓" in env.github.check_runs[cr["id"]]["output"]["summary"]
    # A render with a newer sequence number was already shown: this one is skipped.
    env.store.mark_shown("r-p1", 10)
    out = progress.handler({"run_id": "r-p1", "result": {"agent": "blast-radius", "status": "ok"}}, None, env.deps)
    assert out["skipped"] == "stale"
    assert "blast-radius running" in env.github.issue_comments[0]["body"]
    assert progress.handler({"run_id": "r-p1", "agent": "x", "shadow": True}, None, env.deps)["skipped"] == "shadow"


def test_posted_findings_are_suppressed_only_on_their_own_pr(env):
    st = env.store
    st.put_fingerprint("org/repo", "fp-posted", "posted", pr=2)
    st.put_fingerprint("org/repo", "fp-resolved", "resolved", pr=2)
    st.put_fingerprint("org/repo", "fp-wrong", "dismissed_wrong", pr=2)
    assert st.suppressed("org/repo", 2) == {"fp-posted", "fp-resolved", "fp-wrong"}
    assert st.suppressed("org/repo", 5) == {"fp-wrong"}      # a dismissal holds across the repo; the rest don't
