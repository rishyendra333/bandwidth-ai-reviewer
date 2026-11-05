"""Rendering (spec 3.4): one inline comment per root cause, and the review summary.

Comments are built from structured fields, never from free-form agent markdown alone, and every reference is a
permalink pinned to the reviewed commit. The visible part stands alone (about 120 words); the rest is collapsed.
"""

from __future__ import annotations

from ..models import AgentResult, Finding, ReviewContext
from .sanitize import inline_code, sanitize

AGENT_LABEL = {"security": "Security", "tests": "Tests", "conventions": "Conventions", "blast-radius": "Blast radius",
               "infra": "Infra"}
SEV_WORD = {"critical": "Critical", "high": "High", "medium": "Medium", "low": "Low"}
VISIBLE_WORDS = 120
FOOTER = "<sub>👍/👎 · reply `@bandwidth-reviewer dismiss wrong` or `dismiss wontfix`</sub>"
HELP_LINK = "`@bandwidth-reviewer help`"


def label(agent: str) -> str:
    return AGENT_LABEL.get(agent, agent.replace("-", " ").capitalize())


def _lang(path: str) -> str:
    ext = path.rsplit(".", 1)[-1].lower() if "." in path else ""
    return {"py": "python", "ts": "typescript", "tsx": "tsx", "js": "javascript", "go": "go", "java": "java",
            "rb": "ruby", "rs": "rust", "tf": "hcl", "yml": "yaml", "yaml": "yaml", "kt": "kotlin"}.get(ext, "")


def loc_link(ctx: ReviewContext, ref: str) -> str:
    """`path:line` → a permalink to the reviewed commit, shown as code."""
    path, _, ln = ref.rpartition(":")
    if not path:
        return inline_code(ref)
    start, _, end = ln.partition("-")
    try:
        s = int(start)
        e = int(end) if end else None
    except ValueError:
        return inline_code(ref)
    return f"[{inline_code(ref)}]({ctx.permalink(path, s, e)})"


def _split_words(text: str, limit: int) -> tuple[str, str]:
    words = text.split(" ")
    if len(text.split()) <= limit:
        return text, ""
    count, cut = 0, len(words)
    for i, w in enumerate(words):
        if w.strip():
            count += 1
        if count > limit:
            cut = i
            break
    head = " ".join(words[:cut]).rstrip()
    # don't cut inside a code fence
    if head.count("```") % 2:
        head = head[:head.rfind("```")].rstrip()
    return head + " …", text[len(head):].strip()


def header(f: Finding) -> str:
    agents = f.agents or [f.agent]
    who = " + ".join(label(a) for a in agents)
    q = " · question" if f.question else ""
    return f"**{SEV_WORD[f.severity]} · {who}{q}** — {sanitize(f.title)}"


def _affected_table(ctx: ReviewContext, f: Finding) -> str:
    if not f.affected:
        return ""
    rows = ["| Affected | Where |", "| --- | --- |"]
    for a in f.affected[:12]:
        ref, _, name = a.partition(" ")
        rows.append(f"| {inline_code(name or ref)} | {loc_link(ctx, ref)} |")
    if len(f.affected) > 12:
        rows.append(f"| … | {len(f.affected) - 12} more |")
    return "\n".join(rows)


def _evidence_lines(ctx: ReviewContext, bundle, f: Finding) -> list[str]:
    out = []
    for ref in dict.fromkeys(f.evidence[:8]):
        path, _, ln = ref.rpartition(":")
        code = ""
        try:
            line = bundle.line(path, int(ln.split("-")[0])) if bundle is not None and path else None
            code = f" {inline_code(line.strip()[:160])}" if line and line.strip() else ""
        except ValueError:
            pass
        out.append(f"- {loc_link(ctx, ref)}{code}")
    return out


def finding_block(ctx: ReviewContext, bundle, f: Finding, with_header: bool = True) -> tuple[str, list[str]]:
    """(visible markdown, collapsed lines) for one finding."""
    prefix = ctx.permalink("", None).rsplit("/blob/", 1)[0] + "/blob/"
    visible, rest = _split_words(sanitize(f.body.strip(), prefix), VISIBLE_WORDS)
    parts = [header(f)] if with_header else []
    parts.append(visible)
    table = _affected_table(ctx, f)
    if table:
        parts.append(table)
    if f.example:
        parts.append(f"**Example:** {sanitize(f.example.strip(), prefix)}")
    if f.suggestion is not None:
        parts.append(f"```suggestion\n{f.suggestion.rstrip()}\n```")
    elif f.possible_fix:
        lang = _lang(f.file)
        parts.append(f"**Possible fix:**\n\n```{lang}\n{sanitize(f.possible_fix.rstrip())}\n```")
    collapsed = []
    if rest:
        collapsed.append(rest)
    collapsed += _evidence_lines(ctx, bundle, f)
    if f.details:
        collapsed.append(sanitize(f.details.strip(), prefix))
    return "\n\n".join(p for p in parts if p), collapsed


def inline_comment(ctx: ReviewContext, bundle, f: Finding) -> str:
    visible, collapsed = finding_block(ctx, bundle, f)
    parts = [visible]
    for s in f.sections:
        sec = Finding.model_validate(s)
        v, c = finding_block(ctx, bundle, sec)
        parts.append(v)
        collapsed += c
    if collapsed:
        parts.append("<details><summary>Evidence</summary>\n\n" + "\n".join(collapsed) + "\n</details>")
    parts.append(FOOTER)
    parts.append(f"<!-- bwr:fp={f.fingerprint} -->")
    return "\n\n".join(parts)


def _count_text(counts: dict[str, int]) -> str:
    order = ["critical", "high", "medium", "low"]
    return ", ".join(f"{counts[s]} {s}" for s in order if counts.get(s))


def summary(ctx: ReviewContext, bundle, posted: list[Finding], results: list[AgentResult], not_run: dict[str, str],
            seconds: float, versions: dict[str, str], extra_notes: list[str] | None = None,
            dismissals: list[str] | None = None, unknown: dict[str, str | None] | None = None) -> str:
    short = ctx.head[:7]
    inline = [f for f in posted if f.placement == "inline"]
    summ = [f for f in posted if f.placement == "summary"]
    counts: dict[str, int] = {}
    for f in posted:
        counts[f.severity] = counts.get(f.severity, 0) + 1
    ran = [r.agent for r in results]
    with_findings = {r.agent for r in results if any(f.agent == r.agent or r.agent in f.agents for f in posted)}
    clean_agents = [a for a in ran if a not in with_findings and next(r for r in results if r.agent == a).status
                    in ("ok", "partial")]
    failed = [r for r in results if r.status in ("error", "timeout")]
    lines: list[str] = []
    if not posted:
        lines.append(f"## Bandwidth Reviewer · No issues found by {', '.join(clean_agents) or 'any agent'} on `{short}`")
    else:
        n = len(posted)
        lines.append(f"## Bandwidth Reviewer · {n} finding{'s' if n != 1 else ''} on `{short}` ({_count_text(counts)})")
    lines.append("")
    for note in ctx.limits.notes[:3]:
        lines.append(f"> {sanitize(note)}")
    if posted:
        lines += ["| Agent | Result |", "| --- | --- |"]
        for r in results:
            mine = [f for f in posted if f.agent == r.agent or r.agent in f.agents]
            if not mine:
                continue
            c: dict[str, int] = {}
            for f in mine:
                c[f.severity] = c.get(f.severity, 0) + 1
            top = max(mine, key=lambda f: (f.rank, f.confidence))
            more = f" (+{len(mine) - 1} more)" if len(mine) > 1 else ""
            lines.append(f"| {r.agent} | {_count_text(c)}: {sanitize(top.title)}{more} |")
        lines.append("")
    tail = []
    if posted and clean_agents:
        tail.append(f"No issues: {', '.join(clean_agents)}")
    if not_run:
        tail.append("Not run: " + ", ".join(f"{a} ({why})" for a, why in not_run.items()))
    if failed:
        tail.append("Didn't finish: " + ", ".join(f"{r.agent} ({r.status}{': ' + r.detail[:80] if r.detail else ''})"
                                                    for r in failed))
    if tail:
        lines.append(" · ".join(sanitize(t) for t in tail))
        lines.append("")
    if unknown:
        for name, sugg in unknown.items():
            lines.append(f"I don't know {inline_code(name)}." + (f" Did you mean {inline_code(sugg)}?" if sugg else ""))
        lines.append("")
    highs_out = [f for f in summ if f.rank >= 3]
    if highs_out:
        lines.append(f"**Not shown inline:** {len(highs_out)} high or critical finding"
                     f"{'s' if len(highs_out) != 1 else ''} couldn't be placed on a changed line:")
        for f in highs_out:
            lines.append(f"- {header(f)} · {loc_link(ctx, f'{f.file}:{f.line}')}")
        lines.append("")
    others = [f for f in summ if f.rank < 3]
    collapsed: list[str] = []
    for f in others:
        visible, _ = finding_block(ctx, bundle, f)
        first = visible.split("\n\n", 2)
        body = first[1] if len(first) > 1 else ""
        collapsed.append(f"- {header(f)} · {loc_link(ctx, f'{f.file}:{f.line}')}\n  {body[:400]}"
                         + (f"\n\n{sanitize(f.details)}" if f.details and f.agent == "tests" else ""))
    seen_notes, raw_seen = [], set()
    for r in results:
        for note in r.notes:
            if (r.agent, note) not in raw_seen:
                raw_seen.add((r.agent, note))
                seen_notes.append(f"{r.agent}: {note}")
        if r.demoted:
            seen_notes.append(f"{r.agent}: {r.demoted} rule-based finding(s) were demoted by the model.")
    seen_notes += extra_notes or []
    lim = ctx.limits
    blind = []
    if lim.skipped_files:
        blind.append(f"{len(lim.skipped_files)} file(s) over the size cap weren't reviewed: "
                     + ", ".join(inline_code(p) for p in lim.skipped_files[:10]))
    if lim.summary_only_files:
        blind.append("No diff from GitHub (binary or too large): "
                     + ", ".join(inline_code(p) for p in lim.summary_only_files[:10]))
    if lim.text_only_languages:
        blind.append("No code index for: " + ", ".join(lim.text_only_languages))
    blind.append("Calls made dynamically (reflection, string dispatch, dependency injection) can be missed.")
    if ctx.config.problems:
        blind += [f"Config: {sanitize(p)}" for p in ctx.config.problems]
    if dismissals:
        blind.append(f"Dismissed in this repo: {len(dismissals)} finding(s).")
    if collapsed or seen_notes or blind:
        title = (f"{len(others)} more finding{'s' if len(others) != 1 else ''}, and what this review could not see"
                 if others else "What this review could not see")
        body = "\n".join(collapsed + [f"- {sanitize(n)}" for n in seen_notes] + [f"- {b}" for b in blind])
        lines.append(f"<details><summary>{title}</summary>\n\n{body}\n</details>")
        lines.append("")
    vers = " · ".join(f"{a} {versions[a]}" for a in ran if a in versions)
    mins, secs = divmod(int(round(seconds)), 60)
    took = f"{mins}m {secs:02d}s" if mins else f"{secs}s"
    lines.append(f"<sub>Reviewed `{short}` in {took} · {vers} · {len(inline)} inline · {HELP_LINK} for commands and "
                 "what the severities mean</sub>")
    lines.append(f"<!-- bwr:run={ctx.run_id} -->")
    return "\n".join(lines)
