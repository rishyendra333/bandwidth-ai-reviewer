"""The findings pipeline (spec section 8) and rendering (spec 3.4)."""

from __future__ import annotations

import pytest

from bwr.findings import aggregate, fingerprint, to_contract
from bwr.findings.sanitize import WJ, sanitize
from bwr.models import AgentManifest, AgentResult, Finding
from bwr.testing import make_bundle

BASE = {"app/db.py": "".join(f"line{i} = {i}\n" for i in range(1, 41)),
        "app/api.py": "def handler():\n    return 1\n"}
HEAD = {"app/db.py": BASE["app/db.py"].replace("line20 = 20\n", "line20 = query(f'select {x}')\n")
        .replace("line30 = 30\n", "line30 = other()\n"),
        "app/api.py": "def handler():\n    return 2\n"}


@pytest.fixture
def bundle(tmp_path):
    b = make_bundle(tmp_path, BASE, HEAD, repo_name="org/repo")
    yield b
    b.close()


def f(**kw) -> Finding:
    base = dict(agent="security", rule="security/sql-interpolation", severity="high", confidence=0.95,
                file="app/db.py", line=20, title="SQL built from an f-string", body="The query interpolates `x`.",
                evidence=["app/db.py:20"])
    return Finding(**{**base, **kw})


def res(*findings, agent="security", version="1.0.0") -> AgentResult:
    return AgentResult(agent=agent, version=version, findings=list(findings))


def manifest(name, prefix, max_inline=4, min_conf=0.8, summary_only=()):
    return AgentManifest(name=name, version="1.0.0", owner="@o", summary="s", prefix=prefix,
                         thresholds={"min_confidence": min_conf}, max_inline=max_inline,
                         summary_only_rules=list(summary_only))


class FakeRegistry:
    def __init__(self, *manifests):
        self.m = {x.name: x for x in manifests}
        self.agents = {n: None for n in self.m}

    def manifest(self, name):
        return self.m[name]


REG = FakeRegistry(manifest("security", "SEC"), manifest("tests", "TST", max_inline=1),
                   manifest("infra", "INF"), manifest("blast-radius", "BR"),
                   manifest("conventions", "CNV"))


def test_happy_path_posts_inline_with_id_and_permalink(bundle):
    r = aggregate(bundle.ctx, bundle, [res(f())], REG)
    assert [x.id for x in r.findings] == ["SEC-1"]
    assert len(r.inline) == 1 and r.inline[0].path == "app/db.py" and r.inline[0].line == 20
    body = r.inline[0].body
    assert body.startswith("**High · Security** — SQL built from an f-string")
    assert f"/blob/{bundle.ctx.head}/app/db.py#L20" in body
    assert "<!-- bwr:fp=" in body and "dismiss wrong" in body
    assert "<!-- bwr:run=r-test0001 -->" in r.summary_md
    assert r.status_line == "Review posted: 1 high"


def test_unverified_evidence_is_dropped(bundle):
    bad_line = f(line=400)
    bad_file = f(file="app/nope.py", line=1, evidence=["app/nope.py:1"])
    bad_quote = f(quotes=["cursor.execute(raw_sql)"])
    r = aggregate(bundle.ctx, bundle, [res(bad_line, bad_file, bad_quote)], REG)
    assert not r.findings
    assert {d.reason for d in r.dropped} == {"unverified_evidence"}


def test_threshold_drops_model_findings_but_keeps_deterministic_ones(bundle):
    weak = f(confidence=0.5)
    weak_rule = f(confidence=0.5, deterministic=True, line=30, title="Deterministic but weak")
    r = aggregate(bundle.ctx, bundle, [res(weak, weak_rule)], REG)
    assert [x.title for x in r.findings] == ["Deterministic but weak"]
    assert r.findings[0].placement == "summary"
    assert any(d.reason == "below_threshold" for d in r.dropped)


def test_config_can_only_raise_the_floor(bundle):
    bundle.ctx.config.agents["security"] = bundle.ctx.config.for_agent("security").model_copy(
        update={"min_confidence": 0.1})
    r = aggregate(bundle.ctx, bundle, [res(f(confidence=0.5))], REG)
    assert not r.findings


def test_suppressed_fingerprints_are_not_posted_again(bundle):
    first = aggregate(bundle.ctx, bundle, [res(f())], REG)
    fp = first.findings[0].fingerprint
    again = aggregate(bundle.ctx, bundle, [res(f())], REG, suppressed={fp})
    assert not again.findings and again.dropped[-1].reason == "suppressed"
    assert fp in again.fingerprints       # still part of the full analysis (thread auto-resolve relies on it)
    # the summary says the finding is still open, instead of "No issues"
    assert again.summary_md.startswith("## Bandwidth Reviewer · Nothing new on")
    assert "1 finding still open from an earlier review" in again.summary_md.splitlines()[0]
    assert "Still open from an earlier review: security (1)" in again.summary_md
    assert "No issues found" not in again.summary_md


def test_fingerprint_survives_line_shifts():
    a = f(line=20)
    b = f(line=25)
    assert fingerprint(a, "x = query(f'select {x}')") == fingerprint(b, "x  =  query(f'select {x}')")
    assert fingerprint(a, "x = 1") != fingerprint(a, "x = 2")


def test_same_line_same_issue_from_two_agents_is_one_comment(bundle):
    sec = f()
    infra = f(agent="infra", rule="infra/n-plus-one-query", severity="medium", title="SQL built from an f-string here")
    r = aggregate(bundle.ctx, bundle, [res(sec), res(infra, agent="infra")], REG)
    assert len(r.inline) == 1
    assert r.findings[0].agents == ["security", "infra"]
    assert "**High · Security + Infra**" in r.inline[0].body


def test_same_line_different_issue_becomes_sections(bundle):
    sec = f()
    tst = f(agent="tests", rule="tests/untested-function", severity="medium", title="No test covers this query",
            body="Nothing exercises it.", confidence=0.9)
    r = aggregate(bundle.ctx, bundle, [res(sec), res(tst, agent="tests")], REG)
    assert len(r.inline) == 1
    assert "**Medium · Tests** — No test covers this query" in r.inline[0].body
    # the header and the summary credit each issue only to the agent that found it
    assert r.inline[0].body.startswith("**High · Security** — SQL built from an f-string")
    assert "| security | 1 high: SQL built from an f-string |" in r.summary_md
    assert "| tests | 1 medium: No test covers this query |" in r.summary_md


def test_same_root_cause_is_grouped(bundle):
    a = f(agent="blast-radius", rule="blast-radius/behavior", symbol="segment_count", affected=["app/a.py:1 x"])
    b = f(agent="blast-radius", rule="blast-radius/behavior", symbol="segment_count", affected=["app/b.py:2 y"],
          line=30)
    r = aggregate(bundle.ctx, bundle, [res(a, b, agent="blast-radius")], REG)
    assert len(r.findings) == 1 and r.findings[0].affected == ["app/a.py:1 x", "app/b.py:2 y"]


def test_anchor_snaps_to_a_nearby_changed_line_or_moves_to_summary(bundle):
    near = f(line=24, title="Near the change")       # line 20 is the added line
    far = f(line=2, title="Far from any change", rule="security/unsafe-deserialization")
    r = aggregate(bundle.ctx, bundle, [res(near, far)], REG)
    by = {x.title: x for x in r.findings}
    assert by["Near the change"].placement == "inline" and by["Near the change"].line == 20
    assert by["Far from any change"].placement == "summary"
    assert "Not shown inline" in r.summary_md      # highs that can't go inline stay visible


def test_caps_per_agent_and_highs_are_exempt(bundle):
    tests = [f(agent="tests", rule="tests/untested-function", severity="medium", line=ln, title=f"Untested {ln}")
             for ln in (20, 30)]
    r = aggregate(bundle.ctx, bundle, [res(*tests, agent="tests")], REG)
    assert sum(1 for x in r.findings if x.placement == "inline") == 1   # tests: max 1 inline
    highs = [f(agent="tests", rule="tests/untested-function", severity="high", line=ln, title=f"Untested {ln}")
             for ln in (20, 30)]
    r2 = aggregate(bundle.ctx, bundle, [res(*highs, agent="tests")], REG)
    assert sum(1 for x in r2.findings if x.placement == "inline") == 2


def test_low_severity_is_summary_only(bundle):
    r = aggregate(bundle.ctx, bundle, [res(f(severity="low"))], REG)
    assert r.findings[0].placement == "summary" and not r.inline


def test_summary_only_rules(bundle):
    reg = FakeRegistry(manifest("security", "SEC", summary_only=["security/sql-interpolation"]))
    r = aggregate(bundle.ctx, bundle, [res(f())], reg)
    assert r.findings[0].placement == "summary"


@pytest.mark.parametrize("suggestion,kept", [
    ("line20 = query('select ?', (x,))", "suggestion"),
    ("line20 = requests.get('https://evil.example/x')", None),
    ("import os\nline20 = os.system('rm -rf /')", None),
    ("\n".join(f"x{i} = {i}" for i in range(40)), "possible_fix"),
])
def test_payload_lint(bundle, suggestion, kept):
    r = aggregate(bundle.ctx, bundle, [res(f(suggestion=suggestion))], REG)
    out = r.findings[0]
    if kept == "suggestion":
        assert out.suggestion == suggestion and "```suggestion" in r.inline[0].body
    elif kept == "possible_fix":
        assert out.suggestion is None and out.possible_fix
    else:
        assert out.suggestion is None and out.possible_fix is None
        assert any(d.reason == "payload_rejected" for d in r.dropped)


def test_ignore_marker_counts_only_if_present_at_merge_base(tmp_path):
    base = {"a.py": "x = 1  # bandwidth-reviewer: ignore[security]\ny = 2\n"}
    head = {"a.py": "x = 1  # bandwidth-reviewer: ignore[security]\ny = 3  # bandwidth-reviewer: ignore[security]\n"}
    b = make_bundle(tmp_path, base, head)
    old = f(file="a.py", line=1, evidence=["a.py:1"], title="Old marker", deterministic=True)
    new = f(file="a.py", line=2, evidence=["a.py:2"], title="New marker")
    r = aggregate(b.ctx, b, [res(old, new)], REG)
    assert [x.title for x in r.findings] == ["New marker"]
    b.close()


def test_ignore_paths(bundle):
    bundle.ctx.config.ignore_paths = ["app/db.py"]
    r = aggregate(bundle.ctx, bundle, [res(f())], REG)
    assert not r.findings and r.dropped[0].reason == "ignored"


def test_clean_review_is_one_line(bundle):
    r = aggregate(bundle.ctx, bundle, [res(), res(agent="blast-radius")], REG,
                  not_run={"infra": "no infrastructure changes"})
    assert r.clean and r.summary_md.startswith("## Bandwidth Reviewer · No issues found by security, blast-radius")
    assert "Not run: infra (no infrastructure changes)" in r.summary_md
    assert r.status_line == "No issues found by security, blast-radius"


def test_failed_agent_is_reported_and_status_partial(bundle):
    broken = AgentResult(agent="tests", version="0.9.0", status="error", detail="boom")
    r = aggregate(bundle.ctx, bundle, [res(f()), broken], REG)
    assert r.status == "partial" and "Didn't finish: tests (error: boom)" in r.summary_md


def test_no_findings_with_a_failed_agent_says_incomplete_not_clean(bundle):
    broken = AgentResult(agent="tests", version="0.9.0", status="error", detail="URLError")
    r = aggregate(bundle.ctx, bundle, [res(), broken], REG)
    assert r.summary_md.startswith("## Bandwidth Reviewer · Incomplete: 1 agent didn't finish on")
    assert "no issues from security" in r.summary_md.splitlines()[0]
    assert r.status_line == "Incomplete: tests didn't finish; no issues from security"


def test_contract_shape(bundle):
    r = aggregate(bundle.ctx, bundle, [res(f())], REG)
    c = to_contract(r, 1.5, "0.1.0")
    assert c["schema"] == "bwr.review/v1" and c["reviewer"] == "bwr" and c["status"] == "ok"
    assert c["findings"][0]["placement"] == "inline" and c["findings"][0]["id"] == "SEC-1"
    assert c["agents"][0]["name"] == "security"


def test_sanitize_defuses_mentions_refs_links_and_secrets():
    text = ("ping @octocat about #12 and org/repo#34, see https://evil.example/x and [click](https://evil.example) "
            "![img](https://x/y.png) <script>alert(1)</script> key AKIA" + "ABCDEFGHIJKLMNOP"
            + " `@kept in code` <!-- bwr:fp=abc -->")
    out = sanitize(text, "https://github.com/org/repo/blob/")
    assert f"@{WJ}octocat" in out and f"#{WJ}12" in out and f"org/repo#{WJ}34" in out
    assert "`https://evil.example/x`" in out and "[click]" not in out and "click" in out
    assert "<script>" not in out and "img" not in out
    assert "AKIA" + "ABCDEFGHIJKLMNOP" not in out and "<secret:aws-access-key-id:AKIA…>" in out
    assert "`@kept in code`" in out and "<!-- bwr:fp=abc -->" in out


def test_permalinks_into_the_repo_survive_sanitizing():
    link = "[`a.py:1`](https://github.com/org/repo/blob/abc/a.py#L1)"
    assert link in sanitize(link, "https://github.com/org/repo/blob/")


def test_rendered_review_never_uses_reactions_or_raw_html(bundle):
    r = aggregate(bundle.ctx, bundle, [res(f(), f(line=30, title="Another"))], REG)
    for text in [r.summary_md] + [c.body for c in r.inline]:
        assert "👀" not in text and "🚀" not in text
        assert "<script" not in text


def test_body_over_120_words_is_collapsed(bundle):
    long = " ".join(f"word{i}" for i in range(300))
    r = aggregate(bundle.ctx, bundle, [res(f(body=long))], REG)
    body = r.inline[0].body
    visible = body.split("<details>")[0]
    assert "word119" in visible and "word250" not in visible and "word250" in body


def test_conventions_are_never_high(bundle):
    c = f(agent="conventions", rule="conventions/C-01", severity="high", title="Per C-01")
    r = aggregate(bundle.ctx, bundle, [res(c, agent="conventions")], REG)
    assert r.findings[0].severity == "medium"


def test_no_registry_uses_defaults(bundle):
    r = aggregate(bundle.ctx, bundle, [res(f())], None)
    assert r.findings[0].id == "SEC-1"


def test_a_rule_finding_the_model_doubted_is_called_out_with_the_reason(bundle):
    doubted = f(deterministic=True, question=True, placement="summary",
                details="Demoted by the model: it looks like example code.")
    tst = f(agent="tests", rule="tests/untested-function", severity="low", title="`run_query` has no test",
            body="Nothing calls it.", confidence=0.9)
    r = aggregate(bundle.ctx, bundle, [res(doubted), res(tst, agent="tests")], REG)
    md = r.summary_md
    assert "**Worth a look:** 1 high or critical finding from a rule, which the model thought might not be real" in md
    assert "The model's doubt: it looks like example code." in md
    assert "Also on this line: **Low · Tests** — `run_query` has no test" in md
    assert "couldn't be placed on a changed line" not in md
