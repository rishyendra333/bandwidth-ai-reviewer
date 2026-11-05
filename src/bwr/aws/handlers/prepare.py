"""Prepare λ (spec 4.3 step 4; in the VPC; parses untrusted code).

Downloads the raw bare repo, builds the ReviewContext with `bwr.prepare` (diff, changed symbols, config from the
merge base), routes with the repo config and `applies_to`, writes `runs/<run_id>/bundle.tar.gz` and emits one Map
item per agent (its `live` alias ARN from BWR_AGENT_FUNCTIONS, presigned GET/PUT URLs), plus shadow items.
"""

from __future__ import annotations

from pathlib import Path

from ...prepare import prepare as build_bundle
from ...registry import apply_applicability, route
from .. import s3 as s3u
from ..deps import Deps, get_deps


def handler(event, context=None, deps: Deps | None = None):
    deps = deps or get_deps()
    s = deps.settings
    f = event["fetch"]
    run_id, repo = event["run_id"], event["repo"]
    work = Path(s.tmp_dir) / f"bwr-prepare-{run_id}"
    s3u.wipe(work)
    try:
        s3u.untar(s3u.get_bytes(deps.s3, s.runs_bucket, f["raw_key"]), work / "git")
        reg = deps.registry()
        bundle = build_bundle(work / "git", f["base_sha"], f["head_sha"], f["merge_base"], repo=repo, pr=event["pr"],
                              title=f.get("title", ""), body=f.get("body", ""), author=f.get("author"),
                              run_id=run_id, known_agents=set(reg.agents), html_url=f.get("html_url"))
        try:
            flags = deps.flags()
            paused = set(flags.get("paused_agents") or [])
            if event.get("default_request"):
                rt = route(reg, None, bundle.ctx.config, default_set=event.get("agents"), paused=paused)
            else:
                rt = route(reg, event.get("agents") or None, bundle.ctx.config, paused=paused,
                           run_all=bool(event.get("run_all")) and not event.get("agents"))
            rt = apply_applicability(reg, rt, bundle.ctx, bundle)
            bundle.ctx.agents = list(rt.selected)
            bundle.save(work)
        finally:
            bundle.close()
        bkey = s3u.bundle_key(run_id)
        s3u.put_bytes(deps.s3, s.runs_bucket, bkey, s3u.tar_dir(work), "application/gzip",
                      tagging="bwr-retention=7d")   # bundles hold code: 7-day lifecycle rule
    finally:
        s3u.wipe(work)
        work.rmdir()

    not_run = dict(rt.not_run)
    items = []
    bundle_url = s3u.presign_get(deps.s3, s.runs_bucket, bkey)
    for agent in rt.selected:
        arn = s.agent_functions.get(agent)
        if not arn:
            not_run[agent] = "not deployed in this environment"
            continue
        items.append(_item(deps, agent, arn, run_id, bundle_url, shadow=False))
    for agent in flags.get("shadow_agents") or []:
        arn = s.agent_functions.get(f"{agent}:shadow")
        if arn and agent in rt.selected:
            items.append(_item(deps, agent, arn, run_id, bundle_url, shadow=True))
    shown = [a for a in rt.selected if a not in not_run]
    run = deps.store.get_run(run_id) or {}
    states = {a: "running" for a in shown}
    states.update({a: ("paused" if "paused" in why else "skipped") for a, why in not_run.items()})
    deps.store.update_run(run_id, agents=list(dict.fromkeys(shown + list(not_run))), not_run=not_run, states=states,
                          unknown={**(run.get("unknown") or {}), **rt.unknown})
    return {**event, "prepare": {"bundle_key": bkey, "items": items, "not_run": not_run, "unknown": rt.unknown}}


def _item(deps: Deps, agent: str, arn: str, run_id: str, bundle_url: str, shadow: bool) -> dict:
    s = deps.settings
    out_key = s3u.agent_key(run_id, agent, shadow)
    return {"agent": agent, "function_arn": arn, "run_id": run_id, "bundle_url": bundle_url,
            "out_url": s3u.presign_put(deps.s3, s.runs_bucket, out_key), "out_key": out_key, "shadow": shadow}
