"""The blast-radius agent (spec 7.4): code outside the diff that this PR can break.

Recipe, the same shape as every other agent:
  1. candidates (deterministic, no model): the platform's code graph and change detection give the changed
     symbols; `rules/impact.py` walks their callers, `rules/contracts.py` diffs OpenAPI contracts, and
     `rules/checks.py` reports removed-but-still-used names, arity mismatches and removed contract fields.
  2. model step (`sdk.loop`): a packet of changed symbols and the callers the PR didn't update; the model
     reads callers with the shared tools and reports behavior changes, each with a concrete failing example.
  3. `sdk.verify_all` on model findings. Rule findings are deterministic: the shared pipeline may demote them,
     never drop them.
"""

from __future__ import annotations

from bwr.agent import BaseAgent
from bwr.code.changes import detect_changes
from bwr.code.defaults import ignores
from bwr.models import AgentResult, Applicability, Candidate

from .rules.checks import run_checks
from .rules.config import settings
from .rules.contracts import contract_changes
from .rules.impact import analyze, build_packet

SEVERITY = {"critical": "critical", "high": "high", "medium": "medium", "low": "low", "info": "low"}
CHANGES = ["removed", "renamed", "moved", "signature", "behavior", "export", "contract"]
CONTRACT_HINTS = ("openapi", "swagger", ".proto", "schema.graphql", "/migrations/")


class Agent(BaseAgent):
    def applies_to(self, ctx, bundle) -> Applicability:
        if ctx.changed_symbols and any(set(s.changes) - {"added"} for s in ctx.changed_symbols):
            return Applicability(applies=True)
        if any(any(c in p.lower() for c in CONTRACT_HINTS) for p in ctx.diff):
            return Applicability(applies=True)
        if any(d.status in ("removed", "renamed") for d in ctx.diff.values()):
            return Applicability(applies=True)
        return Applicability(applies=False, reason="no changed signatures, behavior or contracts")

    # ------------------------------------------------------------ analysis

    def _analysis(self, ctx, bundle):
        """Graph → changed symbols → impacts → contracts → rule findings. Cached per bundle."""
        cached = getattr(bundle, "_blast_radius", None)
        if cached is not None:
            return cached
        cfg, problem = settings(ctx.config.for_agent(self.name).model_extra)
        graph, idx = bundle.graph(entry_globs=cfg.entry_points)
        dc = bundle.diff_context()
        cs = detect_changes(bundle.git, dc, ctx.repo, ignores(ctx.config.ignore_paths), cfg.test_globs,
                            cfg.contract_globs, idx.files)
        contracts, raw_contracts = contract_changes(bundle.git, dc, cs.contract_files, idx.texts)
        cs.unparsed.extend(p for p in raw_contracts if p not in cs.unparsed)
        impacts = analyze(graph, dc, cs, idx.texts, cfg)
        rule_findings = run_checks(cfg, graph, dc, impacts, contracts)
        notes = [f"Config problem, defaults used: {problem}."] if problem else []
        if idx.partial:
            notes.append("The code graph is partial for this repo (size caps); some callers may be missing.")
        text_only = sorted({p.rsplit(".", 1)[-1] for p in idx.text_only if "." in p})
        if text_only:
            notes.append(f"No grammar for {', '.join('.' + x for x in text_only)} files; they were searched as text.")
        out = dict(cfg=cfg, dc=dc, cs=cs, contracts=contracts, impacts=impacts, rule_findings=rule_findings,
                   texts=idx.texts, notes=notes)
        bundle._blast_radius = out
        return out

    def candidates(self, ctx, bundle) -> list[Candidate]:
        a = self._analysis(ctx, bundle)
        out = []
        for f in a["rule_findings"]:
            out.append(Candidate(
                rule=f.rule_id if "/" in f.rule_id else f"blast-radius/{f.rule_id}", file=f.file, line=f.line,
                end_line=f.end_line, symbol=f.symbol, title=f.title, detail=f.body, deterministic=True,
                severity=SEVERITY.get(f.severity, "medium"), confidence=f.confidence,
                evidence=f.evidence or [f"{f.file}:{f.line}"],
                data={"affected": f.affected, "kind": f.change, "suggestion": f.suggestion}))
        return out

    # ------------------------------------------------------------ findings

    def run(self, ctx, bundle, cands, sdk) -> AgentResult:
        a = self._analysis(ctx, bundle)
        sdk.notes.extend(a["notes"])
        findings = []
        for c in cands:
            findings.append(self._place(ctx, sdk.from_candidate(
                c, affected=c.data.get("affected") or [], kind=c.data.get("kind"),
                suggestion=c.data.get("suggestion"))))
        has_work = bool(a["impacts"] or a["contracts"] or a["cs"].unparsed)
        if has_work and sdk.model_available("judge"):
            findings += self._model_findings(ctx, a, cands, sdk)
        elif has_work:
            sdk._note_unavailable("judge", "no model available")
        return self.result(sdk, findings)

    def _model_findings(self, ctx, a, cands, sdk) -> list:
        packet = build_packet(a["dc"], a["impacts"], a["contracts"], a["rule_findings"], a["cs"], a["texts"])
        res = sdk.loop(self.prompt(), packet, submit_props={
            "change": {"type": "string", "enum": CHANGES, "description": "What kind of change breaks the callers"}},
            submit_required=["affected"])
        built = []
        rule_keys = {(c.symbol, frozenset(c.data.get("affected") or [])) for c in cands}
        for raw in res.findings:
            raw = dict(raw)
            change = raw.pop("change", None) or "behavior"
            raw["rule"] = f"blast-radius/{change if change in CHANGES else 'behavior'}"
            affected = [str(x) for x in raw.get("affected") or []]
            if not affected:
                sdk.dropped.append(self._dropped(raw, "schema_invalid", "no affected caller named"))
                continue
            # a model finding that only restates a rule finding about the same symbol and callers
            if any(sym == raw.get("symbol") and set(affected) <= set(aff) for sym, aff in rule_keys):
                continue
            f = sdk.to_finding(raw, kind=change, deterministic=False)
            if f is not None:
                built.append(self._place(ctx, f))
        return sdk.verify_all(built) if built and sdk.model_available("verify") else built

    @staticmethod
    def _place(ctx, f):
        fd = ctx.diff.get(f.file)
        if not (fd and f.line in fd.valid):
            f.placement = "summary"
        return f

    def _dropped(self, raw, reason, detail):
        from bwr.models import Dropped
        return Dropped(agent=self.name, reason=reason, stage="agent", detail=detail,
                       finding={k: raw.get(k) for k in ("file", "line", "title", "rule")})

