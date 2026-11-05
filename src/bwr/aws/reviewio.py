"""`Review` ⇄ JSON (runs/<run_id>/review.json) and the bwr.review/v1 contract document (contract.json)."""

from __future__ import annotations

from dataclasses import fields, is_dataclass
from typing import Any

from ..models import SCHEMA, AgentResult, Dropped, Finding


def _dump(v: Any) -> Any:
    if hasattr(v, "model_dump"):
        return v.model_dump(mode="json")
    if is_dataclass(v):
        return {f.name: _dump(getattr(v, f.name)) for f in fields(v)}
    if isinstance(v, dict):
        return {k: _dump(x) for k, x in v.items()}
    if isinstance(v, (list, tuple, set)):
        return [_dump(x) for x in v]
    return v


def review_to_json(review) -> dict:
    return _dump(review)


def review_from_json(data: dict):
    from ..findings import InlineComment, Review
    names = {f.name for f in fields(InlineComment)}
    inline = [InlineComment(**{k: v for k, v in c.items() if k in names}) for c in data.get("inline") or []]
    rnames = {f.name for f in fields(Review)}
    kw = {k: v for k, v in data.items() if k in rnames}
    kw["inline"] = inline
    kw["findings"] = [Finding.model_validate(f) for f in data.get("findings") or []]
    kw["dropped"] = [Dropped.model_validate(d) for d in data.get("dropped") or []]
    kw["agents"] = [AgentResult.model_validate(a) for a in data.get("agents") or []]
    return Review(**kw)


def full_fingerprints(review) -> set[str]:
    """Every fingerprint in this run's full analysis: posted, summary-only, suppressed or dropped."""
    out = {f.fingerprint for f in review.findings if f.fingerprint}
    out |= {c.fingerprint for c in review.inline if getattr(c, "fingerprint", "")}
    for d in review.dropped:
        fp = (d.finding or {}).get("fingerprint")
        if fp:
            out.add(fp)
    out |= set(getattr(review, "fingerprints", None) or [])
    for a in getattr(review, "agents", None) or []:
        out |= {f.fingerprint for f in a.findings if f.fingerprint}
    return out


def contract_document(ctx, review, results: list[AgentResult], not_run: dict[str, str]) -> dict:
    """bwr.review/v1: what the eval runner reads (one document per review)."""
    return {
        "schema": SCHEMA,
        "run_id": ctx.run_id, "repo": ctx.repo, "pr": ctx.pr, "base": ctx.base, "head": ctx.head,
        "merge_base": ctx.merge_base,
        "agents": [{"agent": r.agent, "version": r.version, "status": r.status, "detail": r.detail,
                    "notes": r.notes, "demoted": r.demoted, "telemetry": r.telemetry.model_dump(mode="json")}
                   for r in results],
        "not_run": not_run,
        "findings": [f.model_dump(mode="json") for f in review.findings],
        "dropped": [d.model_dump(mode="json") for d in review.dropped],
        "inline": [_dump(c) for c in review.inline],
        "summary_md": review.summary_md,
        "counts": review.counts,
        "clean": review.clean,
        "limits": ctx.limits.model_dump(mode="json"),
    }
