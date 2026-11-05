"""The conventions reviewer on throwaway repos: applicability, pattern rules, the model step and its guards."""

import re
from pathlib import Path

from bwr.runner import run_one
from bwr.sdk.client import ClientFactory, FakeClient, submit, tool_use
from bwr.testing import make_bundle

CONV_PATH = ".github/bandwidth-reviewer/conventions.md"
BASE_SRC = "import requests\n\n\ndef old():\n    return requests.get('https://a')\n"
HEAD_SRC = BASE_SRC + "\n\ndef new():\n    print('fetching')\n    return requests.get('https://b')\n"
# head lines: 8 def new, 9 print, 10 requests.get


def bundle_with(tmp_path, conv, base_extra=None, head=None):
    base = {"src/client.py": BASE_SRC, **({CONV_PATH: conv} if conv else {}), **(base_extra or {})}
    return make_bundle(tmp_path, base, head if head is not None else {"src/client.py": HEAD_SRC})


def model_finding(rule="conventions/C-02", line=9, severity="medium", confidence=0.92, **kw):
    return {"rule": rule, "file": "src/client.py", "line": line, "severity": severity, "confidence": confidence,
            "title": "Uses print instead of the logger", "body": "Use log.info here.",
            "evidence": [f"src/client.py:{line}"], **kw}


def test_applies_false_without_conventions(tmp_path, agent):
    b = bundle_with(tmp_path, None)
    a = agent.applies_to(b.ctx, b)
    assert not a.applies and a.reason == "no conventions set up for this repo"


def test_run_without_conventions_notes_learn(tmp_path, agent):
    b = bundle_with(tmp_path, None)
    res = run_one(agent, b, ClientFactory(mode="none"))
    assert res.status == "ok" and res.findings == []
    assert "Conventions not set up yet: `@bandwidth-reviewer learn`" in res.notes


def test_applies_false_when_no_changed_file_matches(tmp_path, agent):
    conv = "### C-01: Handlers use the query builder\nApplies to: `app/handlers/**`\n"
    b = bundle_with(tmp_path, conv, head={"docs/guide.md": "# Guide\n", "src/client.py": HEAD_SRC})
    a = agent.applies_to(b.ctx, b)
    assert not a.applies and a.reason == "no changed files match a convention"
    # a rule without globs applies to any changed source file, but not to docs
    b2 = bundle_with(tmp_path / "2", "### C-01: Log with the logger\n", head={"docs/guide.md": "# Guide\n"})
    assert not agent.applies_to(b2.ctx, b2).applies
    b3 = bundle_with(tmp_path / "3", "### C-01: Log with the logger\n")
    assert agent.applies_to(b3.ctx, b3).applies


def test_pattern_rule_fires_on_added_lines_only_without_model(tmp_path, agent, conv):
    b = bundle_with(tmp_path, conv)
    res = run_one(agent, b, ClientFactory(mode="none"))
    assert res.status == "ok"
    assert [(f.rule, f.file, f.line) for f in res.findings] == [("conventions/C-01", "src/client.py", 10)]
    f = res.findings[0]
    assert f.deterministic and f.severity == "medium" and f.title.startswith("Per C-01")
    assert f.quotes == ["return requests.get('https://b')"]
    assert f.possible_fix == "http.get(url)"
    assert any("model step didn't run" in n for n in res.notes)


def test_pattern_rule_respects_globs(tmp_path, agent, conv):
    head = {"scripts/tool.py": "import requests\nrequests.get('x')\n"}
    b = bundle_with(tmp_path, conv, head=head)
    res = run_one(agent, b, ClientFactory(mode="none"))
    assert res.findings == []     # C-01 applies to src/** only


def test_conventions_from_knowledge_snapshot(tmp_path, agent, conv):
    b = bundle_with(tmp_path, None)
    b.ctx.knowledge["conventions"] = {"text": conv}
    assert agent.applies_to(b.ctx, b).applies
    res = run_one(agent, b, ClientFactory(mode="none"))
    assert [f.line for f in res.findings] == [10]


def test_conventions_file_from_config(tmp_path, agent, conv):
    cfg = "version: 1\nagents:\n  conventions:\n    file: docs/conventions.md\n"
    b = bundle_with(tmp_path, None, base_extra={".github/bandwidth-reviewer.yml": cfg, "docs/conventions.md": conv})
    assert agent.conventions_path(b.ctx) == "docs/conventions.md"
    res = run_one(agent, b, ClientFactory(mode="none"))
    assert [f.rule for f in res.findings] == ["conventions/C-01"]


def test_conventions_added_by_the_pr_are_not_used(tmp_path, agent, conv):
    b = bundle_with(tmp_path, None, head={"src/client.py": HEAD_SRC, CONV_PATH: conv})
    assert not agent.applies_to(b.ctx, b).applies      # read at the merge base only


def test_model_finding_citing_nonexistent_rule_is_dropped(tmp_path, agent, conv, fake):
    b = bundle_with(tmp_path, conv)
    client = fake(findings=[model_finding(), model_finding(rule="conventions/C-99", title="Invented rule"),
                            model_finding(rule="security/sql", line=10)],
                  judgments=[{"index": 0, "verdict": "confirm", "confidence": 0.95, "reason": "direct call"}])
    res = run_one(agent, b, ClientFactory(fake=client))
    rules = sorted(f.rule for f in res.findings)
    assert rules == ["conventions/C-01", "conventions/C-02"]
    model = next(f for f in res.findings if f.rule == "conventions/C-02")
    assert not model.deterministic and model.body.startswith("Per C-02: ")
    dropped = [d for d in res.dropped if d.reason == "schema_invalid"]
    assert len(dropped) == 2 and any("C-99" in d.detail for d in dropped)


def test_model_finding_off_added_lines_or_duplicate_is_dropped(tmp_path, agent, conv, fake):
    b = bundle_with(tmp_path, conv)
    client = fake(findings=[model_finding(line=5), model_finding(rule="C-01", line=10)])
    res = run_one(agent, b, ClientFactory(fake=client))
    assert [(f.rule, f.line, f.deterministic) for f in res.findings] == [("conventions/C-01", 10, True)]
    reasons = sorted(d.reason for d in res.dropped)
    assert reasons == ["ignored", "merged"]


def test_severity_is_never_high(tmp_path, agent, fake):
    conv = "### C-01: Use the shared HTTP client\nPattern: `requests\\.get`\nSeverity: critical\n\n### C-02: No print\n"
    b = bundle_with(tmp_path, conv)
    client = fake(findings=[model_finding(severity="high")],
                  judgments=[{"index": 0, "verdict": "confirm", "confidence": 0.9, "reason": "x", "severity": "high"}])
    res = run_one(agent, b, ClientFactory(fake=client))
    assert len(res.findings) == 2
    assert {f.severity for f in res.findings} <= {"low", "medium"}


def test_judge_can_demote_but_not_drop_pattern_findings(tmp_path, agent, conv, fake):
    b = bundle_with(tmp_path, conv)
    client = fake(judgments=[{"index": 0, "verdict": "reject", "confidence": 0.4, "reason": "wrapper allowed"}])
    res = run_one(agent, b, ClientFactory(fake=client))
    assert len(res.findings) == 1
    f = res.findings[0]
    assert f.placement == "summary" and f.question and res.demoted == 1


def test_low_confidence_model_finding_is_a_question(tmp_path, agent, conv, fake):
    b = bundle_with(tmp_path, conv)
    client = fake(findings=[model_finding(confidence=0.7)], verdict_conf=0.9)
    res = run_one(agent, b, ClientFactory(fake=client))
    f = next(f for f in res.findings if f.rule == "conventions/C-02")
    assert f.question


def test_verify_rejection_drops_model_finding(tmp_path, agent, conv, fake):
    b = bundle_with(tmp_path, conv)
    client = fake(findings=[model_finding()], verdict="reject")
    res = run_one(agent, b, ClientFactory(fake=client))
    assert [f.rule for f in res.findings] == ["conventions/C-01"]
    assert any(d.reason == "rejected_by_verify" for d in res.dropped)


def test_model_gets_rules_and_only_listed_rule_ids(tmp_path, agent, conv, fake):
    b = bundle_with(tmp_path, conv)
    client = fake()
    run_one(agent, b, ClientFactory(fake=client))
    loop_req = next(r for r in client.requests if "submit_findings" in str(r["toolConfig"]))
    tools = {t["toolSpec"]["name"]: t["toolSpec"] for t in loop_req["toolConfig"]["tools"] if "toolSpec" in t}
    assert set(tools) == {"read_file", "grep", "get_diff", "get_conventions", "list_dir", "submit_findings"}
    rule_prop = tools["submit_findings"]["inputSchema"]["json"]["properties"]["findings"]["items"]["properties"]["rule"]
    assert rule_prop["enum"] == ["conventions/C-01", "conventions/C-02"]
    packet = loop_req["messages"][0]["content"][0]["text"]
    assert "### C-01: Use the shared HTTP client" in packet and "C-01 at src/client.py:10" in packet
    assert "src/client.py (rules that apply: C-01, C-02)" in packet


def test_get_conventions_tool_returns_the_repo_rules(tmp_path, agent, conv):
    b = bundle_with(tmp_path, conv)
    seen = []

    def answer(request):
        names = [t["toolSpec"]["name"] for t in request["toolConfig"]["tools"] if "toolSpec" in t]
        if "submit_findings" not in names:
            return tool_use(("submit_judgments", {"judgments": []}))
        last = request["messages"][-1]["content"]
        results = [blk["toolResult"]["content"][0]["text"] for blk in last if "toolResult" in blk]
        if not results:
            return tool_use(("get_conventions", {}))
        seen.extend(results)
        return submit([])

    run_one(agent, b, ClientFactory(fake=FakeClient(answer)))
    assert seen and "### C-02: Log with the logger, not print" in seen[0]


def test_agent_code_has_no_network_or_subprocess():
    folder = Path(__file__).resolve().parents[1]
    for name in ("agent.py", "learner.py", "conventions_md.py"):
        src = (folder / name).read_text()
        assert not re.search(r"^\s*(import|from)\s+(subprocess|socket|requests|urllib|http\.client|boto3)\b", src,
                             re.M), name
        assert not re.search(r"\b(exec|eval)\(", src), name
