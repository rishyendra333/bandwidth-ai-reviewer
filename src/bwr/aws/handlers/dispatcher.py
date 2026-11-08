"""Dispatcher λ (spec 4.3 step 2): SQS commands queue → one review execution, or a reply.

For `review`: run_id from the delivery ID · write-access check · skip rules (closed PR, skip label) · AppConfig
kill switch / paused orgs and agents / default set · quotas · conditional claim on `repo#pr#head#agentset` · status
comment with the run marker (found again on retry) · earlier status comments minimized · check run ·
`StartExecution(name=run_id)` (ExecutionAlreadyExists = success) · claim `running`.

Also: cancel, status, help, learn, dismiss, near-miss replies, and the check run's Re-run / action buttons.
"""

from __future__ import annotations

import json

from ...github import status as st
from ...github.commands import Command, parse_command
from ...github.post import agent_of_comment
from ...models import RepoConfig
from ...registry import route
from .. import metrics
from ..deps import Deps, get_deps
from ..store import agentset, claim_key
from ._common import Trigger, execution_arn, extract_trigger, log, reply, run_id_for, sqs_messages

SKIP_LABEL = "bandwidth-reviewer:skip"


def handler(event, context=None, deps: Deps | None = None):
    deps = deps or get_deps()
    failures = []
    for message_id, msg in sqs_messages(event):
        try:
            process(msg, deps)
        except Exception as e:   # noqa: BLE001 - retried by SQS; idempotent by run_id
            log.error("dispatch of delivery %s failed: %s", msg.get("delivery"), type(e).__name__)
            failures.append({"itemIdentifier": message_id})
    return {"batchItemFailures": failures}


def process(msg: dict, deps: Deps) -> str:
    s = deps.settings
    t = extract_trigger(msg.get("event", ""), msg.get("payload") or {})
    if t is None or t.bot:
        return "ignored"
    if not s.installation_allowed(t.installation_id):
        return "not_allowed"
    run_id = run_id_for(msg["delivery"])
    reg = deps.registry()
    gh = deps.github(t.installation_id, t.repo_id)

    if t.kind == "check_run":
        cmd, t = _check_run_command(t, deps)
        if cmd is None:
            return "ignored"
    else:
        cmd = parse_command(t.body, s.trigger, reg)
        if cmd is None:
            return "ignored"
    if not t.is_pr or t.pr is None:
        return "ignored"
    if not gh.has_write(t.repo, t.user):
        if deps.store.notice_once(t.repo, t.pr, f"no_access:{t.user}"):
            reply(gh, t, st.message("no_access", s.trigger))
        return "no_access"
    if cmd.kind == "near_miss":
        reply(gh, t, st.message("near_miss", s.trigger))
        return "near_miss"
    if cmd.kind == "invalid":
        reply(gh, t, cmd.error)
        return "invalid"
    if cmd.kind == "help":
        reply(gh, t, st.help_text(reg, s.trigger))
        return "help"
    if cmd.kind == "status":
        return _status(gh, t, reg, deps)
    if cmd.kind == "learn":
        deps.invoke(s.learner_function, {"installation_id": t.installation_id, "repo": t.repo,
                                         "repo_id": t.repo_id, "pr": t.pr, "requested_by": t.user})
        reply(gh, t, st.message("learn_started", s.trigger))
        return "learn"
    if cmd.kind == "cancel":
        return _cancel(gh, t, deps)
    if cmd.kind == "dismiss":
        return _dismiss(gh, t, cmd, deps)
    return review(gh, t, cmd, run_id, reg, deps)


# ---------- review ----------

def review(gh, t: Trigger, cmd: Command, run_id: str, reg, deps: Deps) -> str:
    s, store = deps.settings, deps.store
    pr = gh.get_pr(t.repo, t.pr)
    if pr.get("state") != "open":
        reply(gh, t, st.message("pr_closed", s.trigger))
        return "closed"
    if any(lb.get("name") == SKIP_LABEL for lb in pr.get("labels") or []):
        reply(gh, t, st.message("skip_label", s.trigger))
        return "skip_label"
    flags = deps.flags()
    owner = t.repo.split("/")[0]
    if flags.get("kill_switch") or owner in (flags.get("paused_orgs") or []):
        reply(gh, t, st.message("paused", s.trigger))
        return "paused"
    head = pr["head"]["sha"]
    rt = route(reg, cmd.agents or None, RepoConfig(), default_set=flags.get("default_agents"),
               paused=set(flags.get("paused_agents") or []), run_all=cmd.run_all)
    unknown = {**cmd.unknown, **rt.unknown}
    selected, not_run = list(rt.selected), dict(rt.not_run)
    if cmd.unknown and not cmd.agents and not cmd.run_all:
        selected = []   # only unknown names were typed: say so instead of running the default set
    if cmd.run_all and not cmd.full:
        done = store.reviewed_agents(t.repo, t.pr, head)
        remaining = [a for a in selected if a not in done]
        if selected and not remaining:
            last = store.pr_record(t.repo, t.pr, f"HEAD#{head}") or {}
            _already_reviewed(gh, t, head, selected, last.get("review_url"), s.trigger)
            return "already_reviewed"
        selected = remaining
    if not selected:
        why = "; ".join(st.unknown_lines(unknown, reg.names) + [f"{a}: {r}" for a, r in not_run.items()])
        reply(gh, t, st.message("no_agents", s.trigger, why=why.rstrip(".") or "no agents are enabled"))
        return "no_agents"

    key = claim_key(t.repo, t.pr, head, selected)
    run = store.get_run(run_id)
    if run is None:
        limits = flags.get("quotas") or {}
        for scope, ident, lim in (("user", t.user, limits.get("per_user_daily", 30)),
                                  ("repo", t.repo, limits.get("per_repo_daily", 100)),
                                  ("org", owner, limits.get("per_org_daily", 1000))):
            if not store.take_quota(scope, ident, lim):
                reply(gh, t, st.message(f"quota_{scope}", s.trigger))
                return "quota"
    ok, existing = store.claim(key, run_id, overwrite_done=cmd.full, repo=t.repo, pr=t.pr, head=head)
    if not ok:
        state = (existing or {}).get("state")
        if state == "done":
            _already_reviewed(gh, t, head, selected, existing.get("review_url"), s.trigger)
            return "already_reviewed"
        reply(gh, t, st.message("already_running", s.trigger, head=head, ago=st.ago(existing.get("started"),
                                                                                       deps.clock())))
        return "already_running"

    status_id = check_id = None
    try:
        if run:
            status_id, check_id = run.get("status_comment_id"), run.get("check_run_id")
        text = st.started(run_id, head, selected, unknown, not_run, known=reg.names)
        comments = gh.list_issue_comments(t.repo, t.pr)
        marker = st.run_marker(run_id)
        mine = next((c for c in comments if marker in (c.get("body") or "")), None)
        if mine:
            status_id = mine["id"]
        elif not status_id:
            status_id = gh.create_issue_comment(t.repo, t.pr, text)["id"]
        for c in comments:   # one status comment per request: hide the earlier ones
            rid = st.parse_run_marker(c.get("body"))
            login = ((c.get("user") or {}).get("login") or "")
            if rid and rid != run_id and login == s.bot_login and c.get("node_id"):
                try:
                    gh.minimize_comment(c["node_id"], "OUTDATED")
                except Exception:   # noqa: BLE001 - cosmetic
                    log.warning("couldn't minimize an earlier status comment")
        if not check_id:
            check_id = gh.create_check_run(t.repo, head, st.CHECK_NAME, status="in_progress",
                                           output=st.check_output(text), external_id=run_id)["id"]
        store.set_claim(key, status_comment_id=status_id, check_run_id=check_id)
        if run is None:
            store.put_run(run_id, claim=key, repo=t.repo, repo_id=t.repo_id, installation_id=t.installation_id,
                          pr=t.pr, head=head, agents=selected, states={a: "queued" for a in selected},
                          unknown=unknown, not_run=not_run, status_comment_id=status_id, check_run_id=check_id,
                          requested_by=t.user, agentset=agentset(selected), full=cmd.full, run_all=cmd.run_all)
        execution_input = {
            "run_id": run_id, "installation_id": t.installation_id, "repo": t.repo, "repo_id": t.repo_id,
            "pr": t.pr, "head_sha": head, "agents": selected, "run_all": cmd.run_all, "full": cmd.full,
            "default_request": not cmd.agents and not cmd.run_all, "requested_by": t.user,
            "status_comment_id": status_id, "check_run_id": check_id, "trigger_comment_id": t.comment_id}
        try:
            deps.sfn.start_execution(stateMachineArn=s.state_machine_arn, name=run_id,
                                     input=json.dumps(execution_input))
        except Exception as e:   # noqa: BLE001
            if "ExecutionAlreadyExists" not in (getattr(e, "response", {}).get("Error", {}).get("Code", "")
                                                + type(e).__name__):
                raise
        store.set_claim(key, state="running", expect_run=run_id)
        store.put_pr_record(t.repo, t.pr, f"RUN#{run_id}", ttl_days=2, run_id=run_id, head=head, state="running",
                            agents=selected)
        deps.metrics(metrics.count("ReviewsRequested", s.env))
        return "started"
    except Exception:
        log.exception("dispatch failed for run %s", run_id)
        store.free_claim(key, run_id)
        body = st.couldnt_start("internal", run_id, s.trigger)
        try:
            if status_id:
                gh.update_issue_comment(t.repo, status_id, body)
            else:
                gh.create_issue_comment(t.repo, t.pr, body)
            if check_id:
                gh.update_check_run(t.repo, check_id, conclusion="neutral", output=st.check_output(body))
        except Exception:   # noqa: BLE001
            log.warning("couldn't report the internal error for run %s", run_id)
        return "error"


def _already_reviewed(gh, t: Trigger, head: str, agents: list[str], url: str | None, trigger: str) -> None:
    if url:
        reply(gh, t, st.message("already_reviewed", trigger, head=head, agents=st.join_agents(agents), url=url))
    else:
        reply(gh, t, st.message("already_reviewed_nolink", trigger, head=head, agents=st.join_agents(agents)))


def _check_run_command(t: Trigger, deps: Deps) -> tuple[Command | None, Trigger]:
    """Re-run (`rerequested`): same agents, current head. "Retry failed agents" / "Run all agents" buttons."""
    prior = deps.store.get_run(t.check_run.get("external_id") or "") if t.check_run.get("external_id") else None
    if t.pr is None and prior:
        t.pr = prior.get("pr")
    if t.pr is None:
        return None, t
    agents = list((prior or {}).get("agents") or [])
    if t.action == "requested_action" and t.requested_action == "run_all":
        return Command(kind="review", run_all=True), t
    if t.action == "requested_action" and t.requested_action == "retry_failed":
        states = (prior or {}).get("states") or {}
        failed = [a for a in agents if states.get(a) in st.FAILED] or agents
        return Command(kind="review", agents=failed, full=True), t
    return Command(kind="review", agents=agents, full=True), t


# ---------- other commands ----------

def _status(gh, t: Trigger, reg, deps: Deps) -> str:
    store = deps.store
    idx = store.get_index(t.repo) or {}
    setup = {**(store.get_setup(t.repo) or {}), "indexed_sha": idx.get("sha")}
    last = store.pr_record(t.repo, t.pr, "LAST")
    if last and isinstance(last.get("agents"), list):
        last["agents"] = st.join_agents(last["agents"])
    default = deps.flags().get("default_agents") or "all"
    body = st.status_report(setup, list(reg.names) if default == "all" else default, reg, last,
                            store.active_runs(t.repo, t.pr))
    reply(gh, t, body)
    return "status"


def _cancel(gh, t: Trigger, deps: Deps) -> str:
    s = deps.settings
    active = deps.store.active_runs(t.repo, t.pr)
    if not active:
        reply(gh, t, st.message("nothing_running", s.trigger))
        return "nothing_running"
    for r in active:
        try:
            deps.sfn.stop_execution(executionArn=execution_arn(s.state_machine_arn, r["run_id"]),
                                    cause=f"cancelled by {t.user}")
        except Exception as e:   # noqa: BLE001 - already finished
            log.warning("stop_execution %s: %s", r["run_id"], type(e).__name__)
        reply(gh, t, st.message("cancelled", s.trigger, head=r.get("head"), run_id=r["run_id"]))
    return "cancelled"


def _dismiss(gh, t: Trigger, cmd: Command, deps: Deps) -> str:
    s, store = deps.settings, deps.store
    if t.kind != "review_comment" or not t.in_reply_to:
        reply(gh, t, st.message("dismiss_not_thread", s.trigger))
        return "dismiss_not_thread"
    parent = gh.get_review_comment(t.repo, t.in_reply_to)
    fp, _ = st.parse_fingerprint(parent.get("body"))
    if not fp or ((parent.get("user") or {}).get("login") != s.bot_login):
        reply(gh, t, st.message("dismiss_not_thread", s.trigger))
        return "dismiss_not_thread"
    known = store.fingerprints(t.repo).get(fp) or {}
    agent = known.get("agent") or agent_of_comment(parent.get("body") or "")
    if agent == "security" and t.pr_author and t.user == t.pr_author:
        reply(gh, t, st.message("dismiss_own_security", s.trigger))
        return "dismiss_own_security"
    state = f"dismissed_{cmd.dismiss}"
    store.put_fingerprint(t.repo, fp, state, agent=agent, version=known.get("version"), pr=t.pr, by=t.user,
                          reason=cmd.reason[:500], comment_id=parent.get("id"))
    store.put_feedback(t.repo, fp, f"dismiss_{cmd.dismiss}", agent, known.get("version"), by=t.user)
    if store.notice_once(t.repo, t.pr, f"dismiss:{fp}"):
        reply(gh, t, st.message(f"dismissed_{cmd.dismiss}", s.trigger))
    for th in gh.review_threads(t.repo, t.pr):
        first = (th.get("comments") or [{}])[0]
        if first.get("databaseId") == parent.get("id") and not th.get("isResolved"):
            gh.resolve_thread(th["id"])
    return "dismissed"
