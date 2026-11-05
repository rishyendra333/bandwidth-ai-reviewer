"""Evaluation harness: run cases through up to three arms and report caught / missed / false positives.

Arms: 1 = diff-only single model call (the first demo's approach), 2 = agent with read_file/grep/get_diff
and no graph or rules, 3 = the full blast radius reviewer.
Matching: an expected break is caught when a finding names its symbol and at least one affected caller.
Inline and summary-only catches are counted separately; a case counts as caught when ≥ 2 of 3 runs catch
it (or 1 of 1). Rates come with a 95% Wilson interval.
"""

from __future__ import annotations

import json
import math
import os
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

import yaml
from pydantic import BaseModel

from .config import load_config, parse_config
from .gitio import Git
from .models import BlastRadiusFinding

EVAL_DIR = Path(__file__).resolve().parents[1] / "eval"


def demo_repo() -> Path:
    """The repo with the mock service and its fixture/* branches: $BWR_REPO, else blast-radius-demo cloned
    next to this repo (bandwidth-ai-reviewer/agents/blast-radius -> ../../../blast-radius-demo)."""
    env = os.environ.get("BWR_REPO")
    return Path(env).resolve() if env else Path(__file__).resolve().parents[3].parent / "blast-radius-demo"
LARGE_RUN = 40
ARM_NAMES = {1: "diff-only", 2: "agent, no graph", 3: "blast radius"}


class Expected(BaseModel):
    symbol: str                 # "app/pricing.py:segment_count" or a contract key
    change: list[str] = []
    affected: list[str] = []    # "app/bulk_send.py:estimate_cost" or "config/routes.yaml"
    ci_catchable: bool = False
    rule: str | None = None     # set when a deterministic rule should catch it


class Case(BaseModel):
    name: str = ""
    branch: str | None = None   # fixtures
    repo: str | None = None     # replay: clone URL
    base: str | None = None
    head: str | None = None
    held_out: bool = False
    expected: list[Expected] = []
    must_not_flag: list[str] = []
    max_inline: int | None = None
    notes: str = ""


@dataclass
class RunOutcome:
    caught_inline: list[bool]
    caught_any: list[bool]
    false_positives: int
    findings: list[dict]
    seconds: float
    cost: float
    status: str


@dataclass
class CaseResult:
    case: Case
    arm: int
    runs: list[RunOutcome] = field(default_factory=list)


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    if n == 0:
        return (0.0, 0.0)
    p = k / n
    d = 1 + z * z / n
    c = p + z * z / (2 * n)
    r = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    return ((c - r) / d, (c + r) / d)


def _sym_parts(s: str) -> tuple[str, str]:
    if "#" in s:
        return s.split("#", 1)[0], s
    path, _, name = s.partition(":")
    return path, name


def matches_expected(f: BlastRadiusFinding, e: Expected) -> bool:
    path, name = _sym_parts(e.symbol)
    if e.symbol.count("#"):
        sym_ok = f.contract_key == e.symbol or (f.file == path and f.change == "contract")
    else:
        leaf = name.split(".")[-1]
        sym_ok = (f.symbol or "").split(".")[-1] == leaf or (f.file == path and f"`{leaf}`" in f.title + f.body)
    if not sym_ok:
        return False
    if not e.affected:
        return True
    text = " ".join(f.affected) + " " + f.body
    for a in e.affected:
        apath, aname = _sym_parts(a) if ":" in a else (a, "")
        if apath in text and (not aname or aname.split(".")[-1] in text):
            return True
    return False


def flags(f: BlastRadiusFinding, symbol: str) -> bool:
    path, name = _sym_parts(symbol)
    return f.file == path and ((f.symbol or "").split(".")[-1] == name.split(".")[-1])


def load_cases(which: str, only: list[str] | None) -> list[Case]:
    dirs = {"fixtures": ["fixtures"], "replay": ["replay"], "all": ["fixtures", "replay"]}[which]
    cases = []
    for d in dirs:
        for p in sorted((EVAL_DIR / d).glob("*.yml")):
            c = Case.model_validate(yaml.safe_load(p.read_text()))
            c.name = c.name or p.stem
            if not only or c.name in only:
                cases.append(c)
    return cases


def _repo_for(case: Case, root: Path) -> Git:
    if not case.repo:
        return Git(root)
    cache = EVAL_DIR / ".cache" / case.repo.rstrip("/").split("/")[-1].removesuffix(".git")
    if not cache.exists():
        cache.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(["git", "clone", "--quiet", "--no-checkout", case.repo, str(cache)], check=True)
    return Git(cache)


CHANGES = {"removed", "renamed", "moved", "signature", "behavior", "export", "contract"}
SEVERITIES = {"critical", "high", "medium", "low", "info"}


def _lenient(f: dict) -> dict:
    """Coerce a diff-only finding into the schema, so the baseline isn't scored on formatting."""
    f = dict(f)
    if f.get("change") not in CHANGES:
        f["change"] = "behavior"
    if str(f.get("severity", "")).lower() not in SEVERITIES:
        f["severity"] = "medium"
    f["severity"] = str(f["severity"]).lower()
    try:
        f["confidence"] = min(1.0, max(0.0, float(f.get("confidence", 0.7))))
    except (TypeError, ValueError):
        f["confidence"] = 0.7
    try:
        f["line"] = int(f.get("line") or 1)
    except (TypeError, ValueError):
        f["line"] = 1
    aff = f.get("affected") or []
    f["affected"] = [a if isinstance(a, str) else json.dumps(a) for a in (aff if isinstance(aff, list) else [aff])]
    for k in ("title", "body", "file"):
        f[k] = str(f.get(k) or "")
    return f


def diff_only_findings(client, model: str, git: Git, base: str, head: str
                       ) -> tuple[list[BlastRadiusFinding], float, str]:
    """Arm 1: one model call over the diff, like the first demo's review.py."""
    from .agent.bedrock import estimate_cost
    from .agent.loop import _try_parse_findings
    from .agent.tools import validate_findings
    mb = git.merge_base(base, head)
    diff = git.diff(mb, head)[:60_000]
    system = ("You are a senior engineer reviewing a pull request. Report only real bugs, especially code outside "
              "the diff that the change breaks. Respond with JSON only: {\"findings\": [{\"file\", \"line\", "
              "\"severity\", \"confidence\", \"change\" (one of removed, renamed, moved, signature, behavior, export, "
              "contract), \"symbol\", \"title\", \"body\", \"affected\" (list of 'path:line name')}]}.")
    resp = client.converse(modelId=model, system=[{"text": system}],
                           messages=[{"role": "user", "content": [{"text": f"Diff:\n{diff}"}]}],
                           inferenceConfig={"maxTokens": 4000, "temperature": 0})
    text = "".join(b.get("text", "") for b in resp["output"]["message"]["content"])
    parsed = _try_parse_findings(text)
    raw = [_lenient(f) for f in parsed if isinstance(f, dict)] if isinstance(parsed, list) else []
    found, errors = validate_findings(raw)
    if parsed is None:
        status = f"no findings JSON in reply: {text.strip()[:120]!r}"
    elif errors:
        status = f"dropped {len(errors)} invalid finding(s): {errors[0][:120]}"
    else:
        status = "ok"
    usage = resp.get("usage", {})
    return found, estimate_cost(model, usage.get("inputTokens", 0), usage.get("outputTokens", 0)), status


def run_case(case: Case, arm: int, root: Path, model: str, client) -> RunOutcome:
    from .pipeline import review
    git = _repo_for(case, root)
    if case.branch:
        base, head = git.resolve("main"), git.resolve(case.branch)
        cfg_text = (root / ".github" / "bandwidth-reviewer.yml")
        cfg = parse_config(cfg_text.read_text()) if cfg_text.exists() else load_config()
    else:
        base, head = case.base, case.head
        cfg = load_config()
    t = time.monotonic()
    cost, status = 0.0, "ok"
    if arm == 1:
        if client is None:
            return RunOutcome([], [], 0, [], 0.0, 0.0, "skipped (needs a model)")
        found, cost, status = diff_only_findings(client, model, git, base, head)
        inline = found
    else:
        if arm == 2 and client is None:
            return RunOutcome([], [], 0, [], 0.0, 0.0, "skipped (needs a model)")
        r = review(git, cfg, "local/eval", base, head, model_client=client, model_id=model if client else "none",
                   title=case.notes, baseline=(arm == 2))
        found = r.agg.inline + r.agg.summary_only
        inline = r.agg.inline
        cost = r.agent.cost if r.agent else 0.0
        status = r.agent.status if r.agent else "rules only"
    caught_inline = [any(matches_expected(f, e) for f in inline) for e in case.expected]
    caught_any = [any(matches_expected(f, e) for f in found) for e in case.expected]
    fps = 0
    for f in found:
        if any(flags(f, s) for s in case.must_not_flag):
            fps += 1
        elif not any(matches_expected(f, e) for e in case.expected) and not case.expected:
            fps += 1   # any finding on a case that expects none is a false positive
    if case.max_inline is not None and len(inline) > case.max_inline:
        fps = max(fps, len(inline) - case.max_inline)
    return RunOutcome(caught_inline, caught_any, fps, [f.model_dump() for f in found],
                      time.monotonic() - t, cost, status)


def report(results: list[CaseResult], runs: int) -> str:
    need = 2 if runs >= 3 else 1
    out = ["# Evaluation report", "", f"Runs per case: {runs} (caught = at least {need} of {runs}). "
           "Rates show raw counts and a 95% Wilson interval.", ""]
    for arm in sorted({r.arm for r in results}):
        rows = [r for r in results if r.arm == arm]
        exp_total = caught_in = caught_any = fp = clean_cases = clean_with_fp = 0
        cost = secs = 0.0
        out += [f"## Arm {arm}: {ARM_NAMES[arm]}", "",
                "| Case | Expected | Caught inline | Caught (incl. summary) | False positives | Cost | Time | Status |",
                "| --- | --- | --- | --- | --- | --- | --- | --- |"]
        for r in rows:
            n = len(r.case.expected)
            ci = sum(1 for i in range(n) if sum(o.caught_inline[i] for o in r.runs if o.caught_inline) >= need)
            ca = sum(1 for i in range(n) if sum(o.caught_any[i] for o in r.runs if o.caught_any) >= need)
            f = max((o.false_positives for o in r.runs), default=0)
            c = sum(o.cost for o in r.runs) / max(1, len(r.runs))
            s = sum(o.seconds for o in r.runs) / max(1, len(r.runs))
            status = ", ".join(sorted({o.status for o in r.runs}))
            exp_total, caught_in, caught_any, fp, cost, secs = exp_total + n, caught_in + ci, caught_any + ca, fp + f, cost + c, secs + s
            if n == 0:
                clean_cases += 1
                clean_with_fp += bool(f)
            out.append(f"| {r.case.name}{' (held out)' if r.case.held_out else ''} | {n} | {ci} | {ca} | {f} | "
                       f"${c:.4f} | {s:.1f}s | {status} |")
        lo, hi = wilson(caught_in, exp_total)
        out += ["", f"**Caught inline: {caught_in}/{exp_total}** ({lo:.0%}–{hi:.0%}). "
                f"Including summary-only: {caught_any}/{exp_total}. False positives: {fp}. "
                f"Clean cases with any finding: {clean_with_fp}/{clean_cases}. "
                f"Mean cost ${cost / max(1, len(rows)):.4f}, mean time {secs / max(1, len(rows)):.1f}s.", ""]
    return "\n".join(out)


def main(args) -> None:
    root = demo_repo()
    if not (root / ".git").exists():
        print(f"No demo repo at {root}. Clone blast-radius-demo next to bandwidth-ai-reviewer, or set BWR_REPO.")
        sys.exit(1)
    arms = [int(a) for a in str(args.arms).split(",") if a.strip()]
    cases = load_cases(args.set, args.only)
    if not cases:
        print(f"No cases found for --set {args.set} in {EVAL_DIR}.")
        return
    model = args.model or "openai.gpt-oss-120b-1:0"
    client = None
    if not args.no_llm and model.lower() != "none":
        from .agent.bedrock import BedrockClient
        client = BedrockClient()
    total = len(cases) * len(arms) * args.runs
    if total > LARGE_RUN and not args.yes:
        est = total * (0.05 if client else 0.0)
        print(f"This would run {total} reviews (~{total} min, ~${est:.2f}). Re-run with --yes (make eval YES=1).")
        sys.exit(2)
    results = []
    for case in cases:
        for arm in arms:
            cr = CaseResult(case, arm)
            for _ in range(args.runs):
                cr.runs.append(run_case(case, arm, root, model, client))
            results.append(cr)
            last = cr.runs[-1]
            print(f"{case.name:16} arm {arm}: caught {sum(last.caught_inline)}/{len(case.expected)} inline, "
                  f"{last.false_positives} FP, {last.seconds:.1f}s, {last.status}")
    text = report(results, args.runs)
    path = Path(args.report)
    if not path.is_absolute():
        path = EVAL_DIR.parent / path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    raw = path.with_suffix(".json")
    raw.write_text(json.dumps([{"case": r.case.name, "arm": r.arm, "runs": [o.__dict__ for o in r.runs]}
                               for r in results], indent=1, default=str))
    print(f"\nReport: {path}\nRaw findings: {raw}")
