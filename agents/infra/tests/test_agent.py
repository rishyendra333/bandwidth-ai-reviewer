"""End to end through bwr.runner.run_one: applies_to, judge → question → verify, and no-model behavior."""

from __future__ import annotations

from bwr.registry import load_registry

PY_BASE = {"app/orders.py": "def load(ids):\n    return []\n"}
N1_HEAD = {"app/orders.py": ("import requests\n\n\ndef load(ids):\n    out = []\n    for oid in ids:\n"
                             "        out.append(requests.get(f'https://api/orders/{oid}', timeout=5))\n"
                             "    return out\n")}
SLEEP_HEAD = {"app/orders.py": ("import time\n\n\nasync def load(request):\n    time.sleep(2)\n    return []\n")}
TF_BASE = {"main.tf": 'resource "aws_instance" "web" {\n  instance_type = "t3.micro"\n}\n'}
TF_HEAD = {"main.tf": 'resource "aws_instance" "web" {\n  instance_type = "t3.small"\n}\n'}


def test_manifest_and_aliases():
    reg = load_registry(only=["infra"])
    m = reg.manifest("infra")
    assert (m.version, m.prefix, m.priority, m.max_inline, m.min_confidence) == ("0.9.0", "INF", 50, 4, 0.8)
    assert m.models == {"judge": "sonnet", "screen": "haiku", "verify": "sonnet"}
    assert m.tools == ["read_file", "grep", "get_diff", "get_symbol", "get_callers"]
    assert reg.resolve("perf") == "infra" and reg.resolve("cost") == "infra"


def test_applies_to_false_for_docs_only(agent, bundle):
    b = bundle({"README.md": "a\n", "docs/guide.md": "x\n"}, {"README.md": "b\n", "docs/guide.md": "y\n"})
    a = agent.applies_to(b.ctx, b)
    assert not a.applies and a.reason == "no infrastructure changes or AWS/database calls"


def test_applies_to_false_for_plain_code(agent, bundle):
    b = bundle({"app/util.py": "def add(a, b):\n    return a + b\n"},
               {"app/util.py": "def add(a, b):\n    return b + a\n"})
    assert not agent.applies_to(b.ctx, b).applies


def test_applies_to_true_for_terraform_and_db_calls(agent, bundle):
    b = bundle(TF_BASE, TF_HEAD)
    assert agent.applies_to(b.ctx, b).applies
    b2 = bundle(PY_BASE, N1_HEAD)
    assert agent.applies_to(b2.ctx, b2).applies


def test_perf_findings_are_questions(agent, bundle, run, judge):
    res = run(agent, bundle(PY_BASE, N1_HEAD), judge(verdict="confirm", reason="ids comes from the caller"))
    [f] = [f for f in res.findings if f.rule == "infra/n-plus-one-query"]
    assert f.question is True and f.deterministic is False
    assert f.line == 7 and f.placement == "inline"
    assert f.possible_fix
    assert len(f.title) <= 100 and len(f.body.split()) <= 120


def test_proven_perf_finding_is_not_a_question(agent, bundle, run, judge):
    res = run(agent, bundle(PY_BASE, SLEEP_HEAD),
              judge(reason="PROVEN: time.sleep inside async def blocks the loop"))
    [f] = [f for f in res.findings if f.rule == "infra/blocking-call-in-request-path"]
    assert f.question is False


def test_judge_reject_drops_perf_candidate(agent, bundle, run, judge):
    res = run(agent, bundle(PY_BASE, N1_HEAD), judge(verdict="reject", reason="ids has at most 3 items"))
    assert not [f for f in res.findings if f.rule.startswith("infra/n-plus")]
    assert any(d.reason == "rejected_by_judge" for d in res.dropped)


def test_verify_rejection_drops_perf_finding(agent, bundle, run, judge):
    res = run(agent, bundle(PY_BASE, N1_HEAD), judge(verify="reject"))
    assert not [f for f in res.findings if f.rule == "infra/n-plus-one-query"]
    assert any(d.reason == "rejected_by_verify" for d in res.dropped)


def test_no_model_keeps_cost_findings_only(agent, bundle, run):
    base = {**TF_BASE, **PY_BASE}
    head = {**TF_HEAD, **N1_HEAD}
    res = run(agent, bundle(base, head))     # ClientFactory(mode="none")
    assert res.status == "ok"
    assert [f.rule for f in res.findings] == ["infra/resource-change"]
    assert any("performance candidate" in n for n in res.notes)
    assert any(d.reason == "below_threshold" and "no model" in d.detail for d in res.dropped)


def test_evidence_exists_at_head(agent, bundle, run, judge):
    b = bundle({**TF_BASE, **PY_BASE}, {**TF_HEAD, **N1_HEAD})
    res = run(agent, b, judge())
    assert res.findings
    for f in res.findings:
        assert f.line in b.ctx.diff[f.file].added
        for ev in f.evidence:
            path, _, ln = ev.rpartition(":")
            assert b.line(path, int(ln)) is not None
