import base64
import json

from bwr.aws.handlers import ingress
from bwr.github.webhook import sign


def _queued(env, which="commands"):
    s = env.deps.settings
    url = s.commands_queue_url if which == "commands" else s.events_queue_url
    r = env.deps.sqs.receive_message(QueueUrl=url, MaxNumberOfMessages=10, WaitTimeSeconds=0)
    return [json.loads(m["Body"]) for m in r.get("Messages") or []]


def _send(env, name, payload, delivery="d-1", **kw):
    return ingress.handler(env.webhook_event(name, payload, delivery, **kw), None, env.deps)


def test_command_goes_to_commands_queue_and_delivery_recorded(env, comment):
    r = _send(env, "issue_comment", comment("@bandwidth-reviewer review"))
    assert r["statusCode"] == 200 and "commands" in r["body"]
    msgs = _queued(env)
    assert len(msgs) == 1 and msgs[0]["delivery"] == "d-1" and msgs[0]["event"] == "issue_comment"
    assert env.store.seen_delivery("d-1")
    assert env.github.calls == []   # ingress never calls GitHub


def test_bad_signature_is_rejected_first(env, comment):
    ev = env.webhook_event("issue_comment", comment("@bandwidth-reviewer review"), "d-2", secret="wrong")
    assert ingress.handler(ev, None, env.deps)["statusCode"] == 401
    ev = env.webhook_event("issue_comment", comment("@bandwidth-reviewer review"), "d-2")
    ev["body"] = ev["body"].replace("review", "cancel")
    assert ingress.handler(ev, None, env.deps)["statusCode"] == 401
    assert _queued(env) == [] and not env.store.seen_delivery("d-2")


def test_base64_body(env, comment):
    r = _send(env, "issue_comment", comment("@bandwidth-reviewer review"), "d-3", b64=True)
    assert r["statusCode"] == 200 and len(_queued(env)) == 1


def test_previous_secret_accepted(env, comment):
    env.deps.secrets = ["new-secret", "local-webhook-secret"]
    assert _send(env, "issue_comment", comment("@bandwidth-reviewer help"), "d-4")["statusCode"] == 200
    assert len(_queued(env)) == 1


def test_duplicate_delivery_is_queued_once(env, comment):
    _send(env, "issue_comment", comment("@bandwidth-reviewer review"), "dup")
    r = _send(env, "issue_comment", comment("@bandwidth-reviewer review"), "dup")
    assert "duplicate" in r["body"] and len(_queued(env)) == 1


def test_drops_bots_plain_comments_and_edits_but_keeps_near_misses(env, comment):
    bot = comment("@bandwidth-reviewer review", user="bandwidth-reviewer[bot]")
    bot["comment"]["user"]["type"] = "Bot"
    assert "ignored" in _send(env, "issue_comment", bot, "b1")["body"]
    assert "ignored" in _send(env, "issue_comment", comment("LGTM"), "b2")["body"]
    edited = comment("@bandwidth-reviewer review")
    edited["action"] = "edited"
    assert "ignored" in _send(env, "issue_comment", edited, "b3")["body"]
    issue = comment("@bandwidth-reviewer review")
    del issue["issue"]["pull_request"]
    assert "ignored" in _send(env, "issue_comment", issue, "b4")["body"]
    assert "commands" in _send(env, "issue_comment", comment("@bandwidthreviewer review"), "b5")["body"]
    assert len(_queued(env)) == 1
    assert not env.store.seen_delivery("b2")


def test_allowlist(env, comment):
    p = comment("@bandwidth-reviewer review")
    p["installation"]["id"] = 999
    r = _send(env, "issue_comment", p, "a1")
    assert "not allowed" in r["body"] and _queued(env) == []


def test_other_events_route_to_events_queue(env):
    repo = {"id": 456, "full_name": "org/repo", "default_branch": "main"}
    push = {"ref": "refs/heads/main", "after": "a" * 40, "installation": {"id": 123}, "repository": repo}
    assert "events" in _send(env, "push", push, "e1")["body"]
    closed = {"action": "closed", "installation": {"id": 123}, "repository": repo, "pull_request": {"number": 7}}
    assert "events" in _send(env, "pull_request", closed, "e2")["body"]
    opened = {**closed, "action": "opened"}
    assert "ignored" in _send(env, "pull_request", opened, "e3")["body"]
    inst = {"action": "created", "installation": {"id": 555, "account": {"login": "evil"}}, "repositories": []}
    assert "events" in _send(env, "installation", inst, "e4")["body"]   # recorded (and rejected) by Events
    assert len(_queued(env, "events")) == 3 and _queued(env) == []


def test_check_run_buttons_are_commands(env):
    p = {"action": "requested_action", "requested_action": {"identifier": "run_all"}, "installation": {"id": 123},
         "repository": {"id": 456, "full_name": "org/repo"}, "sender": {"login": "octocat", "type": "User"},
         "check_run": {"id": 1, "external_id": "r-1", "pull_requests": [{"number": 7}], "head_sha": "a" * 40}}
    assert "commands" in _send(env, "check_run", p, "c1")["body"]


def test_ping_and_missing_headers(env):
    raw = b"{}"
    ev = {"headers": {"X-Hub-Signature-256": sign(raw, "local-webhook-secret"), "X-GitHub-Event": "ping",
                      "X-GitHub-Delivery": "p"}, "body": raw.decode()}
    assert ingress.handler(ev, None, env.deps)["statusCode"] == 200
    ev["headers"].pop("X-GitHub-Event")
    assert ingress.handler(ev, None, env.deps)["statusCode"] == 400
    ev = {"headers": {"X-Hub-Signature-256": sign(raw, "local-webhook-secret")},
          "body": base64.b64encode(raw).decode(), "isBase64Encoded": True}
    assert ingress.handler(ev, None, env.deps)["statusCode"] == 400
