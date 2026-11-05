"""Infra agent: cost-relevant resource changes and a short list of performance problems (spec 7.5).

Cost (`infra/resource-change`) is deterministic: Terraform is parsed with python-hcl2 at base and head (never
run, modules never fetched), CDK and CloudFormation changes come from the source diff / parsed templates. The
judge may demote these, never drop them, and they stay without a model.

Performance (`infra/n-plus-one-query`, `infra/missing-pagination`, `infra/missing-timeout`,
`infra/blocking-call-in-request-path`) candidates come from added lines in changed functions. They are
`deterministic=False` because impact depends on data sizes the bot can't see: the model judges them, confirmed
ones become questions unless the judge says the code proves it, and they go through verify. Without a model
they are dropped with a note.
"""

from __future__ import annotations

import re

from bwr.agent import BaseAgent, is_test_path
from bwr.models import AgentResult, Applicability, Candidate

from .rules import cdk, cloudformation, perf, terraform
from .rules.code import cap_words, enclosing, functions, lang_of
from .rules.cost import RULE as COST_RULE
from .rules.cost import ResourceChange, body, group_body, group_title, title

TF_EXT = (".tf", ".tfvars")
GROUP_OVER = 4            # more resource changes than this in one file → one finding for the file
MAX_PERF = 30
MAX_COST = 30

CALL_HINT = re.compile(
    r"\bboto3\b|\bbotocore\b|@aws-sdk/|\.objects\.|\bsession\.(query|execute|get|scalars?)\(|\b(cursor|cur)\.execute|"
    r"\bpsycopg|\bsqlalchemy\b|\bprisma\.|\bgetRepository\(|Repository\b|\bsequelize\b|\bknex\b|"
    r"\b(requests|httpx)\.\w+\(|\burlopen\(|(?<![\w.])fetch\(|\baxios\b|\bCommand\(|"
    r"\.(get_item|put_item|query|scan|list_\w+|describe_\w+|get_object|put_object|invoke)\(|"
    r"\b(pool|db|conn|client)\.query\(|\btime\.sleep\(|readFileSync|execSync")


def _changed_function_lines(lang: str, lines: list[str], added: list[int]) -> list[str]:
    """Text of every function that contains an added line."""
    funcs = functions(lang, lines)
    out: dict[int, str] = {}
    for ln in added:
        for f in enclosing(funcs, ln)[:1]:
            out.setdefault(f.start, "\n".join(lines[f.start - 1: f.end]))
    return list(out.values())


class Agent(BaseAgent):
    # ---------- applies_to ----------

    def _cdk_repo(self, bundle) -> bool:
        return any(p == "cdk.json" or p.endswith("/cdk.json") for p in bundle.files())

    def _iac_files(self, ctx, bundle) -> dict[str, list[str]]:
        tf, cdk_files, cfn = [], [], []
        cdk_repo = None
        for p, d in sorted(ctx.diff.items()):
            low = p.lower()
            if low.endswith(TF_EXT):
                tf.append(p)
                continue
            if d.status == "removed":
                continue
            lang = lang_of(p, d.language)
            if lang in ("python", "js") and not is_test_path(p):
                text = bundle.read(p)
                if cdk.is_cdk_source(text):
                    if cdk_repo is None:
                        cdk_repo = self._cdk_repo(bundle)
                    if cdk_repo:
                        cdk_files.append(p)
                continue
            if low.endswith(cloudformation.CFN_EXT) and cloudformation.is_template(p, bundle.read(p)):
                cfn.append(p)
        return {"terraform": tf, "cdk": cdk_files, "cloudformation": cfn}

    def _call_files(self, ctx, bundle) -> list[str]:
        out = []
        for p, d in sorted(ctx.diff.items()):
            lang = lang_of(p, d.language)
            if d.status == "removed" or lang is None or is_test_path(p) or not d.added:
                continue
            lines = bundle.lines(p)
            for body_text in _changed_function_lines(lang, lines, d.added):
                if CALL_HINT.search(body_text):
                    out.append(p)
                    break
        return out

    def applies_to(self, ctx, bundle) -> Applicability:
        iac = self._iac_files(ctx, bundle)
        if any(iac.values()):
            return Applicability(applies=True)
        if self._call_files(ctx, bundle):
            return Applicability(applies=True)
        return Applicability(applies=False, reason="no infrastructure changes or AWS/database calls")

    # ---------- candidates ----------

    def candidates(self, ctx, bundle) -> list[Candidate]:
        self._notes: list[str] = []
        iac = self._iac_files(ctx, bundle)
        cands: list[Candidate] = []
        for p in iac["terraform"]:
            cands += self._terraform(ctx, bundle, p)
        for p in iac["cdk"]:
            cands += self._cdk(ctx, bundle, p)
        for p in iac["cloudformation"]:
            cands += self._cfn(ctx, bundle, p)
        if len(cands) > MAX_COST:
            self._notes.append(f"{len(cands) - MAX_COST} more cost-relevant changes weren't listed.")
            cands = sorted(cands, key=lambda c: c.severity != "medium")[:MAX_COST]
        perf_cands = self._perf(ctx, bundle)
        if len(perf_cands) > MAX_PERF:
            perf_cands = perf_cands[:MAX_PERF]
        return cands + perf_cands

    def _cost_candidates(self, ctx, path: str, rcs: list[ResourceChange], confidence: float) -> list[Candidate]:
        rcs = [rc for rc in rcs if rc.line]
        if not rcs:
            return []
        fd = ctx.diff.get(path)
        valid = set(fd.valid) if fd else set()

        def cand(line: int, t: str, b: str, sev: str, ev: list[int], sym: str | None, data: dict) -> Candidate:
            return Candidate(rule=COST_RULE, file=path, line=line, symbol=sym, title=t, detail=b, deterministic=True,
                             severity=sev, confidence=confidence,
                             evidence=[f"{path}:{x}" for x in dict.fromkeys(ev) if x],
                             data={"kind": "cost", "inline": line in valid, **data})

        if len(rcs) > GROUP_OVER:
            rcs = sorted(rcs, key=lambda r: r.line or 0)
            sev = "medium" if any(r.severity == "medium" for r in rcs) else "low"
            anchor = next((r for r in rcs if r.severity == "medium"), rcs[0])
            return [cand(anchor.line, group_title(path, rcs), group_body(rcs), sev,
                         [anchor.line] + [r.line for r in rcs if r is not anchor][:4], None,
                         {"resources": [r.label for r in rcs]})]
        return [cand(rc.line, title(rc), body(rc), rc.severity, rc.evidence or [rc.line], rc.label,
                     {"resources": [rc.label], "change": rc.kind}) for rc in rcs]

    def _terraform(self, ctx, bundle, path: str) -> list[Candidate]:
        fd = ctx.diff[path]
        is_vars = path.lower().endswith(".tfvars")
        base_path = fd.old_path or path
        docs = {}
        for side, p in (("base", base_path), ("head", path)):
            text = None
            if not (side == "head" and fd.status == "removed") and not (side == "base" and fd.status == "added"):
                text = bundle.read(p, side=side)
            if text is None:
                docs[side] = {}
                continue
            try:
                doc = terraform.parse(text)
            except terraform.ParseError as e:
                self._notes.append(f"Couldn't parse {path} at {side} ({e}); its cost changes weren't checked.")
                return []
            docs[side] = terraform.tfvars(doc) if is_vars else terraform.blocks(doc)
        rcs = terraform.diff(docs["base"], docs["head"], "tfvars" if is_vars else "terraform", self._notes, path)
        if fd.status == "removed":
            if rcs:
                names = ", ".join(f"`{r.label}`" for r in rcs[:6])
                self._notes.append(f"{path} was deleted, removing {len(rcs)} resource(s): {names}.")
            return []
        head, base = bundle.lines(path), bundle.lines(base_path, side="base")
        for rc in rcs:
            terraform.locate(rc, head, base, set(fd.added), set(fd.valid), fd.hunks, fd.patch)
        return self._cost_candidates(ctx, path, rcs, 0.95)

    def _cdk(self, ctx, bundle, path: str) -> list[Candidate]:
        fd = ctx.diff[path]
        lang = lang_of(path, fd.language) or "js"
        rcs = cdk.changes(bundle.lines(path), bundle.lines(fd.old_path or path, side="base"), fd.patch, lang)
        return self._cost_candidates(ctx, path, rcs, 0.8)

    def _cfn(self, ctx, bundle, path: str) -> list[Candidate]:
        fd = ctx.diff[path]
        docs = {}
        for side, p in (("base", fd.old_path or path), ("head", path)):
            text = bundle.read(p, side=side) if not (side == "base" and fd.status == "added") else None
            if not text:
                docs[side] = {}
                continue
            try:
                docs[side] = cloudformation.parse(p, text)
            except Exception as e:   # noqa: BLE001 - YAML/JSON errors: note and skip
                self._notes.append(f"Couldn't parse {path} at {side} ({type(e).__name__}); its cost changes "
                                   "weren't checked.")
                return []
        rcs = cloudformation.diff(docs["base"], docs["head"])
        head = bundle.lines(path)
        for rc in rcs:
            cloudformation.locate(rc, head, set(fd.added), set(fd.valid), fd.hunks)
        return self._cost_candidates(ctx, path, rcs, 0.85)

    def _perf(self, ctx, bundle) -> list[Candidate]:
        out: list[Candidate] = []
        for p, d in sorted(ctx.diff.items()):
            lang = lang_of(p, d.language)
            if d.status == "removed" or lang is None or is_test_path(p) or not d.added or not d.has_patch:
                continue
            if cdk.is_cdk_source(bundle.read(p)):
                continue      # infrastructure definitions, not request code
            for lead in perf.scan(p, lang, bundle.lines(p), set(d.added)):
                out.append(Candidate(
                    rule=lead.rule, file=lead.file, line=lead.line, symbol=lead.symbol, title=lead.title,
                    detail=cap_words(lead.detail), deterministic=False, severity=lead.severity,
                    confidence=lead.confidence, evidence=lead.evidence,
                    data={"kind": "perf", "possible_fix": lead.possible_fix, "proof_hint": lead.proof_hint,
                          "inline": lead.line in set(d.valid)}))
        return out

    # ---------- run ----------

    def run(self, ctx, bundle, cands, sdk) -> AgentResult:
        sdk.notes.extend(getattr(self, "_notes", []))
        cost = [c for c in cands if c.data.get("kind") == "cost"]
        perf_c = [c for c in cands if c.data.get("kind") == "perf"]
        findings = []
        has_model = sdk.model_available("judge")

        if not has_model and perf_c:
            sdk._note_unavailable("judge", "no model available")
            sdk.notes.append(f"{len(perf_c)} performance candidate(s) need the model to judge them and weren't "
                             "posted; cost findings are shown.")
            for c in perf_c:
                sdk.drop(c, "below_threshold", "no model available: performance candidates need the judge")
            perf_c = []

        judged = sdk.judge(cost + perf_c, self.prompt()) if (cost or perf_c) else []
        verdicts = {j.index: j for j in judged}

        for i, c in enumerate(cost):
            j = verdicts.get(i)
            f = sdk.from_candidate(c, placement="inline" if c.data.get("inline") else "summary")
            if j is not None and j.verdict == "demote":
                f = sdk.demote(f, j.reason)
            elif j is not None and j.severity and j.verdict == "confirm" and _lower(j.severity, f.severity):
                f.severity = j.severity
            findings.append(f)

        perf_findings = []
        for k, c in enumerate(perf_c):
            j = verdicts.get(len(cost) + k)
            if j is None or j.verdict == "unjudged":
                sdk.drop(c, "below_threshold", "the judge didn't answer for this candidate")
                continue
            if j.verdict == "reject":
                sdk.drop(c, "rejected_by_judge", j.reason)
                continue
            if j.verdict == "demote":
                sdk.drop(c, "rejected_by_judge", f"judge couldn't tell from the code: {j.reason}")
                continue
            proven = j.reason.strip().upper().startswith("PROVEN")
            f = sdk.from_candidate(
                c, confidence=j.confidence, question=not proven, possible_fix=c.data.get("possible_fix"),
                placement="inline" if c.data.get("inline") else "summary")
            if j.severity and _lower(j.severity, f.severity):
                f.severity = j.severity
            perf_findings.append(f)
        if perf_findings:
            perf_findings = sdk.verify_all(perf_findings)
        return self.result(sdk, findings + perf_findings)


def _lower(new: str, old: str) -> bool:
    rank = {"critical": 4, "high": 3, "medium": 2, "low": 1}
    return rank.get(new, 9) < rank.get(old, 0)
