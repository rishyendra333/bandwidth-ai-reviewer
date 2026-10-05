"""Validate, merge, filter, cap and sanitize findings before posting."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from .context import ReviewContext
from .models import BlastRadiusFinding

SEVERITY_ORDER = {"critical": 0, "high": 1, "medium": 2, "low": 3, "info": 4}
TOKEN_RE = re.compile(
    r"(gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|AKIA[0-9A-Z]{16}|ASIA[0-9A-Z]{16}"
    r"|-----BEGIN [A-Z ]*PRIVATE KEY-----|xox[abpr]-[A-Za-z0-9-]{10,}|sk-[A-Za-z0-9]{20,})"
)
MAX_BODY = 3000


@dataclass
class Aggregated:
    inline: list[BlastRadiusFinding] = field(default_factory=list)
    summary_only: list[BlastRadiusFinding] = field(default_factory=list)
    dropped_low_confidence: int = 0
    suppressed: int = 0


def sanitize(text: str, repo: str = "") -> str:
    text = str(text or "")
    text = re.sub(r"<!--.*?-->", "", text, flags=re.S)
    text = re.sub(r"<[^>]+>", "", text)
    text = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", text)            # images
    def link(m):                                                  # keep links only into this repo
        label, url = m.group(1), m.group(2)
        return m.group(0) if repo and f"github.com/{repo}/" in url else label
    text = re.sub(r"\[([^\]]*)\]\(([^)]*)\)", link, text)
    text = re.sub(r"(?<![\w`])@([A-Za-z0-9-]+)", r"`@\1`", text)   # never ping anyone
    text = TOKEN_RE.sub("[redacted]", text)
    return text[:MAX_BODY]


def _key(f: BlastRadiusFinding) -> tuple:
    return (f.symbol or f.file, frozenset(a.split(" ")[0] for a in f.affected))


def aggregate(findings: list[BlastRadiusFinding], ctx: ReviewContext, min_confidence: float,
              max_comments: int, suppress: set[str] | None = None) -> Aggregated:
    agg = Aggregated()
    merged: dict[tuple, BlastRadiusFinding] = {}
    for f in findings:
        f.title, f.body = sanitize(f.title, ctx.repo)[:200], sanitize(f.body, ctx.repo)
        if f.confidence < min_confidence:
            agg.dropped_low_confidence += 1
            continue
        if suppress and f.fingerprint() in suppress:
            agg.suppressed += 1
            continue
        k = _key(f)
        prev = merged.get(k)
        if prev is None:
            # a model finding that only restates a rule finding about the same symbol and callers
            dup = next((m for m in merged.values() if m.symbol == f.symbol and set(f.affected) <= set(m.affected)
                        and m.source == "rule" and f.source == "model"), None)
            if dup:
                continue
            merged[k] = f
        elif prev.source == "model" and f.source == "rule":
            f.severity = min(f.severity, prev.severity, key=SEVERITY_ORDER.get)
            merged[k] = f
        elif SEVERITY_ORDER[f.severity] < SEVERITY_ORDER[prev.severity]:
            prev.severity = f.severity
    ranked = sorted(merged.values(), key=lambda f: (SEVERITY_ORDER[f.severity], -f.confidence, f.source != "rule"))
    for i, f in enumerate(ranked, 1):
        f.finding_id = f"BR-{i}"
        fd = ctx.files.get(f.file)
        commentable = bool(fd and f.line in fd.valid)
        if commentable and len(agg.inline) < max_comments:
            agg.inline.append(f)
        else:
            agg.summary_only.append(f)
    return agg
