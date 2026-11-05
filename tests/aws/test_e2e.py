"""The whole product, offline: webhook → review posted, using the real blast-radius agent without a model."""

import json

import pytest

MARK = "<!-- bwr:run="


def _assert_one_good_review(env, res):
    gh = env.github
    assert len(res.run_ids) == 1
    run_id = res.run_ids[0]
    assert res.executions[run_id]["status"] == "SUCCEEDED", res.executions[run_id].get("error")
    reviews = gh.posted_reviews()
    assert len(reviews) == 1
    review = reviews[0]
    assert review["commit_id"] == gh.prs[("org/repo", 7)]["head"]["sha"]
    assert f"{MARK}{run_id} -->" in review["body"]
    inline = review["comments"]
    assert len(inline) >= 1
    assert any(c["path"] == "app/pricing.py" and c["side"] == "RIGHT" for c in inline)
    assert all("bwr:fp=" in c["body"] for c in inline)
    # One status comment: created at start, then edited (progress, done).
    status = gh.status_comments()
    assert len(status) == 1
    assert status[0]["edits"][0].startswith("Reviewing `")
    assert status[0]["body"].startswith("Review posted: ") and "[review](" in status[0]["body"]
    assert f"{MARK}{run_id} -->" in status[0]["body"]
    # Check run completed, never failure.
    (check,) = gh.check_runs.values()
    assert check["status"] == "completed" and check["conclusion"] in ("success", "neutral")
    assert check["external_id"] == run_id
    # No reactions, no tokens anywhere in what was sent.
    assert not [n for n, _ in gh.calls if "reaction" in n and n != "review_comment_reactions"]
    assert "local-token" not in json.dumps(gh.calls, default=str)
    # Run bookkeeping
    claim = env.store.get_claim(env.store.get_run(run_id)["claim"])
    assert claim["state"] == "done" and claim["review_url"]
    assert {i["state"] for i in env.store.fingerprints("org/repo").values()} == {"posted"}
    return run_id


def test_end_to_end_with_stand_in_aggregate(env, comment, fake_agg):
    res = env.run("issue_comment", comment("@bandwidth-reviewer review"))
    run_id = _assert_one_good_review(env, res)
    assert res.reviews[run_id]["inline"]
    assert res.contracts[run_id]["schema"] == "bwr.review/v1"


def test_end_to_end_with_real_findings_pipeline(env, comment):
    try:
        from bwr.findings import pipeline
        if "NotImplementedError" in open(pipeline.__file__).read():
            pytest.skip("findings pipeline not implemented yet")
    except ImportError:
        pytest.skip("findings pipeline missing")
    res = env.run("issue_comment", comment("@bandwidth-reviewer review"))
    run_id = _assert_one_good_review(env, res)
    contract = res.contracts[run_id]
    assert contract["schema"] == "bwr.review/v1" and contract["findings"]
    assert env.github.posted_reviews()[0]["body"].startswith("## Bandwidth Reviewer")


def test_state_machine_payloads_hold_no_code_or_tokens(env, comment, fake_agg):
    res = env.run("issue_comment", comment("@bandwidth-reviewer review"))
    (run_id,) = res.run_ids
    out = json.dumps(res.executions[run_id]["output"])
    assert "local-token" not in out
    assert "return n * 3" not in out      # code never travels through Step Functions state
    assert "findings" not in json.dumps(res.executions[run_id]["output"]["aggregate"])
