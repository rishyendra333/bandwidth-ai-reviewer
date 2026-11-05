"""Progress λ (spec 4.3 step 5; outside the VPC): after each agent, `ADD seq 1 RETURN ALL_NEW` on the run, render
the whole status and edit the status comment and check run. A render older than one already shown is skipped."""

from __future__ import annotations

from ...github.status import render_run
from ..deps import Deps, get_deps


def handler(event, context=None, deps: Deps | None = None):
    deps = deps or get_deps()
    r = event.get("result") if isinstance(event.get("result"), dict) else event
    run_id = event.get("run_id") or r.get("run_id")
    if r.get("shadow"):
        return {"run_id": run_id, "skipped": "shadow"}
    status = r.get("status") or ("error" if r.get("error") or r.get("Error") else "ok")
    run = deps.store.bump_seq(run_id, r.get("agent"), status)
    if run.get("terminal"):
        return {"run_id": run_id, "seq": run["seq"], "skipped": "terminal"}
    if not deps.store.mark_shown(run_id, run["seq"]):
        return {"run_id": run_id, "seq": run["seq"], "skipped": "stale"}
    body, check = render_run(run, deps.settings.trigger)
    gh = deps.github(run["installation_id"], run["repo_id"])
    if run.get("status_comment_id"):
        gh.update_issue_comment(run["repo"], run["status_comment_id"], body)
    if run.get("check_run_id"):
        gh.update_check_run(run["repo"], run["check_run_id"], **check)
    return {"run_id": run_id, "seq": run["seq"]}
