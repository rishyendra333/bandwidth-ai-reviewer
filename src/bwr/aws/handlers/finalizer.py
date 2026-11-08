"""Finalizer λ (spec 4.3 step 8): EventBridge "Step Functions Execution Status Change" for FAILED / TIMED_OUT /
ABORTED. Writes a terminal sequence number (no late progress update can overwrite it), completes the check as
`neutral`, edits the status comment with the run ID, and frees the claim."""

from __future__ import annotations

import json

from ...github import status as st
from .. import metrics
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
    # Book-keeping first, so a GitHub error below can't leave the claim held (which would block the next review).
    if run.get("claim"):
        store.free_claim(run["claim"], run_id)
    store.put_pr_record(run["repo"], run["pr"], f"RUN#{run_id}", ttl_days=2, run_id=run_id, head=run.get("head"),
                        state="failed")
    deps.metrics(metrics.count("ReviewsFailed", deps.settings.env))
    gh = deps.github(run["installation_id"], run["repo_id"])
    told = []
    # Each GitHub update is tried on its own: one being refused shouldn't stop the other, or retry the whole handler.
    if run.get("status_comment_id"):
        try:
            gh.update_issue_comment(run["repo"], run["status_comment_id"], body)
            told.append("status comment")
        except Exception as e:   # noqa: BLE001
            log.warning("finalizer %s: status comment not updated (%s: %s)", run_id, type(e).__name__, str(e)[:200])
    if run.get("check_run_id"):
        try:
            gh.update_check_run(run["repo"], run["check_run_id"], conclusion="neutral",
                                output=st.check_output(body), actions=st.check_actions(True))
            told.append("check run")
        except Exception as e:   # noqa: BLE001
            log.warning("finalizer %s: check run not updated (%s: %s)", run_id, type(e).__name__, str(e)[:200])
    return {"run_id": run_id, "status": status, "reason": reason, "updated": told}
