import json

from bwr.aws.handlers import dispatcher


def _msg(event, payload, delivery):
    return {"delivery": delivery, "event": event, "payload": payload}


def _replies(gh):
    return [c["body"] for c in gh.issue_comments if "bwr:run=" not in c["body"]]


def test_same_delivery_twice_does_nothing_more(env, comment, fake_agg):
    env.run("issue_comment", comment("@bandwidth-reviewer review"), delivery="d-1")
    res = env.run("issue_comment", comment("@bandwidth-reviewer review"), delivery="d-1")
    assert "duplicate" in res.ingress[0]["body"] and res.run_ids == []
    assert len(env.github.posted_reviews()) == 1


def test_sqs_redelivery_is_idempotent(env, comment):
    msg = _msg("issue_comment", comment("@bandwidth-reviewer review"), "d-redeliver")
    assert dispatcher.process(msg, env.deps) == "started"
    assert dispatcher.process(msg, env.deps) == "started"   # crash-and-retry: same run, nothing doubled
    assert len(env.github.status_comments()) == 1
    assert len(env.github.check_runs) == 1
    assert len(env.sfn.executions) == 1
    run_id = next(iter(env.sfn.executions))
    ex = env.sfn.executions[run_id]["input"]
    assert ex["run_id"] == run_id and ex["agents"] == ["blast-radius"] and ex["pr"] == 7
    assert set(ex) >= {"installation_id", "repo", "repo_id", "head_sha", "run_all", "full", "requested_by",
                       "status_comment_id", "check_run_id", "trigger_comment_id"}
    assert "token" not in json.dumps(ex).lower()


def test_already_reviewed_links_to_review_and_full_reruns(env, comment, fake_agg):
    env.run("issue_comment", comment("@bandwidth-reviewer review"), delivery="d-1")
    url = env.github.posted_reviews()[0]["html_url"]
    res = env.run("issue_comment", comment("@bandwidth-reviewer review", comment_id=2), delivery="d-2")
    assert res.run_ids == []
    assert any("was already reviewed by blast-radius" in r and url in r for r in _replies(env.github))
    res = env.run("issue_comment", comment("@bandwidth-reviewer review --full", comment_id=3), delivery="d-3")
    assert len(res.run_ids) == 1 and res.executions[res.run_ids[0]]["status"] == "SUCCEEDED"
    # The earlier status comment is hidden; the earlier summary is superseded (same agent set).
    first, second = env.github.status_comments()
    assert first["minimized"] == "OUTDATED" and not second["minimized"]
    reviews = env.github.posted_reviews()
    assert len(reviews) == 2 and reviews[0]["body"].startswith("Superseded by the review of `")
    # Every review analyzes the whole PR; the finding posted before is not posted again.
    assert reviews[1]["comments"] == []


def test_review_all_on_reviewed_commit_runs_nothing_new(env, comment, fake_agg):
    env.run("issue_comment", comment("@bandwidth-reviewer review"), delivery="d-1")
    res = env.run("issue_comment", comment("@bandwidth-reviewer review all"), delivery="d-2")
    assert res.run_ids == [] and any("already reviewed" in r for r in _replies(env.github))


def test_no_write_access_replies_once_per_pr(env, comment):
    env.run("issue_comment", comment("@bandwidth-reviewer review", user="stranger"), delivery="x1")
    env.run("issue_comment", comment("@bandwidth-reviewer review", user="stranger"), delivery="x2")
    assert _replies(env.github) == ["Only people with write access to this repo can request reviews."]
    assert env.sfn.executions == {}


def test_skip_rules_and_kill_switch(env, comment):
    pr = env.github.prs[("org/repo", 7)]
    pr["labels"] = [{"name": "bandwidth-reviewer:skip"}]
    env.run("issue_comment", comment("@bandwidth-reviewer review"), delivery="s1")
    pr["labels"], pr["state"] = [], "closed"
    env.run("issue_comment", comment("@bandwidth-reviewer review"), delivery="s2")
    pr["state"] = "open"
    env.deps.flags_fn = lambda: {"kill_switch": True, "default_agents": ["blast-radius"]}
    env.run("issue_comment", comment("@bandwidth-reviewer review"), delivery="s3")
    r = _replies(env.github)
    assert "`bandwidth-reviewer:skip` label" in r[0] and "closed" in r[1] and "paused by the platform team" in r[2]
    assert env.sfn.executions == {}


def test_quota(env, comment, fake_agg):
    from bwr.aws.flags import merge
    env.deps.flags_fn = lambda: merge({"default_agents": ["blast-radius"], "quotas": {"per_user_daily": 1}})
    env.run("issue_comment", comment("@bandwidth-reviewer review"), delivery="q1")
    env.run("issue_comment", comment("@bandwidth-reviewer review --full"), delivery="q2")
    assert "your daily review quota is used; resets 00:00 UTC" in _replies(env.github)[-1]
    assert len(env.sfn.executions) == 1


def test_unknown_agent_suggestion(env, comment, fake_agg):
    env.run("issue_comment", comment("@bandwidth-reviewer review blast-radus"), delivery="u1")
    assert "Did you mean `blast-radius`?" in _replies(env.github)[-1] and env.sfn.executions == {}
    env.run("issue_comment", comment("@bandwidth-reviewer review impact blast-radus"), delivery="u2")
    status = env.github.status_comments()[0]
    assert "I don't know `blast-radus`. Did you mean `blast-radius`?" in status["edits"][0]


def test_help_status_learn_near_miss_invalid(env, comment):
    env.run("issue_comment", comment("@bandwidth-reviewer help"), delivery="h1")
    env.run("issue_comment", comment("@bandwidth-reviewer status"), delivery="h2")
    env.run("issue_comment", comment("@bandwidth-reviewer learn"), delivery="h3")
    env.run("issue_comment", comment("@bandwidth-review review"), delivery="h4")
    env.run("issue_comment", comment("@bandwidth-reviewer reveiw"), delivery="h5")
    help_, status, learn, near, invalid = _replies(env.github)
    assert "**Bandwidth Reviewer commands**" in help_ and "| `blast-radius` | `impact` |" in help_
    assert "Default agents: blast-radius" in status and "blast-radius 1.2.0" in status
    assert "conventions.md" in learn and env.invoked[0][0] == "bwr-learner"
    assert env.invoked[0][1]["repo"] == "org/repo"
    assert near.startswith("I respond to `@bandwidth-reviewer`.")
    assert "Did you mean `@bandwidth-reviewer review`?" in invalid


def test_cancel_stops_execution_and_finalizer_reports(env, comment):
    from bwr.aws.local import LocalResult
    from bwr.aws.handlers import ingress
    ingress.handler(env.webhook_event("issue_comment", comment("@bandwidth-reviewer review"), "c1"), None, env.deps)
    res = LocalResult()
    env.drain(res)                                     # dispatched, not executed yet
    ingress.handler(env.webhook_event("issue_comment", comment("@bandwidth-reviewer cancel"), "c2"), None, env.deps)
    env.drain(res)
    run_id = next(iter(env.sfn.executions))
    assert env.sfn.executions[run_id]["status"] == "ABORTED"
    assert any("Stopping the review of `" in r and run_id in r for r in _replies(env.github))
    env.run_executions(res)
    status = env.github.status_comments()[0]["body"]
    assert status.startswith(f"Review didn't finish: it was cancelled (run `{run_id}`).")
    (check,) = env.github.check_runs.values()
    assert check["conclusion"] == "neutral"
    claim = env.store.get_claim(env.store.get_run(run_id)["claim"])
    assert claim["state"] == "failed"
    assert env.github.posted_reviews() == []
    # The claim is free: a new request runs.
    res = env.run("issue_comment", comment("@bandwidth-reviewer cancel"), delivery="c3")
    assert "Nothing is running" in _replies(env.github)[-1]


def _thread_reply(env, parent_id, body, user="reviewer2", pr_author="octocat"):
    return {"action": "created", "installation": {"id": 123}, "repository": {"id": 456, "full_name": "org/repo"},
            "pull_request": {"number": 7, "user": {"login": pr_author}},
            "comment": {"id": 9999, "body": body, "in_reply_to_id": parent_id, "user": {"login": user, "type": "User"}},
            "sender": {"login": user, "type": "User"}}


def test_dismiss_records_replies_once_resolves_and_suppresses(env, comment, fake_agg):
    env.run("issue_comment", comment("@bandwidth-reviewer review"), delivery="r1")
    bot_comment = env.github.posted_reviews()[0]["comments"][0]
    env.run("pull_request_review_comment",
            _thread_reply(env, bot_comment["id"], "@bandwidth-reviewer dismiss wrong cost is validated upstream"),
            delivery="r2")
    fp = bot_comment["body"].split("bwr:fp=")[1].split(" ")[0].split("-->")[0].strip()
    item = env.store.fingerprints("org/repo")[fp]
    assert item["state"] == "dismissed_wrong" and item["by"] == "reviewer2"
    assert item["reason"] == "cost is validated upstream"
    replies = env.github.called("reply_review_comment")
    assert replies[-1]["body"].startswith("Got it: marked wrong")
    assert f"PRRT_{bot_comment['id']}" in env.github.resolved_threads
    assert [f["signal"] for f in env.store.feedback("org/repo")] == ["dismiss_wrong"]
    # Not posted again in a re-review.
    env.run("issue_comment", comment("@bandwidth-reviewer review --full"), delivery="r3")
    assert env.github.posted_reviews()[-1]["comments"] == []


def test_pr_author_cannot_dismiss_security_on_own_pr(env):
    rev = env.github.create_review("org/repo", 7, "a" * 40, "x", [
        {"path": "app/api.py", "line": 5, "side": "RIGHT",
         "body": "**High · Security** — SQL built from strings\n\n<!-- bwr:fp=secfp1 -->"}])
    parent = rev["comments"][0]["id"]
    env.run("pull_request_review_comment",
            _thread_reply(env, parent, "@bandwidth-reviewer dismiss wontfix", user="octocat"), delivery="sx")
    assert env.github.called("reply_review_comment")[-1]["body"].startswith("PR authors can't dismiss security")
    assert "secfp1" not in env.store.fingerprints("org/repo")
    env.run("pull_request_review_comment",
            _thread_reply(env, parent, "@bandwidth-reviewer dismiss wontfix", user="lead"), delivery="sy")
    assert env.store.fingerprints("org/repo")["secfp1"]["state"] == "dismissed_wontfix"


def test_dismiss_outside_a_thread(env, comment):
    env.run("issue_comment", comment("@bandwidth-reviewer dismiss wrong"), delivery="dz")
    assert "in that finding's thread" in _replies(env.github)[-1]


def test_check_run_rerun_and_buttons(env, comment, fake_agg):
    env.run("issue_comment", comment("@bandwidth-reviewer review"), delivery="k1")
    (run_id,) = env.sfn.executions
    cr = next(iter(env.github.check_runs.values()))

    def check_event(action, ident=None):
        p = {"action": action, "installation": {"id": 123}, "repository": {"id": 456, "full_name": "org/repo"},
             "sender": {"login": "octocat", "type": "User"},
             "check_run": {"id": cr["id"], "external_id": run_id, "pull_requests": [{"number": 7}],
                           "head_sha": cr["head_sha"]}}
        if ident:
            p["requested_action"] = {"identifier": ident}
        return p
    res = env.run("check_run", check_event("rerequested"), delivery="k2")
    assert len(res.run_ids) == 1
    assert env.sfn.executions[res.run_ids[0]]["input"]["agents"] == ["blast-radius"]
    assert env.sfn.executions[res.run_ids[0]]["input"]["full"] is True
    res = env.run("check_run", check_event("requested_action", "retry_failed"), delivery="k3")
    assert len(res.run_ids) == 1
    res = env.run("check_run", check_event("requested_action", "run_all"), delivery="k4")
    assert res.run_ids == []   # every agent already reviewed this commit



def test_review_already_running(env, comment):
    assert dispatcher.process(_msg("issue_comment", comment("@bandwidth-reviewer review"), "ar1"), env.deps) == \
        "started"
    out = dispatcher.process(_msg("issue_comment", comment("@bandwidth-reviewer review", comment_id=2), "ar2"),
                             env.deps)
    assert out == "already_running"
    assert _replies(env.github)[-1].startswith("Already reviewing `") and "cancel` stops it." in \
        _replies(env.github)[-1]
    assert len(env.sfn.executions) == 1
