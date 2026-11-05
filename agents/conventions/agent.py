"""The conventions reviewer (spec 7.3): flags only violations of the repo's numbered rules, citing each one.

Conventions come from the learner's snapshot (`ctx.knowledge["conventions"]["text"]`, set by Prepare until a
person commits the file) or from the committed file at the merge base, so a PR can't change the rules it is
reviewed against. Rules with a `Pattern:` regex give deterministic candidates on added lines; the judge may
demote them, never drop them. The model may add findings only for listed rules, and those go through verify.
Severity is low or medium, never higher.
"""

from __future__ import annotations

from bwr.agent import BaseAgent, is_source_path
from bwr.models import SEVERITY_RANK, AgentResult, Applicability, Candidate, Dropped
from bwr.sdk.tools import LINE_CAP, TOOL_SPECS, compile_pattern

try:
    from .conventions_md import ConventionRule, glob_match, norm_id, parse_conventions, render_rule
except ImportError:   # pragma: no cover - loaded outside the registry
    from conventions_md import ConventionRule, glob_match, norm_id, parse_conventions, render_rule  # type: ignore

DEFAULT_FILE = ".github/bandwidth-reviewer/conventions.md"
NOT_SET_UP = "Conventions not set up yet: `@bandwidth-reviewer learn`"
MAX_PER_RULE_FILE = 3
MAX_CANDIDATES = 40
QUESTION_BELOW = 0.85
PACKET_FILE_CAP = 6_000
PACKET_CAP = 40_000
JUDGE_INSTRUCTIONS = """Each candidate is a line this PR added that matches the `Pattern:` of one of the team's
written conventions (quoted in the candidate). Confirm it when the line really breaks the rule as written.
Demote it when the match is incidental: the pattern hit a comment, a string, a test fixture, a wrapper that
the rule itself allows, or code the rule's description exempts. Severity is low or medium only."""


class Agent(BaseAgent):
    # ---------- conventions ----------

    def conventions_path(self, ctx) -> str:
        extra = ctx.config.for_agent(self.name).model_extra or {}
        path = extra.get("file")
        return path.strip() if isinstance(path, str) and path.strip() else DEFAULT_FILE

    def conventions_text(self, ctx, bundle) -> tuple[str | None, str]:
        """(text, source): the learner's snapshot first, else the committed file at the merge base."""
        k = ctx.knowledge.get(self.name)
        if isinstance(k, dict):
            text = k.get("text") or k.get("conventions")
        else:
            text = k if isinstance(k, str) else None
        if isinstance(text, str) and text.strip():
            return text, "snapshot"
        path = self.conventions_path(ctx)
        text = bundle.read(path, side="base")
        return (text, path) if text and text.strip() else (None, "")

    def load_rules(self, ctx, bundle) -> tuple[list[ConventionRule], str, list[str]]:
        cache = getattr(bundle, "_bwr_conventions", None)
        if cache is not None:
            return cache
        text, source = self.conventions_text(ctx, bundle)
        parsed = parse_conventions(text)
        problems = list(parsed.problems)
        for r in parsed.rules:
            if r.pattern:
                try:
                    compile_pattern(r.pattern)
                except Exception as e:   # noqa: BLE001 - a bad regex disables only that rule's pattern
                    problems.append(f"{r.id}: `Pattern:` isn't usable ({str(e)[:80]}); only the model checks it")
                    r.pattern = None
        out = (parsed.rules, source, problems)
        try:
            bundle._bwr_conventions = out
        except AttributeError:   # pragma: no cover
            pass
        return out

    def applies_file(self, rule: ConventionRule, path: str, language: str | None) -> bool:
        if rule.applies_to:
            return any(glob_match(path, g) for g in rule.applies_to)
        return is_source_path(path, language)

    def reviewable_files(self, ctx, conv_path: str) -> list[str]:
        skip = {conv_path, DEFAULT_FILE}
        return [p for p, d in sorted(ctx.diff.items())
                if d.status != "removed" and not d.binary and p not in skip
                and not p.startswith(".github/bandwidth-reviewer")]

    def rules_for(self, rules: list[ConventionRule], path: str, language: str | None) -> list[ConventionRule]:
        return [r for r in rules if self.applies_file(r, path, language)]

    # ---------- interface ----------

    def applies_to(self, ctx, bundle) -> Applicability:
        rules, source, _ = self.load_rules(ctx, bundle)
        if not source:
            return Applicability(applies=False, reason="no conventions set up for this repo")
        if not rules:
            return Applicability(applies=False, reason="the conventions file has no numbered rules (C-01, …)")
        for p in self.reviewable_files(ctx, self.conventions_path(ctx)):
            if self.rules_for(rules, p, ctx.diff[p].language):
                return Applicability(applies=True)
        return Applicability(applies=False, reason="no changed files match a convention")

    def candidates(self, ctx, bundle) -> list[Candidate]:
        rules, _, _ = self.load_rules(ctx, bundle)
        out: list[Candidate] = []
        patterned = [r for r in rules if r.pattern]
        if not patterned:
            return out
        for path in self.reviewable_files(ctx, self.conventions_path(ctx)):
            d = ctx.diff[path]
            applicable = self.rules_for(patterned, path, d.language)
            if not applicable or not d.added:
                continue
            lines = bundle.lines(path)
            for r in applicable:
                rx = compile_pattern(r.pattern)
                hits = 0
                for ln in d.added:
                    if not 1 <= ln <= len(lines):
                        continue
                    text = lines[ln - 1]
                    if not rx.search(text[:LINE_CAP]):
                        continue
                    detail = (f"Per {r.id}: {r.title}." + (f" {r.description}" if r.description else "")
                              + f"\n\nThe added line matches this rule's pattern `{r.pattern}`.")
                    out.append(Candidate(
                        rule=r.rule, file=path, line=ln, title=f"Per {r.id}: {r.title}"[:100], detail=detail[:1500],
                        severity=r.effective_severity, confidence=0.9, evidence=[f"{path}:{ln}"],
                        data={"rule_id": r.id, "quote": text.strip()[:300], "good": r.good}))
                    hits += 1
                    if hits >= MAX_PER_RULE_FILE or len(out) >= MAX_CANDIDATES:
                        break
                if len(out) >= MAX_CANDIDATES:
                    return out
        return out

    def run(self, ctx, bundle, cands, sdk) -> AgentResult:
        rules, source, problems = self.load_rules(ctx, bundle)
        if not rules:
            sdk.notes.append(NOT_SET_UP)
            return self.result(sdk, [])
        sdk.notes.extend(f"Conventions: {p}" for p in problems[:5])
        by_id = {r.id: r for r in rules}
        findings = self._deterministic(cands, by_id, sdk)
        if sdk.model_available("judge"):
            model = self._model_findings(ctx, bundle, rules, cands, sdk, source)
            findings += sdk.verify_all(model)
        return self.result(sdk, findings)

    # ---------- deterministic ----------

    def _deterministic(self, cands: list[Candidate], by_id: dict[str, ConventionRule], sdk) -> list:
        if not cands:
            return []
        instructions = JUDGE_INSTRUCTIONS + "\n\nThe rules:\n\n" + "\n\n".join(
            render_rule(by_id[c.data["rule_id"]]) for c in {c.data["rule_id"]: c for c in cands}.values()
            if c.data.get("rule_id") in by_id)
        judgments = sdk.judge(cands, instructions[:12_000])
        out = []
        for c, j in zip(cands, judgments, strict=False):
            rule = by_id.get(c.data.get("rule_id", ""))
            good = c.data.get("good")
            f = sdk.from_candidate(c, quotes=[c.data["quote"]] if c.data.get("quote") else [],
                                   possible_fix=(good if good and len(good) <= 400 else None))
            f.severity = clamp_severity(f.severity, rule.effective_severity if rule else "medium")
            if j.severity and SEVERITY_RANK.get(clamp_severity(j.severity), 9) < SEVERITY_RANK[f.severity]:
                f.severity = clamp_severity(j.severity)   # the judge may lower severity, never raise it
            if j.verdict == "confirm":
                f.confidence = max(0.0, min(1.0, j.confidence))
            elif j.verdict == "demote":
                f.confidence = min(f.confidence, j.confidence)
                f = sdk.demote(f, j.reason)
            if f.confidence < QUESTION_BELOW:
                f.question = True
            out.append(f)
        return out

    # ---------- model ----------

    def _packet(self, ctx, rules, cands, conv_path: str, source: str) -> str:
        parts = [f"PR: {ctx.title[:200]}", "", f"## Conventions ({'proposed snapshot' if source == 'snapshot' else source})",
                 "", "\n\n".join(render_rule(r) for r in rules)[:15_000], ""]
        if cands:
            parts += ["## Already flagged by pattern checks (don't repeat these)"]
            parts += [f"- {c.data.get('rule_id')} at {c.file}:{c.line}" for c in cands]
            parts.append("")
        parts += ["## Changed files", ""]
        used = sum(len(p) for p in parts)
        for path in self.reviewable_files(ctx, conv_path):
            d = ctx.diff[path]
            applicable = self.rules_for(rules, path, d.language)
            if not applicable or not d.patch or not d.added:
                continue
            block = (f"### {path} (rules that apply: {', '.join(r.id for r in applicable)})\n"
                     f"```diff\n{d.patch[:PACKET_FILE_CAP]}\n```\n")
            if used + len(block) > PACKET_CAP:
                parts.append(f"(more changed files omitted; use get_diff) {path}")
                continue
            parts.append(block)
            used += len(block)
        return "\n".join(parts)

    def _model_findings(self, ctx, bundle, rules, cands, sdk, source: str) -> list:
        conv_path = self.conventions_path(ctx)
        text = "\n\n".join(render_rule(r) for r in rules)
        toolbox = sdk.tools({"get_conventions": (TOOL_SPECS["get_conventions"], lambda _args: text)})
        ids = [r.rule for r in rules]
        res = sdk.loop(self.prompt(), self._packet(ctx, rules, cands, conv_path, source), toolbox=toolbox,
                       submit_props={"rule": {"type": "string", "enum": ids,
                                              "description": "conventions/C-NN: a rule listed in the conventions"}})
        by_id = {r.id: r for r in rules}
        taken = {(c.data.get("rule_id"), c.file, c.line) for c in cands}
        out = []
        for raw in res.findings:
            rid = norm_id(raw.get("rule", ""))
            where = {k: raw.get(k) for k in ("file", "line", "title", "rule")}
            if rid is None or rid not in by_id:
                self._drop(sdk, "schema_invalid", f"cites `{raw.get('rule')}`, which isn't a rule in conventions.md",
                           where)
                continue
            rule = by_id[rid]
            path, line = str(raw.get("file") or ""), raw.get("line")
            d = ctx.diff.get(path)
            if d is None or not isinstance(line, int) or line not in d.added:
                self._drop(sdk, "ignored", "not on a line this PR added", where)
                continue
            if not self.applies_file(rule, path, d.language):
                self._drop(sdk, "ignored", f"{rid} doesn't apply to {path}", where)
                continue
            if (rid, path, line) in taken:
                self._drop(sdk, "merged", f"already flagged by {rid}'s pattern", where)
                continue
            taken.add((rid, path, line))
            body = str(raw.get("body") or "").strip()
            if rid not in body[:40]:
                body = f"Per {rid}: {body}"
            raw = {**raw, "rule": rule.rule, "body": body,
                   "severity": clamp_severity(raw.get("severity"), rule.effective_severity)}
            f = sdk.to_finding(raw, deterministic=False)
            if f is None:
                continue
            f.deterministic = False
            if f.confidence < QUESTION_BELOW:
                f.question = True
            out.append(f)
        return out

    def _drop(self, sdk, reason: str, detail: str, finding: dict) -> None:
        sdk.dropped.append(Dropped(agent=self.name, reason=reason, stage="agent", detail=detail[:300],
                                   finding=finding))


def clamp_severity(sev, default: str = "medium") -> str:
    """Conventions are low or medium: anything higher becomes medium; unknown takes the rule's default."""
    s = str(sev or "").lower()
    if s in ("critical", "high", "medium"):
        return "medium"
    if s == "low":
        return "low"
    return default if default in ("low", "medium") else "medium"
