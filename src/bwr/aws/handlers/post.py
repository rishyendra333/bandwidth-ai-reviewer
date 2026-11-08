"""Post λ (spec 4.3 step 7; outside the VPC): one review (idempotent, 422-safe), the superseded summary, fixed
threads resolved, the check completed (`success`, or `neutral` when partial; never `failure`), the status comment
edited, fingerprints recorded, the claim set `done`."""

from __future__ import annotations

from ...github.post import post_review
from ...github.status import FAILED, render_run
from .. import metrics
from .. import s3 as s3u
from ..deps import Deps, get_deps
from ..reviewio import full_fingerprints, review_from_json
from ..store import agentset


def handler(event, context=None, deps: Deps | None = None):
    deps = deps or get_deps()
    s, store = deps.settings, deps.store
    run_id, repo, pr = event["run_id"], event["repo"], int(event["pr"])
    run = store.get_run(run_id) or {}
    head = (event.get("fetch") or {}).get("head_sha") or event["head_sha"]
    review = review_from_json(s3u.get_json(deps.s3, s.runs_bucket, event["aggregate"]["review_key"]))
    results = {a.agent: a for a in review.agents}
    for r in event.get("results") or []:
        if isinstance(r, dict) and r.get("agent") and not r.get("shadow") and r["agent"] not in results:
            results[r["agent"]] = None
    statuses = {a: (res.status if res is not None else "error") for a, res in results.items()}
    not_run = (event.get("prepare") or {}).get("not_run") or {}
    ran = [a for a in run.get("agents") or event.get("agents") or [] if a not in not_run]
    finished = [a for a in ran if statuses.get(a) == "ok"]
    gh = deps.github(event["installation_id"], event["repo_id"])
    aset = run.get("agentset") or agentset(event.get("agents") or [])
    previous = store.pr_record(repo, pr, f"REVIEW#{aset}")
    fp_items = store.fingerprints(repo)
    res = post_review(gh, repo, pr, review, run_id, head, agents_ran=finished, previous=previous,
                      full_fingerprints=full_fingerprints(review),
                      fp_agents={fp: i.get("agent") for fp, i in fp_items.items() if i.get("agent")},
                      bot_login=s.bot_login)
    versions = {a: r.version for a, r in results.items() if r is not None}
    for f in review.findings:
        if f.fingerprint and (fp_items.get(f.fingerprint) or {}).get("state") not in ("dismissed_wrong",
                                                                                       "dismissed_wontfix"):
            store.put_fingerprint(repo, f.fingerprint, "posted", agent=f.agent, version=versions.get(f.agent),
                                  pr=pr, run_id=run_id)
    for fp in res.resolved:
        old = fp_items.get(fp) or {}
        store.put_fingerprint(repo, fp, "resolved", agent=old.get("agent"), version=old.get("version"), pr=pr,
                              run_id=run_id)
    url = res.html_url
    store.put_pr_record(repo, pr, f"REVIEW#{aset}", review_id=res.review_id, head=head, run_id=run_id, url=url)
    store.put_pr_record(repo, pr, "LAST", review_id=res.review_id, head=head, run_id=run_id, url=url,
                        agents=ran)
    store.add_reviewed_agents(repo, pr, head, finished, url)
    partial = any(statuses.get(a) in FAILED or statuses.get(a) == "partial" for a in ran)
    states = {**(run.get("states") or {}), **{a: statuses[a] for a in ran if a in statuses}}
    final = store.bump_seq(run_id, terminal=True, phase="done", review_url=url, counts=dict(review.counts or {}),
                           clean=bool(review.clean), partial=partial, states=states, review_id=res.review_id)
    body, check = render_run(final, s.trigger)
    if final.get("status_comment_id"):
        gh.update_issue_comment(repo, final["status_comment_id"], body)
    if final.get("check_run_id"):
        gh.update_check_run(repo, final["check_run_id"], **check)
    if run.get("claim"):
        store.set_claim(run["claim"], state="done", review_url=url or "", review_id=res.review_id)
    store.put_pr_record(repo, pr, f"RUN#{run_id}", ttl_days=2, run_id=run_id, head=head, state="done")
    deps.metrics(metrics.review_posted(review, s.env))
    return {**event, "post": {"review_id": res.review_id, "status_line": review.status_line}}
