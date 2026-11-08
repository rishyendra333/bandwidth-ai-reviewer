"""Aggregate λ (spec 4.3 step 6; in the VPC): agent outputs + suppressed fingerprints → `bwr.findings.aggregate`
→ `runs/<run_id>/review.json` and `runs/<run_id>/contract.json`."""

from __future__ import annotations

import inspect
import shutil
from pathlib import Path

from ... import findings
from ...bundle import Bundle
from ...models import AgentResult
from .. import s3 as s3u
from ..deps import Deps, get_deps
from ..reviewio import contract_document, review_to_json


def load_results(deps: Deps, event: dict, reg) -> list[AgentResult]:
    s = deps.settings
    prep = event.get("prepare") or {}
    by_agent: dict[str, dict] = {}
    for r in event.get("results") or []:
        if isinstance(r, dict) and not r.get("shadow") and r.get("agent"):
            by_agent[r["agent"]] = r
    for it in prep.get("items") or []:
        if not it.get("shadow"):
            by_agent.setdefault(it["agent"], {"agent": it["agent"], "status": "error", "out_key": it["out_key"],
                                              "detail": "no result"})
    out = []
    for agent, r in by_agent.items():
        version = reg.manifest(agent).version if agent in reg.agents else "0.0.0"
        key = r.get("out_key") or s3u.agent_key(event["run_id"], agent)
        res = None
        if r.get("status") not in ("error",) or s3u.exists(deps.s3, s.runs_bucket, key):
            try:
                res = AgentResult.model_validate(s3u.get_json(deps.s3, s.runs_bucket, key))
            except Exception:   # noqa: BLE001 - missing or malformed output counts as that agent failing
                res = None
        if res is None:
            detail = str(r.get("detail") or r.get("Cause") or r.get("error") or "the agent didn't finish")[:200]
            status = "timeout" if "timed out" in detail.lower() or r.get("status") == "timeout" else "error"
            res = AgentResult(agent=agent, version=version, status=status, detail=detail,
                              notes=[f"{agent} didn't finish ({'timed out' if status == 'timeout' else 'error'})."])
        out.append(res)
    return out


def _dismissals(deps: Deps, repo: str) -> list[str]:
    out = []
    for fp, item in sorted(deps.store.fingerprints(repo).items()):
        state = item.get("state", "")
        if state.startswith("dismissed_"):
            kind = "wrong" if state == "dismissed_wrong" else "won't fix"
            reason = f": {item['reason']}" if item.get("reason") else ""
            out.append(f"`{fp[:10]}` ({item.get('agent') or 'unknown agent'}) marked {kind} by {item.get('by')}"
                       f"{reason}")
    return out


def _call_aggregate(ctx, bundle, results, reg, suppressed, **extra):
    """`bwr.findings.aggregate`, passing the optional keywords it accepts."""
    fn = findings.aggregate
    try:
        params = inspect.signature(fn).parameters
        accepts_all = any(p.kind is p.VAR_KEYWORD for p in params.values())
        kw = {k: v for k, v in extra.items() if accepts_all or k in params}
    except (TypeError, ValueError):
        kw = {}
    return fn(ctx, bundle, results, reg, suppressed, **kw)


def handler(event, context=None, deps: Deps | None = None):
    deps = deps or get_deps()
    s = deps.settings
    run_id, repo = event["run_id"], event["repo"]
    prep = event.get("prepare") or {}
    reg = deps.registry()
    results = load_results(deps, event, reg)
    suppressed = deps.store.suppressed(repo, event.get("pr"))
    run = deps.store.get_run(run_id) or {}
    seconds = max(0.0, deps.clock() - float(run.get("started") or deps.clock()))
    not_run = prep.get("not_run") or {}
    work = Path(s.tmp_dir) / f"bwr-aggregate-{run_id}"
    s3u.wipe(work)
    try:
        s3u.untar(s3u.get_bytes(deps.s3, s.runs_bucket, prep["bundle_key"]), work / "bundle")
        with Bundle.load(work / "bundle", work_dir=work / "scratch") as bundle:
            review = _call_aggregate(bundle.ctx, bundle, results, reg, suppressed, not_run=not_run,
                                     unknown=run.get("unknown") or prep.get("unknown") or {}, seconds=seconds,
                                     dismissals=_dismissals(deps, repo))
            if not getattr(review, "agents", None):
                review.agents = results
            contract = None
            if hasattr(findings, "to_contract"):
                try:
                    contract = findings.to_contract(review, seconds, _version())
                    contract.update({"run_id": run_id, "repo": repo, "pr": event.get("pr"),
                                     "head": bundle.ctx.head, "not_run": not_run})
                except Exception:   # noqa: BLE001 - fall back to our own rendering of the contract
                    contract = None
            if contract is None:
                contract = contract_document(bundle.ctx, review, results, not_run)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    rkey, ckey = s3u.review_key(run_id), s3u.contract_key(run_id)
    s3u.put_json(deps.s3, s.runs_bucket, rkey, review_to_json(review))
    s3u.put_json(deps.s3, s.runs_bucket, ckey, contract)
    return {**event, "aggregate": {"review_key": rkey, "contract_key": ckey, "counts": dict(review.counts or {}),
                                   "clean": bool(review.clean)}}


def _version() -> str:
    try:
        from importlib.metadata import version
        return version("bwr")
    except Exception:   # noqa: BLE001
        return "0.0.0"
