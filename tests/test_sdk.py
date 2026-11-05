"""Agent SDK (spec 5.3): loop budgets, judge rules, verify, record/replay, masking, tool confinement."""

from __future__ import annotations

import json

import pytest

from bwr.models import AgentManifest, Candidate
from bwr.sdk import AgentSDK
from bwr.sdk.client import (ClientFactory, ConverseRuleError, FakeClient, NoRecording, RecordingClient, ReplayClient,
                            check_messages, submit, text_reply, tool_use)
from bwr.sdk.masking import find_secrets, mask
from bwr.sdk.tools import ToolBox, compile_pattern
from bwr.testing import make_bundle

M = AgentManifest(name="demo", version="1.0.0", owner="@o", summary="s", prefix="DEM",
                  tools=["read_file", "grep", "list_dir", "get_diff"], models={"judge": "sonnet", "verify": "sonnet"},
                  budgets={"turns": 4, "input_tokens": 50_000, "output_tokens": 1000, "seconds": 120})


@pytest.fixture
def bundle(tmp_path):
    b = make_bundle(tmp_path, {"a.py": "def f():\n    return 1\n", "secret.txt": "x\n"},
                    {"a.py": "def f():\n    return 2\n", "b.py": "TOKEN = 'ghp_" + "a" * 36 + "'\n"})
    yield b
    b.close()


def sdk_with(bundle, responses) -> AgentSDK:
    return AgentSDK(M, bundle, ClientFactory(fake=FakeClient(responses)))


def test_loop_runs_tools_and_returns_findings(bundle):
    finding = {"rule": "demo/x", "file": "a.py", "line": 2, "severity": "medium", "confidence": 0.9,
               "title": "t", "body": "b", "evidence": ["a.py:2"]}
    sdk = sdk_with(bundle, [tool_use(("read_file", {"path": "a.py"})), submit([finding])])
    res = sdk.loop("system", "packet")
    assert res.status == "ok" and res.findings[0]["file"] == "a.py"
    assert sdk.telemetry.turns == 2 and sdk.telemetry.tool_calls == 1


def test_loop_retries_invalid_findings_once(bundle):
    bad = {"rule": "demo/x", "file": "a.py"}
    good = {"rule": "demo/x", "file": "a.py", "line": 2, "severity": "low", "confidence": 0.8, "title": "t",
            "body": "b", "evidence": ["a.py:2"]}
    sdk = sdk_with(bundle, [submit([bad]), submit([good])])
    res = sdk.loop("s", "p")
    assert res.status == "ok" and len(res.findings) == 1


def test_loop_forces_a_finish_when_the_turn_budget_runs_out(bundle):
    reads = [tool_use(("grep", {"pattern": "def"})) for _ in range(3)]
    sdk = sdk_with(bundle, reads + [submit([])])
    res = sdk.loop("s", "p")
    assert res.status == "forced"


def test_judge_cannot_reject_a_deterministic_candidate(bundle):
    cands = [Candidate(rule="demo/a", file="a.py", line=2, title="det", deterministic=True),
             Candidate(rule="demo/b", file="a.py", line=2, title="soft", deterministic=False)]
    answer = tool_use(("submit_judgments", {"judgments": [
        {"index": 0, "verdict": "reject", "confidence": 0.1, "reason": "nah"},
        {"index": 1, "verdict": "reject", "confidence": 0.1, "reason": "nah"}]}))
    sdk = sdk_with(bundle, [answer])
    js = sdk.judge(cands)
    assert [j.verdict for j in js] == ["demote", "reject"]


def test_judge_without_a_model_is_unjudged_and_noted(bundle):
    sdk = AgentSDK(M, bundle, ClientFactory(mode="none"))
    js = sdk.judge([Candidate(rule="demo/a", file="a.py", line=2, title="t")])
    assert js[0].verdict == "unjudged" and any("didn't run" in n for n in sdk.notes)


def test_verify_rejects_and_records(bundle):
    sdk = sdk_with(bundle, [tool_use(("submit_verdict", {"verdict": "reject", "confidence": 0.2,
                                                         "reason": "the code says otherwise"}))])
    f = sdk.to_finding({"rule": "x", "file": "a.py", "line": 2, "severity": "medium", "confidence": 0.9,
                        "title": "t", "body": "b"})
    assert f.rule == "demo/x" and f.evidence == ["a.py:2"]
    kept = sdk.verify_all([f])
    assert kept == [] and sdk.dropped[0].reason == "rejected_by_verify"


def test_prompts_are_masked_before_reaching_the_model(bundle):
    fake = FakeClient([submit([])])
    sdk = AgentSDK(M, bundle, ClientFactory(fake=fake))
    sdk.loop("s", "token is ghp_" + "b" * 36)
    sent = json.dumps(fake.requests, ensure_ascii=False)
    assert "ghp_" + "b" * 36 not in sent and "<secret:github-token:ghp_…>" in sent


def test_tool_output_is_masked_and_confined(bundle):
    tb = ToolBox(bundle, ["read_file", "grep", "list_dir", "get_diff"])
    assert "ghp_" + "a" * 36 not in tb.run("read_file", {"path": "b.py"})
    assert "error" in tb.run("read_file", {"path": "../../etc/passwd"})
    assert "error" in tb.run("read_file", {"path": "/etc/passwd"})
    assert "error" in tb.run("read_file", {"path": ".git/config"})
    assert "isn't available" in tb.run("get_callers", {"symbol": "f"})
    assert "a.py" in tb.run("list_dir", {})
    assert "return 2" in tb.run("get_diff", {"path": "a.py"})


def test_grep_rejects_catastrophic_patterns():
    with pytest.raises(ValueError):
        compile_pattern("(a+)+$")


def test_record_then_replay(tmp_path, bundle):
    live = FakeClient([submit([])])
    rec = RecordingClient(live, tmp_path / "rec", agent="demo", role="judge")
    req = {"modelId": "m", "system": [{"text": "s"}], "messages": [{"role": "user", "content": [{"text": "p"}]}]}
    resp = rec.converse(**req)
    replay = ReplayClient(tmp_path / "rec", agent="demo", role="judge")
    assert replay.converse(**req) == {k: v for k, v in resp.items()}
    with pytest.raises(NoRecording):
        replay.converse(**{**req, "messages": [{"role": "user", "content": [{"text": "other"}]}]})


def test_replay_miss_degrades_to_deterministic_only(tmp_path, bundle):
    sdk = AgentSDK(M, bundle, ClientFactory(replay_dir=tmp_path / "empty"))
    res = sdk.loop("s", "p")
    assert res.status == "unavailable" and sdk.notes


def test_converse_rules_are_enforced():
    with pytest.raises(ConverseRuleError):
        check_messages([{"role": "assistant", "content": [{"text": "x"}]}])
    with pytest.raises(ConverseRuleError):
        check_messages([{"role": "user", "content": [{"text": "x"}]},
                        {"role": "assistant", "content": [{"toolUse": {"toolUseId": "1", "name": "n", "input": {}}}]},
                        {"role": "user", "content": [{"text": "no result"}]}])


def test_text_only_reply_is_nudged_then_parsed(bundle):
    sdk = sdk_with(bundle, [text_reply("thinking"), text_reply('{"findings": []}')])
    res = sdk.loop("s", "p")
    assert res.findings == [] and res.detail == "findings parsed from text"


@pytest.mark.parametrize("text,kind", [
    ("AKIA" + "Q" * 16, "aws-access-key-id"),
    ("-----BEGIN RSA " + "PRIVATE KEY-----\nabc\n-----END RSA " + "PRIVATE KEY-----", "private-key"),
    ("api_key = 'Zq8v3Lw9Xr2Tn5Yp7Km4'", "generic-secret"),
])
def test_secret_detection(text, kind):
    hits = find_secrets(text)
    assert hits and hits[0].type == kind
    assert hits[0].value not in mask(text)


def test_placeholders_are_not_secrets():
    assert not find_secrets("password = 'changeme-please-123'")
    assert not find_secrets("api_key = 'your-api-key-here'")
