"""Markdown for the posted review: inline comments and the summary."""

from __future__ import annotations

from dataclasses import dataclass

from .aggregate import Aggregated
from .changes import ChangeSet
from .context import ReviewContext
from .models import BlastRadiusFinding, Impact

MARKER = "<!-- blast-radius:sha={sha} -->"
FINDING_MARKER = "<!-- br:id={id} fp={fp} -->"
README_ANCHOR = "README.md#what-is-blast-radius"


@dataclass
class RunStats:
    model: str = "none"
    seconds: float = 0.0
    tool_calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cost: float = 0.0
    run_url: str | None = None
    replayed: bool = False       # model calls came from a recorded transcript (--fake-bedrock), not Bedrock


def _blob_url(ctx: ReviewContext, path: str, line: int) -> str | None:
    if not ctx.repo or "/" not in ctx.repo or ctx.repo.startswith("local"):
        return None
    return f"https://github.com/{ctx.repo}/blob/{ctx.head}/{path}#L{line}"


def _loc(ctx: ReviewContext, path: str, line: int) -> str:
    url = _blob_url(ctx, path, line)
    return f"[`{path}:{line}`]({url})" if url else f"`{path}:{line}`"


def _source_label(f: BlastRadiusFinding) -> str:
    return f"rule `{f.rule_id}`" if f.source == "rule" else f"model, confidence {f.confidence:.2f}"


def inline_comment(f: BlastRadiusFinding, ctx: ReviewContext, added_lines: set[int]) -> dict:
    body = (f"**[{f.severity}] {f.title}** · `{f.finding_id}` · {_source_label(f)}\n\n{f.body}\n\n"
            f"<sub>React 👍 or 👎 to rate this. Resolve the thread if it's wrong and it won't be posted again."
            f"{' A type checker would also catch this.' if f.ci_catchable else ''}</sub>\n"
            + FINDING_MARKER.format(id=f.finding_id, fp=f.fingerprint()))
    if f.suggestion and f.line in added_lines:
        body += f"\n```suggestion\n{f.suggestion.rstrip()}\n```"
    return {"path": f.file, "line": f.line, "side": "RIGHT", "body": body}


def summary(ctx: ReviewContext, impacts: list[Impact], agg: Aggregated, cs: ChangeSet, stats: RunStats,
            notes: list[str], partial: bool = False, text_only_langs: list[str] | None = None,
            model_ran: bool = True, changed_tests: list[str] | None = None) -> str:
    readme = (f"https://github.com/{ctx.repo}/blob/main/{README_ANCHOR}" if _blob_url(ctx, "x", 1) else README_ANCHOR)
    out = [MARKER.format(sha=ctx.head),
           f"### 💥 Blast radius: code outside this PR that its changes can affect ([what is this?]({readme}))", ""]
    if not impacts and not cs.contract_files:
        out.append("No changed functions, methods or contracts to analyze in this PR.")
        changed = sorted(ctx.files)[:15]
        if changed:
            out.append("Changed files: " + ", ".join(f"`{p}`" for p in changed))
    else:
        out += ["| Changed function or type | What changed | Callers not updated in this PR | "
                "Indirect callers (2–3 levels) | Tests that reach it |", "| --- | --- | --- | --- | --- |"]
        for imp in impacts:
            s = imp.symbol
            name = f"`{s.qualname}` ({s.file})"
            if s.old_name and s.old_name != s.name:
                name = f"`{s.old_name}` → `{s.qualname}` ({s.file})"
            hub = f" (shared helper, {imp.hub_count} callers)" if imp.hub else ""
            out.append(f"| {name} | {', '.join(sorted(s.classes))}{hub} | {len(imp.not_updated)} | "
                       f"{len(imp.indirect) or '—'} | {len(imp.tests)} |")
        entries = {}
        for imp in impacts:
            for n in imp.entry_points:
                entries.setdefault(f"`{n.qualname}` ({n.file})", None)
        if entries:
            out += ["", "Where users are affected: " + ", ".join(list(entries)[:8])]
    findings = agg.inline + agg.summary_only
    out.append("")
    if findings:
        out.append(f"**{len(findings)} finding(s)**, {len(agg.inline)} posted inline.")
        for f in agg.summary_only:
            out.append(f"- `{f.finding_id}` [{f.severity}] **{f.title}** ({_source_label(f)})"
                       + (f" at `{f.file}:{f.line}`" if f.line else ""))
            out.append("  " + f.body.replace("\n", "\n  ")[:1200])
    elif model_ran:
        out.append("No breaking changes found outside this PR.")
    else:
        out.append("No rule-based findings. Behavior changes weren't judged because the model step didn't run.")
    if changed_tests:
        out.append("")
        out.append("Tests changed in this PR: " + ", ".join(f"`{t}`" for t in changed_tests[:10])
                   + ". If they were edited to match new behavior, check that the new behavior is intended.")
    extra = list(notes)
    if agg.suppressed:
        extra.append(f"{agg.suppressed} finding(s) not posted again because their earlier thread was resolved or got 👎.")
    if cs.unparsed:
        extra.append("Couldn't parse (reviewed as raw diff): " + ", ".join(f"`{p}`" for p in cs.unparsed))
    if cs.skipped:
        extra.append("Skipped: " + ", ".join(f"`{p}` ({why})" for p, why in sorted(cs.skipped.items())))
    if partial:
        extra.append("The repo was only partly indexed (size or time limit); some callers may be missing.")
    if text_only_langs:
        extra.append("Analyzed by text search only (no grammar installed): " + ", ".join(text_only_langs))
    if extra:
        out += [""] + [f"> {n}" for n in extra]
    run = f" [Run details]({stats.run_url})." if stats.run_url else ""
    out += ["", f"<sub>Covers this repo only, at merge base {ctx.merge_base[:7]}. Calls made dynamically "
            "(reflection, string dispatch, dependency injection) can be missed, and name matching can link the wrong "
            "function when names repeat. This list is not guaranteed complete. "
            + (f"Reviewed {ctx.head[:7]} with a replayed transcript (fake Bedrock) in {stats.seconds:.0f} s, "
               f"{stats.tool_calls} tool calls; no model was called.{run}</sub>" if stats.replayed else
               f"Reviewed {ctx.head[:7]} with {stats.model} in {stats.seconds:.0f} s, {stats.tool_calls} tool calls, "
               f"{stats.input_tokens / 1000:.0f}k input / {stats.output_tokens / 1000:.0f}k output tokens.{run}</sub>")]
    return "\n".join(out)
