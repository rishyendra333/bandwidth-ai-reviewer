"""Post one review (spec 3.3, 4.3 step 7).

1. Idempotent: a review already carrying this run's marker is returned, never posted twice.
2. `commit_id` is the reviewed SHA; inline comments come from `Review.inline` (line / start_line, side RIGHT).
3. On HTTP 422, bisect with PENDING reviews (visible only to the bot, deleted right away) to find the bad anchors,
   move them into the summary and post the rest; failing that, post summary-only.
4. The superseded earlier summary is edited only when the same agent set ran.
5. The bot's own unresolved threads, from agents that ran and finished, whose fingerprint is absent from this run's
   full analysis, get "Fixed in `def456`." and are resolved.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field

from .client import GitHubError
from .status import parse_fingerprint, run_marker, short, with_marker

log = logging.getLogger("bwr.post")
SUPERSEDED = "Superseded by the review of `{short}`."
MAX_PROBES = 24


@dataclass
class PostResult:
    review_id: int | None
    html_url: str | None
    existing: bool = False                 # a retry found the review already posted
    inline_posted: int = 0
    moved_to_summary: list[dict] = field(default_factory=list)
    summary_only: bool = False
    superseded: int | None = None
    resolved: list[str] = field(default_factory=list)   # fingerprints whose threads were resolved


def _comment_payload(c) -> dict:
    get = (lambda k, d=None: c.get(k, d)) if isinstance(c, dict) else (lambda k, d=None: getattr(c, k, d))
    out = {"path": get("path"), "line": int(get("line")), "side": get("side") or "RIGHT", "body": get("body")}
    fp = get("fingerprint")
    if fp and "bwr:fp=" not in out["body"]:
        out["body"] = f"{out['body'].rstrip()}\n\n<!-- bwr:fp={fp} -->"
    start = get("start_line")
    if start and int(start) < out["line"]:
        out["start_line"] = int(start)
        out["start_side"] = out["side"]
    return out


def _headline(body: str) -> str:
    for ln in body.splitlines():
        ln = ln.strip()
        if ln and not ln.startswith("<!--"):
            return ln[:200]
    return "finding"


def _moved_section(moved: list[dict]) -> str:
    lines = ["**Not shown inline:** these findings couldn't be placed on a changed line:"]
    for c in moved:
        lines.append(f"- `{c['path']}:{c['line']}` {_headline(c['body'])}")
    return "\n".join(lines)


def _insert_before_marker(summary: str, extra: str, run_id: str) -> str:
    marker = run_marker(run_id)
    base = summary.replace(marker, "").rstrip()
    return f"{base}\n\n{extra}\n\n{marker}"


def find_existing(reviews: list[dict], run_id: str) -> dict | None:
    marker = run_marker(run_id)
    return next((r for r in reviews if marker in (r.get("body") or "")), None)


def _try(gh, repo, pr, head, body, comments, pending: bool):
    try:
        r = gh.create_review(repo, pr, head, body, comments, event=None if pending else "COMMENT")
    except GitHubError as e:
        if e.status == 422:
            return None
        raise
    if pending:
        try:
            gh.delete_pending_review(repo, pr, r["id"])
        except GitHubError:   # a leftover pending review is invisible to others; the next probe would fail, so log
            log.warning("couldn't delete a pending probe review on %s#%s", repo, pr)
    return r


def find_bad_anchors(gh, repo: str, pr: int, head: str, comments: list[dict], budget: list[int]) -> list[int] | None:
    """Indexes of comments GitHub rejects, by bisection with pending reviews. None when the budget ran out."""
    def probe(idx: list[int]) -> bool:
        if budget[0] <= 0:
            raise _OutOfBudget
        budget[0] -= 1
        return _try(gh, repo, pr, head, "probe", [comments[i] for i in idx], pending=True) is not None

    def bad_in(idx: list[int]) -> list[int]:
        if not idx:
            return []
        if probe(idx):
            return []
        if len(idx) == 1:
            return idx
        mid = len(idx) // 2
        return bad_in(idx[:mid]) + bad_in(idx[mid:])

    try:
        return bad_in(list(range(len(comments))))
    except _OutOfBudget:
        return None


class _OutOfBudget(Exception):
    pass


def _norm_agent(label: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", label.lower()).strip("-")


def agent_of_comment(body: str, fp_agents: dict[str, str] | None = None) -> str | None:
    fp, agent = parse_fingerprint(body)
    if agent:
        return agent
    if fp and fp_agents and fp in fp_agents:
        return fp_agents[fp]
    m = re.match(r"\s*\*\*(?:Critical|High|Medium|Low)\s*·\s*([^*—]+?)\*\*", body or "")
    return _norm_agent(m.group(1)) if m else None


def post_review(gh, repo: str, pr: int, review, run_id: str, head_sha: str, *, agents_ran: list[str] | None = None,
                previous: dict | None = None, full_fingerprints: set[str] | None = None,
                fp_agents: dict[str, str] | None = None, bot_login: str | None = None,
                resolve_threads: bool = True) -> PostResult:
    """`review` is a `bwr.findings.Review` (or anything with `summary_md` and `inline`).

    previous: {"review_id", "head"} of the last review by the same agent set on this PR, or None.
    agents_ran: agents that ran and finished in this run; only their threads may be auto-resolved.
    full_fingerprints: every fingerprint in this run's full analysis (posted, suppressed or dropped).
    """
    reviews = gh.list_reviews(repo, pr)
    existing = find_existing(reviews, run_id)
    if existing:
        return PostResult(review_id=existing["id"], html_url=existing.get("html_url"), existing=True)

    summary = with_marker(review.summary_md or f"## Bandwidth Reviewer · `{short(head_sha)}`", run_id)
    comments = [_comment_payload(c) for c in (review.inline or [])]
    result = PostResult(review_id=None, html_url=None)

    posted = _try(gh, repo, pr, head_sha, summary, comments, pending=False) if comments else None
    if posted is None and comments:
        bad = find_bad_anchors(gh, repo, pr, head_sha, comments, [MAX_PROBES])
        if bad is not None and len(bad) < len(comments):
            good = [c for i, c in enumerate(comments) if i not in bad]
            moved = [comments[i] for i in bad]
            body = _insert_before_marker(summary, _moved_section(moved), run_id)
            posted = _try(gh, repo, pr, head_sha, body, good, pending=False)
            if posted is not None:
                result.inline_posted, result.moved_to_summary = len(good), moved
        if posted is None:
            body = _insert_before_marker(summary, _moved_section(comments), run_id)
            posted = gh.create_review(repo, pr, head_sha, body, [], event="COMMENT")
            result.summary_only, result.moved_to_summary = True, comments
    elif posted is not None:
        result.inline_posted = len(comments)
    if posted is None:   # no inline comments at all
        posted = gh.create_review(repo, pr, head_sha, summary, [], event="COMMENT")
    result.review_id, result.html_url = posted.get("id"), posted.get("html_url")

    # Superseded summary: only when the same agent set ran before on another commit or run.
    if previous and previous.get("review_id") and previous.get("review_id") != result.review_id:
        old = next((r for r in reviews if r.get("id") == previous["review_id"]), None)
        note = SUPERSEDED.format(short=short(head_sha))
        if old is not None and not (old.get("body") or "").startswith("Superseded by"):
            try:
                gh.update_review(repo, pr, old["id"], f"{note}\n\n{old.get('body') or ''}")
                result.superseded = old["id"]
            except GitHubError as e:
                log.warning("couldn't edit the superseded review: HTTP %s", e.status)

    if resolve_threads and agents_ran and full_fingerprints is not None:
        result.resolved = resolve_fixed_threads(gh, repo, pr, head_sha, set(agents_ran), full_fingerprints,
                                                fp_agents, bot_login)
    return result


def resolve_fixed_threads(gh, repo: str, pr: int, head_sha: str, agents_ran: set[str], full: set[str],
                          fp_agents: dict[str, str] | None = None, bot_login: str | None = None) -> list[str]:
    resolved = []
    for t in gh.review_threads(repo, pr):
        if t.get("isResolved") or not t.get("comments"):
            continue
        first = t["comments"][0]
        login = ((first.get("author") or {}).get("login") or "")
        if bot_login and login.lower() not in {bot_login.lower(), bot_login.lower().removesuffix("[bot]")}:
            continue
        body = first.get("body") or ""
        fp, _ = parse_fingerprint(body)
        if not fp or fp in full:
            continue
        agent = agent_of_comment(body, fp_agents)
        if agent not in agents_ran:
            continue
        try:
            if first.get("databaseId"):
                gh.reply_review_comment(repo, pr, first["databaseId"], f"Fixed in `{short(head_sha)}`.")
            gh.resolve_thread(t["id"])
            resolved.append(fp)
        except GitHubError as e:
            log.warning("couldn't resolve a fixed thread: HTTP %s", e.status)
    return resolved
