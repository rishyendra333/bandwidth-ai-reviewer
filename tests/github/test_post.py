from bwr.findings import InlineComment, Review
from bwr.github.fake import FakeGitHub
from bwr.github.post import post_review

REPO, PR, HEAD = "org/repo", 7, "def4567" + "0" * 33
RUN = "r-0000aaaa"


def _inline(path, line, fp, agent="Blast radius", sev="High"):
    return InlineComment(path=path, line=line, fingerprint=fp,
                         body=f"**{sev} · {agent}** — problem at {path}:{line}\n\n<!-- bwr:fp={fp} -->")


def _review(inline, run_id=RUN, summary="## Bandwidth Reviewer · findings"):
    return Review(run_id=run_id, head=HEAD, summary_md=summary, inline=inline)


def _gh(valid=None):
    g = FakeGitHub()
    g.add_pr(REPO, PR, HEAD, "b" * 40, valid_lines=valid)
    return g


def test_posts_one_review_with_marker_commit_and_anchors():
    g = _gh()
    rev = _review([_inline("a.py", 3, "fp1"), InlineComment(path="a.py", line=9, start_line=7, body="multi",
                                                            fingerprint="fp2")])
    res = post_review(g, REPO, PR, rev, RUN, HEAD)
    posted = g.posted_reviews()
    assert len(posted) == 1 and res.inline_posted == 2
    call = g.called("create_review")[0]
    assert call["commit_id"] == HEAD and call["event"] == "COMMENT"
    assert "<!-- bwr:run=r-0000aaaa -->" in call["body"]
    assert call["comments"][0] == {"path": "a.py", "line": 3, "side": "RIGHT", "body": rev.inline[0].body}
    multi = call["comments"][1]
    assert multi["start_line"] == 7 and multi["line"] == 9 and multi["start_side"] == "RIGHT"
    assert "<!-- bwr:fp=fp2 -->" in multi["body"]   # added when the renderer didn't


def test_idempotent_retry_does_not_post_twice():
    g = _gh()
    rev = _review([_inline("a.py", 3, "fp1")])
    first = post_review(g, REPO, PR, rev, RUN, HEAD)
    again = post_review(g, REPO, PR, rev, RUN, HEAD)
    assert again.existing and again.review_id == first.review_id
    assert len(g.posted_reviews()) == 1 and len(g.called("create_review")) == 1


def test_422_bisects_bad_anchors_into_summary():
    g = _gh(valid={"a.py": {1, 2, 3}, "b.py": {10}})
    rev = _review([_inline("a.py", 3, "fp1"), _inline("a.py", 50, "fp2"), _inline("b.py", 10, "fp3"),
                   _inline("c.py", 1, "fp4")])
    res = post_review(g, REPO, PR, rev, RUN, HEAD)
    posted = g.posted_reviews()
    assert len(posted) == 1
    assert sorted((c["path"], c["line"]) for c in posted[0]["comments"]) == [("a.py", 3), ("b.py", 10)]
    assert sorted((c["path"], c["line"]) for c in res.moved_to_summary) == [("a.py", 50), ("c.py", 1)]
    assert "**Not shown inline:**" in posted[0]["body"] and "`a.py:50`" in posted[0]["body"]
    assert posted[0]["body"].rstrip().endswith(f"<!-- bwr:run={RUN} -->")
    assert not [r for r in g.reviews if r["state"] == "PENDING"]   # probes were cleaned up
    assert g.called("delete_pending_review")


def test_422_all_bad_posts_summary_only():
    g = _gh(valid={"a.py": set()})
    res = post_review(g, REPO, PR, _review([_inline("a.py", 3, "fp1"), _inline("a.py", 4, "fp2")]), RUN, HEAD)
    posted = g.posted_reviews()
    assert len(posted) == 1 and posted[0]["comments"] == [] and res.summary_only
    assert "`a.py:3`" in posted[0]["body"] and "`a.py:4`" in posted[0]["body"]


def test_no_inline_posts_summary():
    g = _gh()
    res = post_review(g, REPO, PR, _review([], summary="No issues found by security on `def4567`"), RUN, HEAD)
    assert res.review_id and g.posted_reviews()[0]["body"].startswith("No issues found")


def test_supersedes_only_with_previous_same_agentset():
    g = _gh()
    first = post_review(g, REPO, PR, _review([], run_id="r-1"), "r-1", "a" * 40)
    second = post_review(g, REPO, PR, _review([], run_id="r-2"), "r-2", HEAD,
                         previous={"review_id": first.review_id, "head": "a" * 40})
    assert second.superseded == first.review_id
    old = next(r for r in g.reviews if r["id"] == first.review_id)
    assert old["body"].startswith("Superseded by the review of `def4567`.")
    third = post_review(g, REPO, PR, _review([], run_id="r-3"), "r-3", HEAD, previous=None)
    assert third.superseded is None and len(g.called("update_review")) == 1


def test_resolves_fixed_threads_only_for_agents_that_ran():
    g = _gh()
    post_review(g, REPO, PR, _review([_inline("a.py", 1, "fpBR", "Blast radius"),
                                      _inline("a.py", 2, "fpSEC", "Security"),
                                      _inline("a.py", 3, "fpKEEP", "Blast radius")], run_id="r-1"), "r-1", "a" * 40)
    # A human's own thread with a marker-like body is never touched.
    g.add_review_comment(REPO, PR, "**High · Blast radius** — x\n<!-- bwr:fp=fpHUMAN -->", user="octocat")
    res = post_review(g, REPO, PR, _review([], run_id="r-2"), "r-2", HEAD, agents_ran=["blast-radius"],
                      full_fingerprints={"fpKEEP"}, bot_login=g.bot_login)
    assert res.resolved == ["fpBR"]
    replies = g.called("reply_review_comment")
    assert len(replies) == 1 and replies[0]["body"] == "Fixed in `def4567`."
    assert len(g.resolved_threads) == 1


def test_fp_agents_map_decides_the_agent():
    g = _gh()
    post_review(g, REPO, PR, _review([InlineComment(path="a.py", line=1, body="plain\n<!-- bwr:fp=fpX -->",
                                                    fingerprint="fpX")], run_id="r-1"), "r-1", "a" * 40)
    res = post_review(g, REPO, PR, _review([], run_id="r-2"), "r-2", HEAD, agents_ran=["security"],
                      full_fingerprints=set(), fp_agents={"fpX": "tests"})
    assert res.resolved == []
    res = post_review(g, REPO, PR, _review([], run_id="r-3"), "r-3", HEAD, agents_ran=["tests"],
                      full_fingerprints=set(), fp_agents={"fpX": "tests"})
    assert res.resolved == ["fpX"]
