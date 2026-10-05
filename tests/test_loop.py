"""The Converse tool-use loop, against a fake client that enforces Bedrock's message rules."""

import pytest

from blast_radius.agent.bedrock import ConverseRuleError, FakeClient, check_messages, text_reply, tool_use
from blast_radius.agent.loop import run_agent
from blast_radius.agent.tools import ToolBox
from blast_radius.context import FileDiff, ReviewContext

FINDING = {"file": "app/a.py", "line": 2, "severity": "high", "confidence": 0.9, "change": "behavior",
           "symbol": "f", "title": "f now returns None", "body": "g crashes", "affected": ["app/b.py:3 g"]}


def _tools():
    ctx = ReviewContext(repo="o/r", base="b", head="h", merge_base="m",
                        files={"app/a.py": FileDiff("app/a.py", "app/a.py", "M", patch="@@ -1 +1 @@\n-x\n+y\n")})
    texts = {"app/a.py": "def f():\n    return None\n", "app/b.py": "from app.a import f\n\ndef g():\n    return f().x\n"}
    return ToolBox(ctx=ctx, texts=texts)


def run(responses, **kw):
    client = FakeClient(responses)
    res = run_agent(client, "m", "sys", "packet", _tools(), **kw)
    return res, client


def test_submit_on_first_turn():
    res, _ = run([tool_use(("submit_findings", {"findings": [FINDING]}))])
    assert res.status == "ok" and len(res.findings) == 1 and res.findings[0].source == "model"


def test_several_tool_calls_in_one_turn_are_all_answered():
    res, client = run([
        tool_use(("read_file", {"path": "app/b.py"}), ("grep", {"pattern": "f\\("})),
        tool_use(("submit_findings", {"findings": []})),
    ])
    assert res.status == "ok" and res.turns == 2
    results = client.requests[1]["messages"][-1]["content"]
    assert len(results) == 2 and "return f().x" in results[0]["toolResult"]["content"][0]["text"]


def test_submit_mixed_with_other_tools_finishes():
    res, _ = run([tool_use(("grep", {"pattern": "x"}), ("submit_findings", {"findings": [FINDING]}))])
    assert res.status == "ok" and len(res.findings) == 1


def test_invalid_submit_gets_one_retry():
    bad = dict(FINDING, severity="catastrophic")
    res, client = run([tool_use(("submit_findings", {"findings": [bad]})),
                       tool_use(("submit_findings", {"findings": [FINDING]}))])
    assert res.status == "ok" and len(res.findings) == 1
    assert "Invalid findings" in client.requests[1]["messages"][-1]["content"][0]["toolResult"]["content"][0]["text"]


def test_turn_limit_forces_finish_with_outstanding_tools_answered():
    res, client = run([tool_use(("read_file", {"path": "app/a.py"})),
                       tool_use(("read_file", {"path": "app/b.py"})),
                       tool_use(("submit_findings", {"findings": []}))], max_turns=3)
    assert res.status == "forced" and res.turns == 3
    last_user = client.requests[2]["messages"][-1]["content"]
    assert "toolResult" in last_user[0] and "submit_findings now" in last_user[-1]["text"]


def test_non_submit_tool_after_forcing_ends_run():
    res, _ = run([tool_use(("grep", {"pattern": "x"})), tool_use(("grep", {"pattern": "y"}))], max_turns=2)
    assert res.status == "no_submit" and res.findings == []


def test_budget_forces_finish():
    res, _ = run([tool_use(("grep", {"pattern": "x"}), tokens=(200_000, 10)),
                  tool_use(("submit_findings", {"findings": []}))], input_budget=1000)
    assert res.status == "forced"


def test_text_only_gets_nudged_then_parsed():
    res, _ = run([text_reply("I think it's fine."),
                  text_reply('Here: {"findings": [' + __import__("json").dumps(FINDING) + "]}")])
    assert res.status == "ok" and len(res.findings) == 1 and "parsed from text" in res.detail


def test_text_only_twice_without_json():
    res, _ = run([text_reply("hmm"), text_reply("still thinking")])
    assert res.status == "no_submit"


def test_truncated_tool_input_is_answered_as_error():
    trunc = tool_use(("read_file", {"path": "app/a"}))
    trunc["stopReason"] = "max_tokens"
    res, client = run([trunc, tool_use(("submit_findings", {"findings": []}))])
    tr = client.requests[1]["messages"][-1]["content"][0]["toolResult"]
    assert tr["status"] == "error" and "cut off" in tr["content"][0]["text"] and res.status == "ok"


def test_blocked_output():
    res, _ = run([text_reply("x", stop="guardrail_intervened")])
    assert res.status == "blocked"


def test_client_error_is_reported_not_raised():
    class Boom:
        def converse(self, **_):
            err = Exception("denied")
            err.response = {"Error": {"Code": "AccessDeniedException"}}
            raise err
    res = run_agent(Boom(), "m", "s", "p", _tools())
    assert res.status == "error" and res.error_class == "AccessDeniedException"


def test_reasoning_blocks_are_sent_back_unchanged():
    resp = tool_use(("grep", {"pattern": "x"}))
    resp["output"]["message"]["content"].insert(0, {"reasoningContent": {"reasoningText": {"text": "thinking"}}})
    _, client = run([resp, tool_use(("submit_findings", {"findings": []}))])
    assert client.requests[1]["messages"][1]["content"][0] == {"reasoningContent": {"reasoningText": {"text": "thinking"}}}


def test_fake_client_rejects_unanswered_tool_use():
    msgs = [{"role": "user", "content": [{"text": "p"}]},
            {"role": "assistant", "content": [{"toolUse": {"toolUseId": "a", "name": "grep", "input": {}}}]},
            {"role": "user", "content": [{"text": "hello"}]}]
    with pytest.raises(ConverseRuleError):
        check_messages(msgs)


def test_tools_refuse_paths_outside_the_tree():
    t = _tools()
    for bad in ("../../etc/passwd", ".git/config", "/etc/passwd", "app/../../x"):
        assert "isn't a readable file" in t.run("read_file", {"path": bad})
    assert "Unknown tool" in t.run("rm_rf", {})
    assert len(t.run("grep", {"pattern": "."})) <= 8100
