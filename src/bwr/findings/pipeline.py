"""The findings pipeline (spec section 8): every agent's raw findings → one review.

Each stage records what it removed or moved, and why, in `dropped`, so evals can see whether a filter throws away
real issues. Stages:
  1 validate · 2 verify evidence · 3 ignore rules · 4 threshold · 5 suppress · 6 group and dedupe · 7 anchor ·
  8 rank · 9 cap · 10 payload lint · 11 render and sanitize
"""

from __future__ import annotations

import difflib
import hashlib
import re
from dataclasses import dataclass, field

from ..models import SEVERITY_RANK, AgentResult, Dropped, Finding, ReviewContext
from .lint import lint_suggestion
from .render import inline_comment, summary

DEFAULT_IGNORES = ["**/vendor/**", "**/node_modules/**", "**/dist/**", "**/build/**", "**/generated/**",
                   "**/*.min.js", "**/*_pb2.py", "**/*.pb.go", "**/__snapshots__/**", "**/*.snap"]
MAX_INLINE_TOTAL = 10
MAX_PER_FILE = 3
SNAP_DISTANCE = 8
IGNORE_MARKER = re.compile(r"bandwidth-reviewer:\s*ignore\[([a-z0-9,\s-]+)\]")


@dataclass
class InlineComment:
    path: str
    line: int
    body: str
    start_line: int | None = None
    fingerprint: str = ""
    finding_id: str = ""
    side: str = "RIGHT"


@dataclass
class Review:
    run_id: str
    head: str
    summary_md: str
    inline: list[InlineComment] = field(default_factory=list)
    findings: list[Finding] = field(default_factory=list)       # what's posted (inline + summary), with IDs
    dropped: list[Dropped] = field(default_factory=list)
    agents: list[AgentResult] = field(default_factory=list)
    counts: dict[str, int] = field(default_factory=dict)        # by severity, posted only
    status_line: str = ""                                       # "Review posted: 1 high, 2 medium"
    clean: bool = False
    status: str = "ok"                                          # ok | partial | error
    fingerprints: list[str] = field(default_factory=list)      # every finding in this full analysis


def _norm(s: str) -> str:
    return " ".join(s.split())


def fingerprint(f: Finding, snippet: str = "") -> str:
    """agent + rule + canonical symbol or file + hash of the normalized evidence snippet. No line numbers."""
    key = "|".join([f.agent, f.rule, f.symbol or f.file, hashlib.sha256(_norm(snippet).encode()).hexdigest()[:12]])
    return hashlib.sha256(key.encode()).hexdigest()[:20]


def _glob_match(path: str, globs: list[str]) -> bool:
    from ..code.globs import match
    return match(path, globs)


class _Ctx:
    def __init__(self, ctx: ReviewContext, bundle, results: list[AgentResult], registry):
        self.ctx, self.bundle, self.registry = ctx, bundle, registry
        self.dropped: list[Dropped] = []
        self.manifests = {}
        if registry is not None:
            self.manifests = {n: registry.manifest(n) for n in registry.agents}

    def drop(self, f: Finding, reason: str, stage: str, detail: str = "") -> None:
        self.dropped.append(Dropped(agent=f.agent, reason=reason, stage=stage, detail=detail[:300],
                                    finding=f.model_dump(include={"id", "rule", "file", "line", "title", "severity",
                                                                  "confidence", "fingerprint", "placement",
                                                                  "deterministic"})))

    def min_conf(self, agent: str) -> float:
        m = self.manifests.get(agent)
        floor = m.min_confidence if m else 0.8
        cfg = self.ctx.config.for_agent(agent).min_confidence
        return max(floor, cfg) if cfg is not None else floor   # config can only raise it

    def max_inline(self, agent: str) -> int:
        m = self.manifests.get(agent)
        return m.max_inline if m else 4

    def prefix(self, agent: str) -> str:
        m = self.manifests.get(agent)
        return m.prefix if m else agent[:3].upper()

    def summary_only(self, f: Finding) -> bool:
        m = self.manifests.get(f.agent)
        return bool(m and f.rule in m.summary_only_rules)


# ---------- stages ----------

def _stage_validate(p: _Ctx, findings: list[Finding]) -> list[Finding]:
    from ..bundle import Bundle
    out = []
    for f in findings:
        path = Bundle.normalize(f.file)
        if not path or not f.title.strip() or not f.body.strip():
            p.drop(f, "schema_invalid", "validate", "missing file, title or body")
            continue
        f.file = path
        if f.end_line is not None and f.end_line < f.line:
            f.end_line = None
        if f.agent == "conventions" and f.severity in ("critical", "high"):
            f.severity = "medium"     # conventions are never high (spec 7.3)
        out.append(f)
    return out


def _ref_ok(bundle, ref: str) -> bool:
    path, _, ln = ref.rpartition(":")
    if not path:
        return bundle.exists(ref)
    start = ln.split("-")[0]
    try:
        n = int(start)
    except ValueError:
        return False
    lines = bundle.lines(path)
    if not lines and bundle.read(path) is None:
        lines = bundle.lines(path, "base")
    return 1 <= n <= len(lines)


def _stage_verify(p: _Ctx, findings: list[Finding]) -> list[Finding]:
    out = []
    for f in findings:
        removed = (p.ctx.diff.get(f.file) and p.ctx.diff[f.file].status == "removed")
        side = "base" if removed else "head"
        lines = p.bundle.lines(f.file, side)
        if not (1 <= f.line <= len(lines)):
            p.drop(f, "unverified_evidence", "verify", f"{f.file}:{f.line} doesn't exist at the {side} commit")
            continue
        good = [e for e in f.evidence if _ref_ok(p.bundle, e)]
        if f.evidence and not good:
            p.drop(f, "unverified_evidence", "verify", "none of the cited locations exist: " + ", ".join(f.evidence[:3]))
            continue
        f.evidence = good or [f"{f.file}:{f.line}"]
        if f.quotes:
            haystack = _norm("\n".join(p.bundle.read(e.rpartition(":")[0] or e) or "" for e in f.evidence + [f.file]))
            missing = [q for q in f.quotes if _norm(q) and _norm(q) not in haystack]
            if missing:
                p.drop(f, "unverified_evidence", "verify", "quoted code isn't in the cited files: "
                       + missing[0][:80])
                continue
        out.append(f)
    return out


def _marker_at_base(p: _Ctx, f: Finding) -> bool:
    head_line = p.bundle.line(f.file, f.line) or ""
    m = IGNORE_MARKER.search(head_line)
    if not m:
        return False
    agents = {a.strip() for a in m.group(1).split(",")}
    if f.agent not in agents and "all" not in agents:
        return False
    base_text = p.bundle.read(p.ctx.diff[f.file].old_path or f.file, "base") if f.file in p.ctx.diff else \
        p.bundle.read(f.file, "base")
    return bool(base_text) and _norm(head_line) in {_norm(x) for x in base_text.splitlines()}


def _stage_ignore(p: _Ctx, findings: list[Finding]) -> list[Finding]:
    out = []
    globs = list(p.ctx.config.ignore_paths)
    for f in findings:
        if globs and _glob_match(f.file, globs):
            p.drop(f, "ignored", "ignore", "matches ignore_paths")
        elif _glob_match(f.file, DEFAULT_IGNORES) and not f.deterministic:
            p.drop(f, "ignored", "ignore", "generated or vendored file")
        elif _marker_at_base(p, f):
            p.drop(f, "ignored", "ignore", "ignore marker present at the merge base")
        else:
            out.append(f)
    return out


def _stage_threshold(p: _Ctx, findings: list[Finding]) -> list[Finding]:
    out = []
    floor_sev = SEVERITY_RANK[p.ctx.config.min_severity]
    for f in findings:
        below_conf = f.confidence < p.min_conf(f.agent)
        below_sev = f.rank < floor_sev
        if (below_conf or below_sev) and f.deterministic:
            # the model can't drop a deterministic finding; low ones go to the summary
            if f.placement == "inline":
                f.placement = "summary"
            out.append(f)
        elif below_conf:
            p.drop(f, "below_threshold", "threshold", f"confidence {f.confidence:.2f} < {p.min_conf(f.agent):.2f}")
        elif below_sev:
            if f.severity == "low":
                f.placement = "summary"          # low is summary-only by definition (severity legend)
                out.append(f)
            else:
                p.drop(f, "below_threshold", "threshold", f"severity {f.severity} < {p.ctx.config.min_severity}")
        else:
            if f.severity == "low":
                f.placement = "summary"
            out.append(f)
    return out


def _stage_suppress(p: _Ctx, findings: list[Finding], suppressed: set[str], linter_rules: set[str]) -> list[Finding]:
    out = []
    for f in findings:
        if f.fingerprint in suppressed:
            p.drop(f, "suppressed", "suppress", "already posted, resolved or dismissed")
        elif f.rule in linter_rules:
            p.drop(f, "suppressed", "suppress", "a configured linter already reports this")
        else:
            out.append(f)
    return out


def _same_issue(a: Finding, b: Finding) -> bool:
    if a.rule == b.rule:
        return True
    ratio = difflib.SequenceMatcher(None, a.title.lower(), b.title.lower()).ratio()
    return ratio >= 0.6


def _merge_into(keep: Finding, other: Finding) -> None:
    keep.affected = list(dict.fromkeys(keep.affected + other.affected))
    keep.evidence = list(dict.fromkeys(keep.evidence + other.evidence))
    if other.rank > keep.rank:
        keep.severity = other.severity
    keep.confidence = max(keep.confidence, other.confidence)
    keep.deterministic = keep.deterministic or other.deterministic


def _stage_group(p: _Ctx, findings: list[Finding]) -> list[Finding]:
    # same agent + rule + symbol (root cause) → one finding listing the affected locations
    by_root: dict[tuple, Finding] = {}
    out: list[Finding] = []
    for f in findings:
        key = (f.agent, f.rule, f.symbol) if f.symbol else None
        if key and key in by_root:
            _merge_into(by_root[key], f)
            p.drop(f, "merged", "group", f"same root cause as {by_root[key].title[:60]}")
            continue
        if key:
            by_root[key] = f
        out.append(f)
    # same line: same issue → one finding naming both agents; different issues → one comment with sections
    by_line: dict[tuple, Finding] = {}
    final: list[Finding] = []
    for f in sorted(out, key=lambda f: (-f.rank, -f.confidence, not f.deterministic, f.fingerprint)):
        k = (f.file, f.line)
        prev = by_line.get(k)
        if prev is None:
            by_line[k] = f
            final.append(f)
            continue
        if prev.agent == f.agent and not _same_issue(prev, f):
            prev.sections.append(f.model_dump())
            p.drop(f, "merged", "group", "same line: shown as a section of another comment")
        elif _same_issue(prev, f):
            prev.agents = list(dict.fromkeys((prev.agents or [prev.agent]) + [f.agent]))
            _merge_into(prev, f)
            p.drop(f, "merged", "group", f"same issue on the same line as {prev.agent}")
        else:
            # A different issue keeps its own agent in its section; the comment's header names only who found
            # the main issue (naming both read as if every agent had found it).
            prev.sections.append(f.model_dump())
            p.drop(f, "merged", "group", "same line, different issue: shown as a section")
    return final


def _stage_anchor(p: _Ctx, findings: list[Finding]) -> list[Finding]:
    for f in findings:
        if f.placement != "inline":
            continue
        if p.summary_only(f):
            f.placement = "summary"
            p.drop(f, "moved_to_summary", "anchor", "this rule posts to the summary only")
            continue
        d = p.ctx.diff.get(f.file)
        if d is None or not d.has_patch:
            f.placement = "summary"
            p.drop(f, "moved_to_summary", "anchor", "file has no diff on GitHub" if d else "file not in this PR")
            continue
        if f.line in d.valid:
            if f.end_line and not (f.end_line in d.valid and d.hunk_of(f.line) is d.hunk_of(f.end_line)):
                f.end_line = None
                f.possible_fix, f.suggestion = f.possible_fix or f.suggestion, None
            continue
        near = [x for x in d.added if abs(x - f.line) <= SNAP_DISTANCE]
        if near:
            snapped = min(near, key=lambda x: abs(x - f.line))
            f.evidence = list(dict.fromkeys([f"{f.file}:{f.line}"] + f.evidence))
            f.possible_fix = f.possible_fix or f.suggestion
            f.line, f.end_line, f.suggestion = snapped, None, None
        else:
            f.placement = "summary"
            p.drop(f, "moved_to_summary", "anchor", f"{f.file}:{f.line} isn't on a changed line")
    return findings


def _score(p: _Ctx, f: Finding) -> tuple:
    # severity × confidence only: no agent outranks another. Ties: deterministic first, then position.
    return (-(f.rank * f.confidence), not f.deterministic, f.file, f.line, f.fingerprint)


def _stage_cap(p: _Ctx, findings: list[Finding]) -> list[Finding]:
    total_cap = min(p.ctx.config.max_comments, MAX_INLINE_TOTAL)
    per_agent: dict[str, int] = {}
    per_file: dict[str, int] = {}
    total = 0
    for f in findings:
        if f.placement != "inline":
            continue
        exempt = f.rank >= 3
        a_cap = p.max_inline(f.agent)
        over_total = total >= total_cap
        over_agent = not exempt and per_agent.get(f.agent, 0) >= a_cap
        over_file = not exempt and per_file.get(f.file, 0) >= MAX_PER_FILE
        if over_total or over_agent or over_file:
            f.placement = "summary"
            why = "total" if over_total else ("per-agent" if over_agent else "per-file")
            p.drop(f, "capped", "cap", f"{why} inline cap reached")
            continue
        total += 1
        per_agent[f.agent] = per_agent.get(f.agent, 0) + 1
        per_file[f.file] = per_file.get(f.file, 0) + 1
    return findings


def _stage_lint(p: _Ctx, findings: list[Finding]) -> list[Finding]:
    for f in findings:
        if f.suggestion is None:
            continue
        if f.placement != "inline":
            f.possible_fix, f.suggestion = f.possible_fix or f.suggestion, None
        end = f.end_line or f.line
        original = "\n".join(p.bundle.lines(f.file)[f.line - 1:end])
        verdict, problems = lint_suggestion(f.suggestion or "", original) if f.suggestion is not None else ("ok", [])
        if verdict == "possible_fix":
            f.possible_fix, f.suggestion = f.suggestion, None
            p.drop(f, "payload_rejected", "lint", "suggestion shown as a possible fix: " + ", ".join(problems))
        elif verdict == "reject":
            f.suggestion = None
            p.drop(f, "payload_rejected", "lint", "suggestion removed: " + ", ".join(problems))
        if f.possible_fix:
            from .lint import lint_code
            bad = set(lint_code(f.possible_fix, original, allow_imports=True)) - {"too_large", "new_import"}
            if bad:
                f.possible_fix = None
                p.drop(f, "payload_rejected", "lint", "possible fix removed: " + ", ".join(sorted(bad)))
    return findings


# ---------- entry point ----------

def aggregate(ctx: ReviewContext, bundle, results: list[AgentResult], registry=None,
              suppressed: set[str] | None = None, linter_rules: set[str] | None = None,
              not_run: dict[str, str] | None = None, unknown: dict[str, str | None] | None = None,
              seconds: float = 0.0, dismissals: list[str] | None = None) -> Review:
    p = _Ctx(ctx, bundle, results, registry)
    for r in results:
        p.dropped.extend(r.dropped)
    raw = [f.model_copy(deep=True) for r in results for f in r.findings]
    for f in raw:
        if not f.fingerprint:
            f.fingerprint = fingerprint(f, (bundle.line(f.file, f.line) or "") if bundle else "")
    all_fps = sorted({f.fingerprint for f in raw})

    stage = _stage_validate(p, raw)
    stage = _stage_verify(p, stage)
    stage = _stage_ignore(p, stage)
    stage = _stage_threshold(p, stage)
    stage = _stage_suppress(p, stage, suppressed or set(), linter_rules or set())
    stage = _stage_group(p, stage)
    stage = _stage_anchor(p, stage)
    stage.sort(key=lambda f: _score(p, f))
    stage = _stage_cap(p, stage)
    stage = _stage_lint(p, stage)

    # IDs in ranked order, per agent prefix
    seq: dict[str, int] = {}
    for f in stage:
        pre = p.prefix(f.agent)
        seq[pre] = seq.get(pre, 0) + 1
        f.id = f"{pre}-{seq[pre]}"

    versions = {r.agent: r.version for r in results}
    earlier: dict[str, int] = {}
    for d in p.dropped:
        if d.reason == "suppressed" and d.detail.startswith("already posted"):
            earlier[d.agent] = earlier.get(d.agent, 0) + 1
    md = summary(ctx, bundle, stage, results, not_run or {}, seconds, versions, dismissals=dismissals,
                 unknown=unknown, earlier=earlier)
    inline = []
    for f in stage:
        if f.placement != "inline":
            continue
        start = f.line if f.end_line and f.end_line > f.line else None
        inline.append(InlineComment(path=f.file, line=f.end_line if start else f.line, start_line=start,
                                    body=inline_comment(ctx, bundle, f), fingerprint=f.fingerprint,
                                    finding_id=f.id))
    counts: dict[str, int] = {}
    for f in stage:
        counts[f.severity] = counts.get(f.severity, 0) + 1
    order = ["critical", "high", "medium", "low"]
    count_text = ", ".join(f"{counts[s]} {s}" for s in order if counts.get(s))
    failed = [r for r in results if r.status in ("error", "timeout")]
    status = "error" if results and len(failed) == len(results) else ("partial" if failed else "ok")
    finished = [r.agent for r in results if r.status in ("ok", "partial")]
    if stage:
        status_line = f"Review posted: {count_text}"
    elif failed:
        status_line = (f"Incomplete: {', '.join(r.agent for r in failed)} didn't finish"
                       + (f"; no issues from {', '.join(finished)}" if finished else ""))
    elif any(d.reason == "suppressed" and d.detail.startswith("already posted") for d in p.dropped):
        n = sum(1 for d in p.dropped if d.reason == "suppressed" and d.detail.startswith("already posted"))
        status_line = f"Nothing new: {n} finding{'s' if n != 1 else ''} still open from an earlier review"
    else:
        status_line = f"No issues found by {', '.join(finished) or 'any agent'}"
    return Review(run_id=ctx.run_id, head=ctx.head, summary_md=md, inline=inline, findings=stage, dropped=p.dropped,
                  agents=results, counts=counts, status_line=status_line, clean=not stage, status=status,
                  fingerprints=all_fps)


def to_contract(review: Review, seconds: float, reviewer_version: str) -> dict:
    """The bwr.review/v1 document (the eval repo's docs/reviewer-contract.md)."""
    from ..models import SCHEMA
    agents = []
    for r in review.agents:
        agents.append({"name": r.agent, "version": r.version,
                       "status": {"partial": "ok", "paused": "skipped"}.get(r.status, r.status),
                       "seconds": r.telemetry.seconds, "cost_usd": r.telemetry.cost_usd,
                       "input_tokens": r.telemetry.input_tokens, "output_tokens": r.telemetry.output_tokens,
                       "error": r.detail if r.status in ("error", "timeout") else None})
    return {
        "schema": SCHEMA, "reviewer": "bwr", "reviewer_version": reviewer_version, "status": review.status,
        "seconds": round(seconds, 2), "cost_usd": round(sum(r.telemetry.cost_usd for r in review.agents), 6),
        "agents": agents,
        "findings": [f.model_dump(exclude={"sections", "agents", "quotes", "details", "possible_fix", "kind",
                                           "question"}) for f in review.findings],
        "dropped": [d.model_dump() for d in review.dropped],
    }
