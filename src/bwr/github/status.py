"""What the bot says while it works (spec 3.3), the help text (3.2) and the error catalog (3.5).

One status comment per request, edited in place; the check run carries the same text. Every status comment ends
with the hidden marker `<!-- bwr:run=<run_id> -->`, so a retried dispatcher finds its own comment instead of
posting a second one. No reactions, ever.
"""

from __future__ import annotations

import re
import time

from .commands import trigger_handle

CHECK_NAME = "Bandwidth Reviewer"
RUN_MARKER_RE = re.compile(r"<!--\s*bwr:run=(r-[0-9a-zA-Z-]+)\s*-->")
FP_MARKER_RE = re.compile(r"<!--\s*bwr:fp=([^\s>]+?)(?:\s+agent=([a-z0-9-]+))?\s*-->")
SEVERITY_ORDER = ("critical", "high", "medium", "low")
ETA_MIN = 3

STATE_LABEL = {"queued": "queued", "running": "running", "ok": "✓", "partial": "✓ (partly)",
               "error": "didn't finish", "timeout": "timed out", "skipped": "not run", "paused": "paused"}
FINISHED = {"ok", "partial", "error", "timeout", "skipped", "paused"}
FAILED = {"error", "timeout"}

ACTIONS = {
    "retry_failed": {"label": "Retry failed agents", "description": "Run the agents that didn't finish again",
                     "identifier": "retry_failed"},
    "run_all": {"label": "Run all agents", "description": "Run every enabled agent on this commit",
                "identifier": "run_all"},
}

SEVERITY_LEGEND = """| Severity | Meaning |
| --- | --- |
| **Critical** | A live secret, or exploitable now |
| **High** | Will fail or be insecure for real inputs |
| **Medium** | Likely wrong; depends on inputs the bot can't see |
| **Low** | Worth knowing; summary only |"""

CONFIG_REFERENCE = """```yaml
# .github/bandwidth-reviewer.yml (read from the default branch; every key is optional)
version: 1
agents:
  default: [security, tests]            # narrows the default set (every agent) for this repo
  security: {enabled: true, min_confidence: 0.90}
ignore_paths: ["**/generated/**", "docs/**"]
max_comments: 10
min_severity: medium
```"""

# Error catalog (spec 3.5). `{trigger}` is filled with the handle in backticks-safe form.
ERRORS = {
    "no_access": "Only people with write access to this repo can request reviews.",
    "pr_closed": "Review didn't run: this pull request is closed. Reopen it and comment again to review it.",
    "skip_label": "Review didn't run: this pull request has the `bandwidth-reviewer:skip` label. Remove the label "
                  "and comment again to review it.",
    "already_reviewed": "`{short}` was already reviewed by {agents}: [review]({url}). `{trigger} review --full` "
                        "reviews it again.",
    "already_reviewed_nolink": "`{short}` was already reviewed by {agents}. `{trigger} review --full` reviews it "
                               "again.",
    "already_running": "Already reviewing `{short}` (started {ago}). `{trigger} cancel` stops it.",
    "no_agents": "Review didn't run: {why}. `{trigger} help` lists the agents.",
    "force_pushed": "`{short}` was force-pushed away; comment again to review the new head.",
    "quota_user": "Review didn't run: your daily review quota is used; resets 00:00 UTC.",
    "quota_repo": "Review didn't run: this repo's daily review quota is used; resets 00:00 UTC.",
    "quota_org": "Review didn't run: this organization's daily review quota is used; resets 00:00 UTC.",
    "paused": "Review didn't run: reviews are paused by the platform team. Try again later.",
    "internal": "Review didn't run: internal error (run `{run_id}`). Share the run ID in #bandwidth-reviewer.",
    "near_miss": "I respond to `{trigger}`. Try `{trigger} review`, or `{trigger} help` for the commands.",
    "dismiss_not_thread": "To dismiss a finding, reply `{trigger} dismiss wrong` or `{trigger} dismiss wontfix` in "
                          "that finding's thread.",
    "dismiss_own_security": "PR authors can't dismiss security findings on their own pull request. Another person "
                            "with write access can.",
    "dismissed_wrong": "Got it: marked wrong; this won't be flagged again here unless the code changes.",
    "dismissed_wontfix": "Got it: marked won't fix; this won't be flagged again here unless the code changes.",
    "nothing_running": "Nothing is running on this pull request.",
    "cancelled": "Stopping the review of `{short}` (run `{run_id}`).",
    "learn_started": "Learning this repo's conventions from its recent merged pull requests. I'll reply here with a "
                     "proposed `conventions.md` for the team to commit.",
    "not_pr": "I only review pull requests. Comment on a pull request's Conversation tab.",
}


def run_marker(run_id: str) -> str:
    return f"<!-- bwr:run={run_id} -->"


def parse_run_marker(body: str | None) -> str | None:
    m = RUN_MARKER_RE.search(body or "")
    return m.group(1) if m else None


def parse_fingerprint(body: str | None) -> tuple[str | None, str | None]:
    """(fingerprint, agent or None) from an inline comment's hidden `<!-- bwr:fp=… -->` marker."""
    m = FP_MARKER_RE.search(body or "")
    return (m.group(1), m.group(2)) if m else (None, None)


def short(sha: str | None) -> str:
    return (sha or "")[:7]


def ago(started: float | None, now: float | None = None) -> str:
    if not started:
        return "just now"
    s = max(0, int((now or time.time()) - float(started)))
    if s < 60:
        return "just now"
    m = s // 60
    return f"{m} min ago" if m < 60 else f"{m // 60} h ago"


def message(key: str, trigger: str | None = None, **kw) -> str:
    kw.setdefault("trigger", trigger_handle(trigger))
    if "head" in kw and "short" not in kw:
        kw["short"] = short(kw["head"])
    return ERRORS[key].format(**kw)


def with_marker(body: str, run_id: str | None) -> str:
    if not run_id or run_marker(run_id) in body:
        return body
    return f"{body.rstrip()}\n\n{run_marker(run_id)}"


def join_agents(agents: list[str]) -> str:
    return ", ".join(agents) if agents else "no agents"


def counts_text(counts: dict[str, int] | None) -> str:
    parts = [f"{counts[s]} {s}" for s in SEVERITY_ORDER if counts and counts.get(s)]
    return ", ".join(parts)


def progress_line(states: dict[str, str], agents: list[str]) -> str:
    """"security ✓ · blast-radius running" (state only; counts appear after filtering)."""
    return " · ".join(f"{a} {STATE_LABEL.get(states.get(a, 'running'), states.get(a, 'running'))}" for a in agents)


def unknown_lines(unknown: dict[str, str | None] | None, known: list[str] | None = None) -> list[str]:
    out = []
    for name, sug in (unknown or {}).items():
        if sug:
            out.append(f"I don't know `{name}`. Did you mean `{sug}`?")
        elif known:
            out.append(f"I don't know `{name}`. Agents: {', '.join(known)}.")
        else:
            out.append(f"I don't know `{name}`.")
    return out


def not_run_line(not_run: dict[str, str] | None) -> str:
    if not not_run:
        return ""
    return "Not run: " + " · ".join(f"{a} ({why})" for a, why in not_run.items())


def _compose(*parts: str, run_id: str | None = None) -> str:
    body = "\n\n".join(p for p in parts if p)
    return with_marker(body, run_id)


# ---------- moments (spec 3.3) ----------

def started(run_id: str, head: str, agents: list[str], unknown: dict | None = None, not_run: dict | None = None,
            eta_min: int = ETA_MIN, known: list[str] | None = None) -> str:
    first = f"Reviewing `{short(head)}` with {join_agents(agents)}. Usually about {eta_min} min."
    return _compose(first, "\n".join(unknown_lines(unknown, known)), not_run_line(not_run), run_id=run_id)


def in_progress(run_id: str, head: str, agents: list[str], states: dict[str, str], unknown: dict | None = None,
                not_run: dict | None = None, eta_min: int = ETA_MIN) -> str:
    first = f"Reviewing `{short(head)}` with {join_agents(agents)}. Usually about {eta_min} min."
    return _compose(first, progress_line(states, agents), "\n".join(unknown_lines(unknown)), not_run_line(not_run),
                    run_id=run_id)


def done(run_id: str, head: str, agents: list[str], counts: dict[str, int] | None, review_url: str | None,
         clean: bool, unknown: dict | None = None, not_run: dict | None = None) -> str:
    if clean or not counts_text(counts):
        first = f"No issues found by {join_agents(agents)} on `{short(head)}`."
        if review_url:
            first += f" [review]({review_url})"
    else:
        first = f"Review posted: {counts_text(counts)} → [review]({review_url})" if review_url else \
            f"Review posted: {counts_text(counts)}"
    return _compose(first, "\n".join(unknown_lines(unknown)), not_run_line(not_run), run_id=run_id)


def failed_partway(run_id: str, head: str, agents: list[str], states: dict[str, str], review_url: str | None,
                   counts: dict[str, int] | None = None, trigger: str | None = None) -> str:
    bad = [a for a in agents if states.get(a) in FAILED]
    why = ", ".join(f"{a} {STATE_LABEL[states[a]]}" for a in bad) or "an agent didn't finish"
    first = (f"Review didn't finish: {why} (run `{run_id}`). Agents that finished were posted"
             + (f" → [review]({review_url})" if review_url else "") + ". Re-run from the check, or comment again.")
    second = f"Posted: {counts_text(counts)}." if counts_text(counts) else ""
    return _compose(first, progress_line(states, agents), second, run_id=run_id)


def didnt_finish(run_id: str, reason: str = "") -> str:
    """The finalizer's message: the execution failed, timed out or was cancelled. Nothing half-posted."""
    why = f": {reason}" if reason else ""
    return _compose(f"Review didn't finish{why} (run `{run_id}`). Re-run from the check, or comment again.",
                    run_id=run_id)


def couldnt_start(key: str, run_id: str | None = None, trigger: str | None = None, **kw) -> str:
    if run_id:
        kw.setdefault("run_id", run_id)
    return _compose(message(key, trigger, **kw), run_id=run_id)


# ---------- check run ----------

def check_output(text: str, title: str | None = None) -> dict:
    """Check run output. The marker is stripped (check output is not a comment)."""
    clean = RUN_MARKER_RE.sub("", text).strip()
    first = clean.splitlines()[0] if clean else CHECK_NAME
    first = re.sub(r"\s*→?\s*\[review\]\([^)]*\)", "", first)
    return {"title": (title or first)[:120], "summary": clean[:60000]}


def check_actions(failed: bool) -> list[dict]:
    return ([ACTIONS["retry_failed"]] if failed else []) + [ACTIONS["run_all"]]


def render_run(run: dict, trigger: str | None = None) -> tuple[str, dict]:
    """The whole status, from a RUN item: (status comment body, check-run update kwargs)."""
    run_id, head = run["run_id"], run.get("head", "")
    agents = list(run.get("agents") or [])
    states = dict(run.get("states") or {})
    unknown, not_run = run.get("unknown") or {}, run.get("not_run") or {}
    shown = [a for a in agents if a not in not_run]
    phase = run.get("phase", "running")
    if phase == "done":
        failed = any(states.get(a) in FAILED for a in shown)
        if failed:
            body = failed_partway(run_id, head, shown, states, run.get("review_url"), run.get("counts"), trigger)
        else:
            body = done(run_id, head, shown, run.get("counts"), run.get("review_url"), bool(run.get("clean")),
                        unknown, not_run)
        conclusion = "neutral" if failed or run.get("partial") else "success"
        return body, {"conclusion": conclusion, "output": check_output(body), "actions": check_actions(failed),
                      "details_url": run.get("review_url")}
    if phase == "failed":
        body = didnt_finish(run_id, run.get("reason", ""))
        return body, {"conclusion": "neutral", "output": check_output(body), "actions": check_actions(True)}
    body = in_progress(run_id, head, shown, states, unknown, not_run)
    return body, {"status": "in_progress", "output": check_output(body)}


# ---------- help and status ----------

def help_text(registry=None, trigger: str | None = None) -> str:
    t = trigger_handle(trigger)
    rows = []
    if registry is not None:
        for name in registry.names:
            m = registry.manifest(name)
            aliases = ", ".join(f"`{a}`" for a in m.aliases)
            rows.append(f"| `{name}` | {aliases} | {m.summary} |")
    agents = ("| Agent | Aliases | What it checks |\n| --- | --- | --- |\n" + "\n".join(rows)) if rows else ""
    return f"""**Bandwidth Reviewer commands** (first line of a comment, review body or thread reply; write access needed)

| Command | What it does |
| --- | --- |
| `{t} review` | Runs the default agents that apply to this PR |
| `{t} review security tests` | Runs the named agents |
| `{t} review all` | Runs every enabled agent |
| `{t} review --full` | Reviews this commit again, posting only findings not already posted |
| `{t} cancel` | Stops the running review |
| `{t} status` | Setup status, config, agent versions, last review |
| `{t} learn` | Re-learns conventions and proposes a `conventions.md` |
| `{t} dismiss wrong [reason]` | In a finding's thread: it's a false positive |
| `{t} dismiss wontfix [reason]` | In a finding's thread: it's correct, but accepted |
| `{t} help` | This message |

{agents}

**Severities**

{SEVERITY_LEGEND}

**Config**

{CONFIG_REFERENCE}

Escape hatches: the `bandwidth-reviewer:skip` label, `ignore_paths`, `enabled: false` per agent, or a
`bandwidth-reviewer: ignore[<agent>]` code comment that already exists at the merge base.

Something wrong? Reply `{t} dismiss wrong` on the finding, or share the run ID (`r-…`, in the status comment) in
#bandwidth-reviewer."""


def status_report(setup: dict | None, default_agents: list[str], registry=None, last_review: dict | None = None,
                  active: list[dict] | None = None) -> str:
    lines = ["**Bandwidth Reviewer status**", ""]
    s = setup or {}
    lines.append(f"- Code index: {'indexed at `' + short(s['indexed_sha']) + '`' if s.get('indexed_sha') else 'not built yet'}")
    lines.append(f"- Conventions: {s.get('conventions') or 'not set up yet'}")
    lines.append(f"- Default agents: {join_agents(default_agents)}")
    if registry is not None:
        lines.append("- Agent versions: " + " · ".join(f"{n} {registry.manifest(n).version}" for n in registry.names))
    if active:
        for r in active:
            lines.append(f"- Running: `{short(r.get('head'))}` (run `{r.get('run_id')}`)")
    if last_review:
        url = last_review.get("url")
        ref = f"[`{short(last_review.get('head'))}`]({url})" if url else f"`{short(last_review.get('head'))}`"
        lines.append(f"- Last review: {ref} by {last_review.get('agents') or 'unknown agents'}")
    else:
        lines.append("- Last review: none on this pull request")
    return "\n".join(lines)
