"""The security agent (spec 7.1): exactly four rules, deterministic first.

  security/hardcoded-secret        added lines, shared masking patterns; verified formats skip the judge
  security/sql-interpolation       SQL built by interpolation reaching a query sink
  security/unsafe-deserialization  pickle / yaml.load / marshal / eval / node-serialize / vm on input
  security/endpoint-missing-auth   new or de-authed routes vs the repo's auth pattern; model-reviewed, summary only

Recipe: candidates → sdk.judge (deterministic ones can only be confirmed or demoted) → findings →
sdk.verify_all for the model-reviewed rule. Without a model, deterministic findings are returned unjudged and
endpoint-missing-auth candidates are dropped with a note. Secret values never leave this module: findings name
only the type and the first 4 characters.
"""

from __future__ import annotations

import logging

from bwr.agent import BaseAgent, is_test_path
from bwr.models import AgentResult, Applicability, Candidate, Finding
from bwr.sdk.masking import find_secrets, mask

from .rules import deserialization, routes, secrets, sql
from .rules.common import Source, lang_of, skipped_dir

TEXT_EXT = {"env", "yml", "yaml", "json", "toml", "ini", "cfg", "conf", "properties", "sh", "bash", "tf", "tfvars",
            "txt", "xml", "gradle", "pem", "key", "dockerfile", "envrc", "npmrc", "pypirc", "netrc"}
MAX_REPO_FILES = 5000


def _is_texty(path: str) -> bool:
    name = path.rsplit("/", 1)[-1].lower()
    ext = name.rsplit(".", 1)[-1] if "." in name else name
    return ext in TEXT_EXT or name.startswith((".env", "dockerfile"))


class Agent(BaseAgent):
    def applies_to(self, ctx, bundle) -> Applicability:
        for p, d in ctx.diff.items():
            if d.status == "removed":
                continue
            if lang_of(p, d.language) or _is_texty(p):
                return Applicability(applies=True)
        return Applicability(applies=False, reason="no Python, TypeScript, JavaScript or config files changed")

    # ------------------------------------------------------------ candidates

    def _sources(self, ctx, bundle) -> list[Source]:
        out = []
        for p, d in sorted(ctx.diff.items()):
            if d.status == "removed" or d.binary:
                continue
            lang = lang_of(p, d.language) or ("text" if _is_texty(p) else None)
            if lang is None:
                continue
            text = bundle.read(p)        # every changed file, whatever the size caps
            if text is None:
                continue
            out.append(Source(p, lang, text.splitlines(), set(d.added), set(d.valid)))
        return out

    def candidates(self, ctx, bundle) -> list[Candidate]:
        cands: list[Candidate] = []
        sources = self._sources(ctx, bundle)
        for src in sources:
            cands += secrets.scan(src)
            if src.lang in ("python", "js"):
                cands += sql.scan(src)
                cands += deserialization.scan(src)
        try:
            cands += self._route_candidates(ctx, bundle, [s for s in sources if s.lang in ("python", "js")])
        except Exception:   # noqa: BLE001 - the route finder is best effort; the other rules still report
            logging.getLogger("bwr").exception("security: route finder failed")
        return cands

    def _settings(self, ctx) -> dict:
        return dict(ctx.config.for_agent(self.name).model_extra or {})

    def _route_candidates(self, ctx, bundle, sources: list[Source]) -> list[Candidate]:
        knowledge = ctx.knowledge.get(self.name) or {}
        profile = (knowledge.get("repo_profile") or {}).get("auth_pattern") if isinstance(knowledge, dict) else None
        extra = routes.auth_markers_from_profile(profile) if profile else set()
        public = self._settings(ctx).get("public_routes") or []
        public = [str(x) for x in public] if isinstance(public, list) else [str(public)]
        public += routes.profile_public(profile)

        texts: dict[str, str] = {}
        for path in bundle.files()[:MAX_REPO_FILES * 4]:
            if len(texts) >= MAX_REPO_FILES:
                break
            if not lang_of(path) or skipped_dir(path) or is_test_path(path):
                continue
            t = bundle.read(path)
            if t and routes.interesting(path, t):
                texts[path] = t
        g = routes.repo_globals(texts, extra)
        dj = routes.django_paths(texts)
        changed = {s.path: s for s in sources}

        def parse_all(items: dict[str, str], side: str) -> list[routes.Route]:
            out = []
            for path, t in items.items():
                src = changed.get(path) if side == "head" and path in changed else Source(path, lang_of(path), t.splitlines())
                rs = routes.parse(src, extra)
                for r in rs:
                    if r.framework == "django" and r.handler in dj:
                        r.path, wrap = dj[r.handler]
                        r.auth += wrap
                out += rs
            routes.apply_globals(out, g)
            return out

        head_routes = parse_all(texts, "head")
        base_routes: dict[str, list[routes.Route]] = {}
        for path in changed:
            d = ctx.diff[path]
            if d.status == "added":
                base_routes[path] = []
                continue
            bt = bundle.read(d.old_path or path, side="base")
            base_routes[path] = parse_all({path: bt}, "base") if bt else []

        new_or_deauthed: list[tuple[routes.Route, str, routes.Route | None]] = []
        for r in head_routes:
            if r.file not in changed or is_test_path(r.file):
                continue
            src = changed[r.file]
            base = [b for b in base_routes.get(r.file, []) if set(b.keys) & set(r.keys)
                    or (r.framework == "django" and b.handler == r.handler)]
            if not base:
                if not src.touched(r.decl_line, r.def_line):
                    continue
                new_or_deauthed.append((r, "new", None))
            elif base[0].auth and not r.auth and not r.public:
                new_or_deauthed.append((r, "auth-removed", base[0]))
        candidate_ids = {id(r) for r, _, _ in new_or_deauthed}

        out: list[Candidate] = []
        for r, why, before in new_or_deauthed:
            if r.auth or r.public or routes.is_public_route(r, public) or routes.default_public(r):
                continue
            others = [x for x in head_routes if x.family == r.family and id(x) not in candidate_ids]
            share, marker, example = routes.pattern_summary(others)
            if why == "auth-removed":
                marker = marker or before.auth[0]
            if not extra and why == "new" and (len(others) < 2 or share < 0.6):
                continue
            if not marker:
                marker = sorted(extra)[0] if extra else None
            if not marker:
                continue
            src = changed[r.file]
            anchor = next((k for k in (r.decl_line, r.def_line) if k in src.added), None) \
                or next(iter(src.touched(r.decl_line, r.end_line)), None) \
                or next((k for k in range(max(1, r.decl_line - 2), r.def_line + 1) if k in src.valid), None)
            if anchor is None:
                continue
            key = r.keys[0]
            n_auth = sum(1 for x in others if x.auth)
            if why == "auth-removed":
                confidence = 0.9
                title = f"Auth check removed from {key}; it was protected by {before.auth[0]}"
            else:
                confidence = 0.85 if (extra or share >= 0.75) else 0.75
                title = f"New {key if key.startswith('view ') else 'route ' + key} has no auth check; other routes use {marker}"
            severity = "high" if set(r.methods) & routes.MUTATING else "medium"
            pattern_txt = (f"{n_auth} of {len(others)} other routes in this repo use `{marker}`" if others
                           else f"the repo profile says routes use `{marker}`")
            body = (f"`{r.handler}` serves `{key}` with no authentication: no auth decorator, guard or middleware, "
                    f"and no user check in its first lines. {pattern_txt[0].upper() + pattern_txt[1:]}, so this "
                    "endpoint is open to anyone who can reach the server. Add the repo's auth check, or list the "
                    "route under `agents.security.public_routes` if it's meant to be public.")
            fix = self._route_fix(r, marker, src)
            evidence = [f"{r.file}:{anchor}"]
            if r.def_line != anchor:
                evidence.append(f"{r.file}:{r.def_line}")
            if example is not None:
                evidence.append(f"{example.file}:{example.decl_line}")
            quotes = [q for q in (src.quote(k) for k in dict.fromkeys([r.decl_line, r.def_line])) if q]
            detail = (f"Route `{key}` (handler `{r.handler}`, {r.framework}) at {r.file}:{r.decl_line} is "
                      f"{'new in this PR' if why == 'new' else 'protected at the base commit but not at the head'}. "
                      f"Auth found on it: none. Repo pattern: {pattern_txt}"
                      + (f", e.g. {example.file}:{example.decl_line} ({', '.join(example.auth[:2])})" if example else "")
                      + ". Confirm if this endpoint exposes data or actions that need a logged-in user; reject if "
                      "it's clearly meant to be public (health check, login, webhook with its own signature check) "
                      "or auth is applied somewhere this view can't show.")
            out.append(Candidate(
                rule=routes.RULE, file=r.file, line=anchor, symbol=r.handler, title=title, detail=detail,
                deterministic=False, severity=severity, confidence=confidence, evidence=evidence,
                data={"body": body, "possible_fix": fix, "quotes": quotes, "kind": why, "placement": "summary"}))
        return out

    @staticmethod
    def _route_fix(r, marker: str, src: Source) -> str | None:
        m = marker.split(" (")[0]
        if r.framework in ("py", "django"):
            if m.startswith("Depends(") or m.startswith("dependencies="):
                inner = m.split("(", 1)[-1].rstrip(")") if m.startswith("Depends(") else m.split("=", 1)[1]
                return f"def {r.handler}(..., user=Depends({inner})):"
            deco = m if m.startswith("@") else f"@{m}"
            lines = [src.line(r.decl_line).strip()] if r.decl_line != r.def_line else []
            return "\n".join(lines + [deco, src.line(r.def_line).strip()])
        if r.framework == "nest":
            return f"@UseGuards({m})" if not m.startswith("@") else m
        path = r.path
        return f"{r.obj}.{r.methods[0].lower().replace('any', 'all')}('{path}', {m}, {r.handler})"

    # ------------------------------------------------------------ run

    def _build(self, sdk, c: Candidate, **overrides) -> Finding | None:
        d = c.data or {}
        fields = {k: d[k] for k in ("body", "example", "possible_fix", "suggestion", "quotes", "kind", "placement",
                                    "question") if d.get(k) not in (None, "", [])}
        fields.update(overrides)
        try:
            return sdk.from_candidate(c, **fields)
        except Exception as e:   # noqa: BLE001 - a malformed candidate is recorded, never raised
            sdk.drop(c, "schema_invalid", f"{type(e).__name__}: {str(e)[:200]}")
            return None

    @staticmethod
    def _scrub(f: Finding) -> Finding:
        """Belt and braces: no detected secret survives in any text a finding carries."""
        for name in ("title", "body", "example", "possible_fix", "suggestion", "details"):
            v = getattr(f, name)
            if v:
                setattr(f, name, mask(v))
        f.quotes = [q for q in f.quotes if not find_secrets(q)]
        if f.suggestion and find_secrets(f.suggestion):
            f.suggestion = None
        return f

    def run(self, ctx, bundle, cands, sdk) -> AgentResult:
        findings: list[Finding] = []
        direct = [c for c in cands if c.skip_judge]
        to_judge = [c for c in cands if not c.skip_judge]
        for c in direct:
            f = self._build(sdk, c)
            if f is not None:
                findings.append(f)

        model_findings: list[Finding] = []
        skipped_model = 0
        judgments = sdk.judge(to_judge, self.prompt()) if to_judge else []
        for c, j in zip(to_judge, judgments, strict=False):
            if j.verdict == "unjudged":
                if c.deterministic:
                    f = self._build(sdk, c)
                    if f is not None:
                        findings.append(f)
                else:
                    skipped_model += 1
                    sdk.drop(c, "rejected_by_verify", "not reviewed: no model available for a model-reviewed rule")
                continue
            if c.deterministic:
                if j.verdict == "confirm":
                    f = self._build(sdk, c, confidence=max(c.confidence, j.confidence))
                    if f is not None:
                        findings.append(f)
                else:   # demote (the SDK turns a reject of a deterministic candidate into a demote)
                    f = self._build(sdk, c)
                    if f is not None:
                        findings.append(sdk.demote(f, j.reason or "the model wasn't sure"))
                continue
            if j.verdict == "reject":
                sdk.drop(c, "rejected_by_judge", j.reason)
                continue
            f = self._build(sdk, c, confidence=j.confidence or c.confidence)
            if f is None:
                continue
            if j.verdict == "demote":
                f.question = True
            model_findings.append(f)
        if skipped_model:
            sdk.notes.append(f"endpoint-missing-auth needs the model: {skipped_model} route(s) without the repo's "
                             "auth check weren't reviewed.")
        if model_findings:
            findings += sdk.verify_all(model_findings)
        for f in findings:
            if f.rule == routes.RULE:
                f.placement = "summary"   # summary only until its eval precision reaches 0.90 (spec 7.1)
            self._scrub(f)
        return self.result(sdk, findings)
