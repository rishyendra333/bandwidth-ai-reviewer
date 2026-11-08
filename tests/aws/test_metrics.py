"""Custom metrics the alarms watch: published by Dispatcher, Post and Finalizer, and never able to fail a review."""

from bwr.aws import metrics


def _record(env):
    seen: list[dict] = []
    env.deps.metrics_fn = seen.extend
    return seen


def _names(seen, **dims):
    out = []
    for d in seen:
        got = {x["Name"]: x["Value"] for x in d["Dimensions"]}
        if all(got.get(k) == v for k, v in dims.items()) and set(got) == {"Env", *dims}:
            out.append(d["MetricName"])
    return out


def test_a_review_publishes_requested_posted_and_cost(env, comment):
    seen = _record(env)
    res = env.run("issue_comment", comment("@bandwidth-reviewer review"), delivery="m1")
    assert res.executions[res.run_ids[0]]["status"] == "SUCCEEDED"
    env_only = _names(seen)
    assert env_only.count("ReviewsRequested") == 1 and env_only.count("ReviewsPosted") == 1
    assert "AgentCostUsd" in env_only                      # the daily cost alarm's metric (dimension Env only)
    per_agent = _names(seen, Agent="blast-radius")
    assert {"AgentCostUsd", "AgentFindings", "AgentDropped"} <= set(per_agent)
    assert all(d["Dimensions"][0] == {"Name": "Env", "Value": env.deps.settings.env} for d in seen)


def test_a_failed_review_publishes_reviews_failed_and_frees_the_claim_even_if_github_refuses(env, comment,
                                                                                                monkeypatch):
    import bwr.findings

    def boom(*a, **k):
        raise RuntimeError("pipeline bug")
    monkeypatch.setattr(bwr.findings, "aggregate", boom)

    def refuse(*a, **k):
        raise PermissionError("HTTP 403 Resource not accessible by integration")
    monkeypatch.setattr(env.github, "update_issue_comment", refuse)
    seen = _record(env)
    res = env.run("issue_comment", comment("@bandwidth-reviewer review"), delivery="m2")
    (run_id,) = res.run_ids
    assert res.executions[run_id]["status"] == "FAILED"
    assert "ReviewsFailed" in _names(seen)
    run = env.store.get_run(run_id)
    assert env.store.get_claim(run["claim"])["state"] == "failed"   # the next review isn't blocked


def test_publishing_errors_are_swallowed():
    class Broken:
        def put_metric_data(self, **kw):
            raise RuntimeError("no route to CloudWatch")
    metrics.cloudwatch_publisher(lambda: Broken())(metrics.count("ReviewsRequested", "dev"))   # no exception


def test_publisher_batches_and_uses_the_bwr_namespace():
    calls = []

    class CW:
        def put_metric_data(self, **kw):
            calls.append(kw)
    metrics.cloudwatch_publisher(lambda: CW())(metrics.count("ReviewsPosted", "dev") * 1500)
    assert [len(c["MetricData"]) for c in calls] == [1000, 500]
    assert {c["Namespace"] for c in calls} == {"BWR"}
