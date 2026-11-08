"""The tests agent (spec 7.2): new or changed logic that no test exercises.

Candidates (deterministic, no model):
  tests/untested-function    a changed or added non-test function that no test reaches within 3 calls in the code
                             graph (a graph fact: deterministic), or whose lines no test ran (CI coverage)
  tests/untested-branch      a new branch in a changed function whose tests don't appear to exercise it
                             (heuristic: not deterministic), or whose new lines no test ran (coverage: deterministic)
  tests/tests-edited-to-match  a test whose expected values changed in the same PR as the code it checks
                             (summary only, phrased as a question)

The model (`sdk.judge`) decides which gaps matter; it may demote graph and coverage facts, never drop them. For
the most important gap it writes a test in the repo's framework, which must pass `rules/lint.py` before it is
shown (in `details`, never as a `suggestion`). At most one finding goes inline; without coverage data only a
function no test reaches may.
"""

from __future__ import annotations

import posixpath
import re

from bwr.agent import BaseAgent, is_test_path
from bwr.bundle import Bundle
from bwr.models import SEVERITY_RANK, AgentResult, Applicability, Candidate, Dropped, Finding

from .rules import branches as br
from .rules import frameworks as fw
from .rules import routes as rt
from .rules.lint import lint_test

RULE_FN = "tests/untested-function"
RULE_BRANCH = "tests/untested-branch"
RULE_EDITED = "tests/tests-edited-to-match"
FUNC_KINDS = {"function", "method"}
MAX_HOPS = 3
NODE_CAP = 400
HIGH_FAN_IN = 3
MAX_CANDIDATES = 40
MIN_TEXT_MATCH_NAME = 4
NOT_STATEMENTS = re.compile(r"^\s*(?:else\s*:|try\s*:|finally\s*:|\}?\s*else\s*\{?|\}\s*|@.*)\s*$")
ASSERTION = re.compile(r"^\s*(?:assert\b|self\.assert\w*\(|expect\s*\(|assert\w*\(|t\.(?:Error|Fatal)f?\(|"
                       r"(?:require|assert)\.\w+\()")
LITERAL = re.compile(r"""(?:'[^']*'|"[^"]*"|(?<![\w.])-?\d+(?:\.\d+)?)""")
FENCE = {"python": "python", "typescript": "ts", "javascript": "js", "go": "go"}


class Agent(BaseAgent):
    # ---------- applies_to ----------

    def applies_to(self, ctx, bundle) -> Applicability:
        if self.changed_source_files(ctx):
            return Applicability(applies=True)
        return Applicability(applies=False, reason="only tests or non-source files changed")

    # ---------- candidates (deterministic) ----------

    def candidates(self, ctx, bundle) -> list[Candidate]:
        graph = bundle.graph()[0]
        coverage = _coverage(ctx)
        changed = {(s.file, s.qualname): s for s in ctx.changed_symbols}
        head_files = bundle.files("head")
        test_files = [f for f in head_files if is_test_path(f)]
        routes = rt.build([f for f in head_files if not is_test_path(f)], bundle.read,
                          self.changed_source_files(ctx))
        out: list[Candidate] = []
        changed_ids: dict[str, str] = {}
        for path in self.changed_source_files(ctx):
            fd = ctx.diff[path]
            text = bundle.read(path)
            if text is None or br.is_generated(path, text):
                continue
            lines = text.splitlines()
            rows = [r for r in graph.symbols_in_file(path) if r["kind"] in FUNC_KINDS]
            owner: dict[str, list[int]] = {}
            for ln in fd.added:
                inner = [r for r in rows if r["start_line"] <= ln <= r["end_line"]]
                if inner:
                    best = min(inner, key=lambda r: r["end_line"] - r["start_line"])
                    owner.setdefault(best["id"], []).append(ln)
            for row in rows:
                if row["id"] not in owner:
                    continue
                changed_ids[row["id"]] = row["qualname"]
                cand = self._function_candidate(ctx, bundle, graph, row, lines, owner[row["id"]], fd,
                                                changed.get((path, row["qualname"])), coverage, test_files,
                                                routes)
                if cand is not None:
                    out.append(cand)
        out += self._edited_tests(ctx, bundle, graph, changed_ids)
        out.sort(key=lambda c: _importance_c(c), reverse=True)
        return out[:MAX_CANDIDATES]

    def _function_candidate(self, ctx, bundle, graph, row, lines, added, fd, changed_sym, coverage, test_files,
                            routes=None):
        path, start, end = row["file"], row["start_line"], row["end_line"]
        name, qual = row["name"], row["qualname"]
        lang = fd.language or fw.family(None, path)
        if name in br.TRIVIAL_NAMES or br.is_getter(lines, start, end, lang):
            return None
        doc = br.docstring_lines(lines, start, end, lang)
        real = [ln for ln in sorted(added) if ln not in doc and 1 <= ln <= len(lines)
                and not br.is_trivial_line(lines[ln - 1])]
        if not real:
            return None   # only comments, whitespace, logging or docstrings changed
        indent = br.body_indent(lines, start, end)
        branch_lines = [ln for ln in real if ln != start and br.is_branch_line(lines[ln - 1], lang)]
        if not branch_lines:
            branch_lines = [ln for ln in real if ln != start and br.is_early_exit(lines[ln - 1], indent)]
        labels = list(dict.fromkeys(br.branch_label(lines[ln - 1]) for ln in branch_lines))
        is_new = fd.status == "added" or bool(changed_sym and changed_sym.changes == ["added"])

        reach = _reach(graph, row["id"])
        mentioned: list[str] = []
        if not reach["tests"] and len(name) >= MIN_TEXT_MATCH_NAME:
            rx = re.compile(rf"\b{re.escape(name)}\b")
            mentioned = [f for f in test_files if rx.search(bundle.read(f) or "")]
        if not reach["tests"] and not mentioned and routes is not None:
            # Web tests request a URL and the router calls the view: count a test that requests the URL of this
            # function, or of a view that calls it within 3 hops, as reaching it.
            for handler in dict.fromkeys([name] + [c["qualname"].rsplit(".", 1)[-1] for c in reach["callers"]]):
                if routes.handles(handler):
                    mentioned += [f for f in routes.tests_reaching(handler, test_files, bundle.read)
                                  if f not in mentioned]
        reaching_files = [t["file"] for t in reach["tests"]] + mentioned
        closest = fw.closest_test_file(bundle, path, reaching_files)
        entry = bool(row["is_entry"]) or reach["entry"]
        fan_in = reach["fan_in"]
        severity = "medium" if entry or fan_in >= HIGH_FAN_IN else "low"
        anchor_fn = start if start in fd.valid else real[0]
        evidence = [f"{path}:{start}"]
        if closest:
            tline = next((t["line"] for t in reach["tests"] if t["file"] == closest), 1)
            if bundle.lines(closest):
                evidence.append(f"{closest}:{tline}")
        callers_txt = ", ".join(f"`{c['qualname']}` ({c['file']}:{c['line']})" for c in reach["callers"][:3])
        data = {"symbol_id": row["id"], "start_line": start, "end_line": end, "language": lang, "entry": entry,
                "fan_in": fan_in, "is_new": is_new, "closest_test": closest, "branches": labels,
                "tests": [f"{t['file']}:{t['line']} {t['qualname']}" for t in reach["tests"]][:10],
                "mentioned_in": mentioned[:5], "coverage": False, "inline_ok": False}
        code = "\n".join(f"{i:5d}{'+' if i in set(added) else ' '} {lines[i - 1][:200]}"
                         for i in range(start, min(end, start + 40) + 1))
        context = (f"Function `{qual}` ({'new' if is_new else 'changed'}) at {path}:{start}-{end}. "
                   f"Direct non-test callers: {fan_in}. Entry point / request path: {'yes' if entry else 'no'}.\n")

        cov = _cov_for(coverage, path) if coverage is not None else None
        if cov is not None:
            executable = [ln for ln in real if ln != start and not NOT_STATEMENTS.match(lines[ln - 1])]
            uncovered = [ln for ln in executable if ln not in cov]
            if not uncovered:
                return None   # CI coverage says the new lines ran
            ran_any = any(ln in cov for ln in range(start + 1, end + 1))
            data.update(coverage=True, inline_ok=True, uncovered=uncovered[:20])
            if not ran_any:
                title = f"`{qual}` has no test: coverage shows none of its lines ran"
                body = (f"CI coverage for this commit shows no test runs `{qual}`; none of its "
                        f"{len(executable)} new or changed lines ran." + _closest_txt(closest))
                return _cand(RULE_FN, path, anchor_fn, end, qual, title, body, context + code, True, severity, 0.95,
                             evidence, data)
            first = uncovered[0]
            label = br.branch_label(lines[first - 1])
            title = f"`{qual}`'s new `{label}` code never ran under test"
            body = (f"`{qual}` is tested, but CI coverage shows {len(uncovered)} new line(s) never ran, starting at "
                    f"line {first} (`{label}`). Add a test that takes this path." + _closest_txt(closest))
            ev = [f"{path}:{first}"] + evidence
            return _cand(RULE_BRANCH, path, first, None, qual, title, body, context + code, True, "low", 0.9,
                         ev, data)

        if not reach["tests"] and not mentioned:
            data["inline_ok"] = True
            title = f"`{qual}` has no test" + (f"; the new `{labels[0]}` branch is never exercised" if labels else "")
            body = (f"No test reaches `{qual}`: nothing in a test file calls it, directly or through up to "
                    f"{MAX_HOPS} calls.")
            if callers_txt:
                body += f" It's called from {callers_txt}" + (f" ({fan_in} callers in all)" if fan_in > 3 else "")
                body += ", on a request path." if entry else "."
            elif entry:
                body += " It's an entry point."
            if labels:
                body += " Its new branches (" + ", ".join(f"`{x}`" for x in labels[:3]) + ") never run under test."
            body += _closest_txt(closest)
            return _cand(RULE_FN, path, anchor_fn, end, qual, title, body, context + code, True, severity, 0.9,
                         evidence, data)

        if not branch_lines:
            return None
        # Tested function with a new branch: do its tests appear to exercise it? (heuristic)
        touched = {p for p, d in ctx.diff.items() if is_test_path(p) and d.added}
        if touched & set(reaching_files):
            return None   # the PR changed this function's tests too: assume they cover the new branch
        test_text = _tests_text(bundle, graph, reach["tests"], mentioned)
        lits = set()
        for ln in branch_lines:
            lits |= _distinctive_literals(lines[ln - 1])
        if any(lit in test_text for lit in lits):
            return None
        label = labels[0]
        names = ", ".join(f"`{t['qualname']}`" for t in reach["tests"][:3]) or ", ".join(f"`{m}`" for m in mentioned[:2])
        title = f"`{qual}`'s new `{label}` branch isn't exercised by its tests"
        body = (f"`{qual}` has tests ({names}), but none appear to exercise the new branch `{label}`: they weren't "
                f"changed in this PR and don't use the values it checks.")
        ev = [f"{path}:{branch_lines[0]}"] + evidence
        return _cand(RULE_BRANCH, path, branch_lines[0], None, qual, title, body, context + code, False, "low", 0.7,
                     ev, data)

    def _edited_tests(self, ctx, bundle, graph, changed_ids: dict[str, str]) -> list[Candidate]:
        """Test files whose only change in a hunk is the expected values of assertions, in a test that calls a
        function this PR changed. Summary-only questions."""
        out = []
        for path, fd in sorted(ctx.diff.items()):
            if fd.status != "modified" or not is_test_path(path) or not fd.patch:
                continue
            rows = graph.symbols_in_file(path)
            for ln, old, new in _assert_value_edits(fd.patch):
                inner = [r for r in rows if r["start_line"] <= ln <= r["end_line"]]
                if not inner:
                    continue
                test = min(inner, key=lambda r: r["end_line"] - r["start_line"])
                called = [changed_ids[c["dst"]] for c in graph.callees_of(test["id"]) if c["dst"] in changed_ids]
                if not called:
                    continue
                target = called[0]
                title = f"`{test['qualname']}` now expects a different result from `{target}`; is that intended?"
                body = (f"This PR changes `{target}` and, in the same PR, changes what `{test['qualname']}` expects "
                        f"(`{old.strip()[:60]}` → `{new.strip()[:60]}`). If the new behavior is intended, a test "
                        "that states why would help; if not, the test was edited to match a bug.")
                data = {"inline_ok": False, "coverage": False, "entry": False, "fan_in": 0, "branches": []}
                out.append(_cand(RULE_EDITED, path, ln, None, test["qualname"], title, body,
                                 f"Old assertion: {old.strip()}\nNew assertion: {new.strip()}", False, "low", 0.5,
                                 [f"{path}:{ln}"], data))
        return out

    # ---------- run: judge, place, generate ----------

    def run(self, ctx, bundle, cands, sdk) -> AgentResult:
        if not cands:
            return self.result(sdk, [])
        judgments = sdk.judge(cands, self._section("Judge"))
        kept: list[tuple[Candidate, Finding]] = []
        for c, j in zip(cands, judgments, strict=False):
            f = sdk.from_candidate(c, body=c.data.get("body") or c.title, kind=c.rule.split("/")[-1],
                                   question=c.rule == RULE_EDITED)
            if j.verdict == "reject":   # sdk.judge already turned rejects of deterministic candidates into demotes
                sdk.drop(f, "rejected_by_judge", j.reason)
                continue
            if j.verdict == "confirm":
                if not c.deterministic:
                    f.confidence = round(j.confidence, 3)
                if j.severity in SEVERITY_RANK and SEVERITY_RANK[j.severity] < f.rank:
                    f.severity = j.severity   # the model may lower severity, never raise it
            elif j.verdict == "demote":
                sdk.demote(f, j.reason)
            kept.append((c, f))

        for c, f in kept:
            if c.rule == RULE_EDITED or not c.deterministic:
                f.placement = "summary"
        eligible = [(c, f) for c, f in kept if f.placement == "inline" and not f.question and c.data.get("inline_ok")
                    and ctx.is_commentable(f.file, f.line)]
        best = max(eligible, key=lambda cf: _importance(cf[0], cf[1])) if eligible else None
        for _c, f in kept:
            if best is None or f is not best[1]:
                f.placement = "summary"

        target = best
        if target is None:
            gaps = [(c, f) for c, f in kept if c.rule != RULE_EDITED and not f.question]
            target = max(gaps, key=lambda cf: _importance(cf[0], cf[1])) if gaps else None
        if target is not None and sdk.model_available("judge"):
            self._generate_test(bundle, sdk, *target)
        return self.result(sdk, [f for _, f in kept])

    def _section(self, heading: str) -> str:
        text = self.prompt()
        m = re.search(rf"^## {re.escape(heading)}\s*$(.*?)(?=^## |\Z)", text, re.M | re.S)
        return m.group(1).strip() if m else ""

    def _generate_test(self, bundle, sdk, c: Candidate, f: Finding) -> None:
        lang = fw.family(c.data.get("language"), c.file)
        framework = fw.detect_framework(bundle, lang, c.file)
        if framework is None:
            return
        lines = bundle.lines(c.file)
        start, end = c.data["start_line"], c.data["end_line"]
        source = "\n".join(lines[start - 1:min(end, start + 120)])
        test_path = fw.suggested_test_path(c.file, framework, c.data.get("closest_test"))
        examples = _examples(bundle, c, lang)
        symbol = c.symbol or ""
        if lang == "python":
            imp = f"from {fw.python_module(c.file)} import {symbol.split('.')[0]}"
        elif lang in ("typescript", "javascript"):
            rel = posixpath.relpath(c.file.rsplit(".", 1)[0], posixpath.dirname(test_path) or ".")
            imp = f"import {{ {symbol.split('.')[0]} }} from '{rel if rel.startswith('.') else './' + rel}';"
        else:
            imp = f"same package as {c.file}"
        parts = [f"Framework: {framework}", f"Test file: {test_path}", f"How to import it: {imp}",
                 f"Gap: {f.title}", "", f"## Function under test ({c.file}:{start}-{end})", source, ""]
        for p, ex in examples:
            parts += [f"## Existing test, for style ({p})", ex, ""]
        ans = sdk.structured(self._section("Test writer"), "\n".join(parts), "write_test", {
            "framework": {"type": "string"}, "test_path": {"type": "string"}, "code": {"type": "string"}},
            role="judge", max_tokens=3000)
        if not ans or not isinstance(ans.get("code"), str):
            return
        code = _unfence(ans["code"])
        proposed = Bundle.normalize(str(ans.get("test_path") or ""))
        if proposed and is_test_path(proposed) and fw.family(None, proposed) == lang:
            test_path = proposed
        problems = lint_test(code, lang, fw.own_modules(bundle, lang, c.file), framework, symbol=symbol)
        if problems:
            sdk.dropped.append(Dropped(agent=self.name, reason="payload_rejected", stage="agent",
                                       detail=("generated test removed; finding kept: " + "; ".join(problems))[:300],
                                       finding={"file": f.file, "line": f.line, "title": f.title, "rule": f.rule}))
            f.details = ((f.details or "") + "\n\nA generated test was withheld: it failed the payload lint ("
                         + "; ".join(problems) + ").").strip()
            return
        block = (f"**Suggested test** for `{test_path}` ({framework}). Generated by the model; read it before "
                 f"committing.\n\n```{FENCE.get(lang or '', '')}\n{code.strip()}\n```")
        f.details = (block + ("\n\n" + f.details if f.details else "")).strip()


# ---------- helpers ----------

def _cand(rule, path, line, end_line, symbol, title, body, detail, deterministic, severity, confidence, evidence,
          data) -> Candidate:
    data = {**data, "body": body}
    return Candidate(rule=rule, file=path, line=line, end_line=end_line if end_line and end_line > line else None,
                     symbol=symbol, title=title, detail=(body + "\n\n" + detail)[:1500], deterministic=deterministic,
                     severity=severity, confidence=confidence, evidence=list(dict.fromkeys(evidence)), data=data)


def _importance_c(c: Candidate):
    return (SEVERITY_RANK[c.severity], bool(c.data.get("entry")), min(c.data.get("fan_in", 0), 10),
            c.rule == RULE_FN, c.deterministic, c.confidence)


def _importance(c: Candidate, f: Finding):
    return (f.rank, bool(c.data.get("entry")), min(c.data.get("fan_in", 0), 10), c.rule == RULE_FN,
            c.deterministic, f.confidence)


def _closest_txt(closest: str | None) -> str:
    return f" The closest test file is `{closest}`." if closest else " The repo has no test file for this code yet."


def _reach(graph, sym_id: str) -> dict:
    """Breadth-first walk over callers, up to 3 hops. Unlike `walk_callers` it doesn't sample hub callers, so a
    test of a widely used helper is never sampled away. Tests and entry points end a path."""
    tests, callers = [], []
    entry = False
    visited = {sym_id}
    frontier = [sym_id]
    direct: set[str] = set()
    for hop in range(1, MAX_HOPS + 1):
        nxt = []
        for node in frontier:
            for r in graph.callers_of(node):
                src = r["src"]
                if src in visited or len(visited) > NODE_CAP:
                    continue
                visited.add(src)
                item = {"file": r["file"], "line": r["line"], "qualname": r["qualname"], "hop": hop}
                if r["is_test"] or is_test_path(r["file"]):
                    tests.append(item)
                    continue
                if hop == 1:
                    direct.add(src)
                callers.append(item)
                if r["is_entry"] and not src.endswith(":<module>"):
                    entry = True
                    continue
                if r["confidence"] >= 0.3:
                    nxt.append(src)
        frontier = nxt
    return {"tests": tests, "callers": callers, "entry": entry, "fan_in": len(direct)}


def _coverage(ctx) -> dict[str, set[int]] | None:
    cov = (ctx.knowledge.get("tests") or {}).get("coverage") if isinstance(ctx.knowledge.get("tests"), dict) else None
    if not isinstance(cov, dict):
        return None
    out: dict[str, set[int]] = {}
    for k, v in cov.items():
        if not isinstance(k, str) or not isinstance(v, (list, tuple, set)):
            continue
        key = k.replace("\\", "/").removeprefix("./")
        out[key] = {int(x) for x in v if isinstance(x, int) or (isinstance(x, str) and x.isdigit())}
    return out


def _cov_for(cov: dict[str, set[int]], path: str) -> set[int] | None:
    if path in cov:
        return cov[path]
    for k, v in cov.items():
        if k.endswith("/" + path):
            return v
    return None


def _distinctive_literals(text: str) -> set[str]:
    out = set()
    for s in re.findall(r"""['"]([^'"]{3,})['"]""", text):
        out.add(s)
    out |= set(re.findall(r"\b([A-Z]\w*(?:Error|Exception))\b", text))
    for n in re.findall(r"(?<![\w.])-?\d+(?:\.\d+)?(?![\w.])", text):
        if n.lstrip("-") not in {"0", "1", "2", "0.0", "1.0"}:
            out.add(n)
    return out


def _tests_text(bundle, graph, tests: list[dict], mentioned: list[str]) -> str:
    chunks = []
    for t in tests[:20]:
        rows = [r for r in graph.symbols_in_file(t["file"])
                if r["kind"] != "module" and r["start_line"] <= t["line"] <= r["end_line"]]
        lines = bundle.lines(t["file"])
        if rows:
            r = min(rows, key=lambda r: r["end_line"] - r["start_line"])
            chunks.append("\n".join(lines[r["start_line"] - 1:r["end_line"]]))
        else:
            chunks.append("\n".join(lines))
    for m in mentioned[:5]:
        chunks.append(bundle.read(m) or "")
    return "\n".join(chunks)


def _examples(bundle, c: Candidate, lang: str | None) -> list[tuple[str, str]]:
    """One or two existing tests near the function, for style: the reaching tests first, then the closest file."""
    out = []
    for t in c.data.get("tests", [])[:2]:
        loc = t.split(" ", 1)[0]
        path, _, ln = loc.rpartition(":")
        lines = bundle.lines(path)
        if lines and ln.isdigit():
            i = int(ln)
            out.append((path, "\n".join(lines[max(0, i - 15):i + 10])))
    if not out and c.data.get("closest_test"):
        p = c.data["closest_test"]
        out.append((p, "\n".join(bundle.lines(p)[:40])))
    if not out:
        for p in bundle.files("head"):
            if is_test_path(p) and fw.family(None, p) == lang:
                out.append((p, "\n".join(bundle.lines(p)[:40])))
                break
    return out[:2]


def _unfence(code: str) -> str:
    s = code.strip("\n")
    m = re.fullmatch(r"\s*```[\w+-]*\n(.*?)\n?```\s*", s, re.S)
    return m.group(1) if m else s


def _assert_value_edits(patch: str) -> list[tuple[int, str, str]]:
    """(head line, old line, new line) for hunks where removed and added lines are assertions that differ only in
    literal values."""
    out = []
    target = 0
    removed: list[str] = []
    added: list[tuple[int, str]] = []

    def flush():
        if removed and added and len(removed) == len(added):
            for old, (ln, new) in zip(removed, added, strict=False):
                if (ASSERTION.match(old) and ASSERTION.match(new) and old.strip() != new.strip()
                        and LITERAL.sub("_", old).strip() == LITERAL.sub("_", new).strip()):
                    out.append((ln, old, new))
        removed.clear()
        added.clear()

    for raw in patch.splitlines():
        m = re.match(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@", raw)
        if m:
            flush()
            target = int(m.group(1))
            continue
        if raw.startswith("-") and not raw.startswith("---"):
            if added:
                flush()
            removed.append(raw[1:])
        elif raw.startswith("+") and not raw.startswith("+++"):
            added.append((target, raw[1:]))
            target += 1
        else:
            flush()
            if not raw.startswith("\\"):
                target += 1
    flush()
    return out
