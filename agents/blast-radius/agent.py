"""Blast radius as a production agent. The analysis is the prototype package `blast_radius` (graph, change
detection, impact walk, rule checks and its Converse loop), proven on the fixture eval; this adapter runs it
on the run bundle and converts its findings to the shared schema.

Deterministic: removed-but-still-used, arity mismatches and removed contract fields (prototype `source: rule`).
Model findings are behavior changes with a concrete failing example, and go through verify.
"""

from __future__ import annotations

from blast_radius.config import ConfigError, load_config
from blast_radius.pipeline import review

from bwr.agent import BaseAgent
from bwr.config import CONFIG_PATH
from bwr.models import AgentResult, Applicability

SEVERITY = {"critical": "critical", "high": "high", "medium": "medium", "low": "low", "info": "low"}


class Agent(BaseAgent):
    def applies_to(self, ctx, bundle) -> Applicability:
        if ctx.changed_symbols and any(set(s.changes) - {"added"} for s in ctx.changed_symbols):
            return Applicability(applies=True)
        contract_like = ("openapi", "swagger", ".proto", "schema.graphql", "/migrations/")
        if any(any(c in p.lower() for c in contract_like) for p in ctx.diff):
            return Applicability(applies=True)
        if any(d.status in ("removed", "renamed") for d in ctx.diff.values()):
            return Applicability(applies=True)
        return Applicability(applies=False, reason="no changed signatures, behavior or contracts")

    def _config(self, ctx, bundle):
        try:
            cfg = load_config(text=bundle.read(CONFIG_PATH, side="base"))
        except ConfigError:
            cfg = load_config()
        except Exception:   # noqa: BLE001 - product-format config the prototype doesn't know: use defaults
            cfg = load_config()
        mine = ctx.config.for_agent(self.name)
        extra = mine.model_extra or {}
        if isinstance(extra.get("hub_threshold"), int):
            cfg.br.hub_threshold = extra["hub_threshold"]
        if isinstance(extra.get("contract_globs"), list):
            cfg.br.contract_globs = list(cfg.br.contract_globs) + list(extra["contract_globs"])
        cfg.br.min_confidence = 0.0          # the shared findings pipeline applies the threshold
        cfg.max_comments = 50                # and the caps
        cfg.ignore_paths = list(cfg.ignore_paths) + list(ctx.config.ignore_paths)
        return cfg

    def run(self, ctx, bundle, cands, sdk) -> AgentResult:
        cfg = self._config(ctx, bundle)
        client = sdk.client("judge")
        model_id = sdk.model_id("judge") if client is not None else "none"
        if client is None:
            sdk._note_unavailable("judge", "no model available")
        r = review(bundle.git, cfg, ctx.repo, ctx.base, ctx.head, model_client=client, model_id=model_id,
                   title=ctx.title, body=ctx.body, pr_number=ctx.pr, merge_base=ctx.merge_base, workers=0)
        if r.agent is not None:
            t = sdk.telemetry
            t.turns += r.agent.turns
            t.model_calls += r.agent.turns
            t.input_tokens += r.agent.input_tokens
            t.output_tokens += r.agent.output_tokens
            t.cost_usd = round(t.cost_usd + r.agent.cost, 6)
            t.tool_calls += sum(len(x["tool_calls"]) for x in r.agent.log)
            if r.agent.status not in ("ok", "forced"):
                sdk.notes.append(f"The model step didn't finish ({r.agent.status}); rule findings are shown.")
        findings = []
        for placement, items in (("inline", r.agg.inline), ("summary", r.agg.summary_only)):
            for f in items:
                fd = ctx.diff.get(f.file)
                deterministic = f.source == "rule"
                built = sdk.to_finding({
                    "rule": f.rule_id if "/" in f.rule_id else f"blast-radius/{f.rule_id}", "severity": SEVERITY.get(f.severity, "medium"),
                    "confidence": f.confidence, "file": f.file, "line": f.line, "end_line": f.end_line,
                    "symbol": f.symbol, "affected": f.affected, "title": f.title, "body": f.body,
                    "suggestion": f.suggestion, "evidence": f.evidence or [f"{f.file}:{f.line}"],
                    "deterministic": deterministic, "kind": f.change,
                    "placement": placement if (fd and f.line in fd.valid) else "summary"})
                if built is not None:
                    findings.append(built)
        model_findings = [f for f in findings if not f.deterministic]
        verified = sdk.verify_all(model_findings) if model_findings and sdk.model_available("verify") else model_findings
        findings = [f for f in findings if f.deterministic] + verified
        if r.notes:
            sdk.notes.extend(n for n in r.notes if "Model step skipped" not in n)
        return self.result(sdk, findings)
