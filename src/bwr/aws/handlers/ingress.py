"""Ingress λ (spec 4.3 step 1): API Gateway HTTP API `POST /webhook`.

1. Verify `X-Hub-Signature-256` first, over the raw (base64-decoded when `isBase64Encoded`) body.
2. Route: command-bearing events → commands queue; indexing / feedback / install events → events queue.
3. Drop bots, comments that are neither a command nor a near-miss mention, and non-allowlisted installations.
4. Record the delivery ID only after SendMessage succeeded. Return 200 quickly. Never call GitHub.
"""

from __future__ import annotations

import base64
import json

from ...github.commands import parse_command
from ...github.webhook import verify_signature
from ..deps import Deps, get_deps
from ._common import extract_trigger, log

EVENT_ACTIONS = {
    "push": None,                                   # any (filtered to the default branch by Events)
    "pull_request": {"closed"},
    "pull_request_review_thread": {"resolved"},
    "installation": None,
    "installation_repositories": None,
}
MAX_MESSAGE = 250_000


def _resp(status: int, msg: str) -> dict:
    return {"statusCode": status, "headers": {"content-type": "application/json"}, "body": json.dumps({"msg": msg})}


def _raw_body(event: dict) -> bytes:
    body = event.get("body") or ""
    if event.get("isBase64Encoded"):
        return base64.b64decode(body)
    return body.encode("utf-8") if isinstance(body, str) else bytes(body)


def _slim(payload: dict) -> dict:
    """Keep the SQS message under its size limit: long text that a handler doesn't need is dropped."""
    p = dict(payload)
    for k in ("pull_request", "issue"):
        if isinstance(p.get(k), dict):
            p[k] = {kk: vv for kk, vv in p[k].items() if kk != "body"}
    if isinstance(p.get("repository"), dict):
        r = p["repository"]
        p["repository"] = {k: r.get(k) for k in ("id", "full_name", "default_branch", "html_url", "clone_url",
                                                  "owner", "private")}
    p.pop("commits", None)
    return p


def classify(event_name: str, payload: dict, trigger: str) -> str | None:
    """"commands", "events" or None (dropped)."""
    if event_name in EVENT_ACTIONS:
        allowed = EVENT_ACTIONS[event_name]
        return "events" if allowed is None or payload.get("action") in allowed else None
    t = extract_trigger(event_name, payload)
    if t is None or t.bot:
        return None
    if t.kind == "check_run":
        return "commands"
    if not t.is_pr:
        return None
    return "commands" if parse_command(t.body, trigger) is not None else None


def handler(event, context=None, deps: Deps | None = None):
    deps = deps or get_deps()
    s = deps.settings
    headers = {str(k).lower(): v for k, v in (event.get("headers") or {}).items()}
    raw = _raw_body(event)
    if not verify_signature(raw, headers.get("x-hub-signature-256"), deps.webhook_secrets()):
        return _resp(401, "bad signature")
    name, delivery = headers.get("x-github-event", ""), headers.get("x-github-delivery", "")
    if not name or not delivery:
        return _resp(400, "missing event headers")
    if name == "ping":
        return _resp(200, "pong")
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        return _resp(400, "body is not JSON")
    queue = classify(name, payload, s.trigger)
    if queue is None:
        return _resp(200, "ignored")
    inst = (payload.get("installation") or {}).get("id")
    if not name.startswith("installation") and not s.installation_allowed(inst):
        log.warning("delivery %s from installation %s: not on the allowlist", delivery, inst)
        return _resp(200, "installation not allowed")
    if deps.store.seen_delivery(delivery):
        return _resp(200, "duplicate")
    msg = {"delivery": delivery, "event": name, "payload": payload}
    body = json.dumps(msg)
    if len(body) > MAX_MESSAGE:
        msg["payload"] = _slim(payload)
        body = json.dumps(msg)
    url = s.commands_queue_url if queue == "commands" else s.events_queue_url
    deps.sqs.send_message(QueueUrl=url, MessageBody=body)
    deps.store.record_delivery(delivery)
    return _resp(200, f"queued: {queue}")
