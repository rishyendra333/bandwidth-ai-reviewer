import pytest


def test_failure_midway_is_reported_by_the_finalizer(env, comment, monkeypatch):
    import bwr.findings

    def boom(*a, **k):
        raise RuntimeError("pipeline bug")
    monkeypatch.setattr(bwr.findings, "aggregate", boom)
    res = env.run("issue_comment", comment("@bandwidth-reviewer review"), delivery="f1")
    (run_id,) = res.run_ids
    assert res.executions[run_id]["status"] == "FAILED"
    status = env.github.status_comments()[0]["body"]
    assert status.startswith(f"Review didn't finish: internal error (run `{run_id}`).")
    assert status.rstrip().endswith(f"<!-- bwr:run={run_id} -->")
    (check,) = env.github.check_runs.values()
    assert check["status"] == "completed" and check["conclusion"] == "neutral"
    assert [a["identifier"] for a in check["actions"]] == ["retry_failed", "run_all"]
    assert env.github.posted_reviews() == []           # nothing half-posted
    run = env.store.get_run(run_id)
    assert run["terminal"] and run["phase"] == "failed"
    assert env.store.get_claim(run["claim"])["state"] == "failed"
    # A late progress update can't overwrite the terminal status.
    from bwr.aws.handlers import progress
    out = progress.handler({"run_id": run_id, "result": {"agent": "blast-radius", "status": "ok"}}, None, env.deps)
    assert out["skipped"] == "terminal"
    assert env.github.status_comments()[0]["body"] == status
    # The claim is free again: the same request can run.
    monkeypatch.undo()
    res = env.run("issue_comment", comment("@bandwidth-reviewer review"), delivery="f2")
    assert res.executions[res.run_ids[0]]["status"] == "SUCCEEDED"


def test_force_pushed_head(env, comment):
    env.github.merge_bases.clear()     # compare → 404: the commit is gone
    res = env.run("issue_comment", comment("@bandwidth-reviewer review"), delivery="fp")
    (run_id,) = res.run_ids
    status = env.github.status_comments()[0]["body"]
    assert "was force-pushed away; comment again to review the new head." in status


def test_agent_crash_posts_the_rest_as_partial(env, comment, fake_agg, monkeypatch):
    from bwr.aws.handlers import agent

    def crash(*a, **k):
        raise MemoryError("oom")
    monkeypatch.setattr(agent, "run_one", crash)
    res = env.run("issue_comment", comment("@bandwidth-reviewer review"), delivery="ac")
    (run_id,) = res.run_ids
    assert res.executions[run_id]["status"] == "SUCCEEDED"
    status = env.github.status_comments()[0]["body"]
    assert status.startswith(f"Review didn't finish: blast-radius didn't finish (run `{run_id}`)")
    (check,) = env.github.check_runs.values()
    assert check["conclusion"] == "neutral"
    assert len(env.github.posted_reviews()) == 1


@pytest.mark.parametrize("status,reason", [("TIMED_OUT", "it timed out"), ("ABORTED", "it was cancelled")])
def test_finalizer_reasons(env, comment, status, reason):
    from bwr.aws.handlers import finalizer, ingress
    from bwr.aws.local import LocalResult
    ingress.handler(env.webhook_event("issue_comment", comment("@bandwidth-reviewer review"), "t1"), None, env.deps)
    env.drain(LocalResult())
    (run_id,) = env.sfn.executions
    out = finalizer.handler({"detail": {"status": status, "name": run_id}}, None, env.deps)
    assert out["reason"] == reason
    assert reason in env.github.status_comments()[0]["body"]
    assert finalizer.handler({"detail": {"status": "SUCCEEDED", "name": run_id}}, None, env.deps)["skipped"]
