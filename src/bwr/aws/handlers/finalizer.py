"""Finalizer λ (spec 4.3 step 8): EventBridge "Step Functions Execution Status Change" for FAILED / TIMED_OUT /
ABORTED. Writes a terminal sequence number (no late progress update can overwrite it), completes the check as
`neutral`, edits the status comment with the run ID, and frees the claim."""

from __future__ import annotations

import json

from ...github import status as st
from ..deps import Deps, get_deps
from ._common import log

REASONS = {"ABORTED": "it was cancelled", "TIMED_OUT": "it timed out"}


def handler(event, context=None, deps: Deps | None = None):
    deps = deps or get_deps()
    store = deps.store
    detail = event.get("detail") or {}
    status = detail.get("status")
    if status not in ("FAILED", "TIMED_OUT", "ABORTED"):
        return {"skipped": status}
    run_id = detail.get("name") or ""
    run = store.get_run(run_id)
    if run is None:
        try:
            run_id = json.loads(detail.get("input") or "{}").get("run_id", run_id)
        except json.JSONDecodeError:
            pass
        run = store.get_run(run_id)
    if run is None:
        log.warning("finalizer: no run item for %s", run_id)
        return {"skipped": "unknown run"}
    if run.get("phase") == "done":
        return {"skipped": "already posted"}
    error = str(detail.get("error") or "")
    if "ForcePushed" in error:
        body = st.couldnt_start("force_pushed", run_id, deps.settings.trigger, head=run.get("head"))
        reason = "force-pushed"
    else:
        reason = REASONS.get(status) or "internal error"
        body = st.didnt_finish(run_id, reason)
    store.bump_seq(run_id, terminal=True, phase="failed", reason=reason)
    gh = deps.github(run["installation_id"], run["repo_id"])
    if run.get("status_comment_id"):
        gh.update_issue_comment(run["repo"], run["status_comment_id"], body)
    if run.get("check_run_id"):
        gh.update_check_run(run["repo"], run["check_run_id"], conclusion="neutral", output=st.check_output(body),
                            actions=st.check_actions(True))
    if run.get("claim"):
        store.free_claim(run["claim"], run_id)
    store.put_pr_record(run["repo"], run["pr"], f"RUN#{run_id}", ttl_days=2, run_id=run_id, head=run.get("head"),
                        state="failed")
    return {"run_id": run_id, "status": status, "reason": reason}
