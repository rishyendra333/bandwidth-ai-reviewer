"""Blast-radius agent tests: offline, no AWS, no network. Each builds a throwaway git repo (base → head)."""

from __future__ import annotations

import pytest

from bwr.runner import run_one
from bwr.sdk.client import ClientFactory, FakeClient, submit, tool_use
from bwr.testing import load_agent, make_bundle

ARITY = "blast-radius/arity-mismatch"
REMOVED = "blast-radius/removed-still-used"
CONTRACT = "blast-radius/contract-field-removed"

PRICING = "def segment_count(text):\n    return (len(text) + 152) // 153\n"
CALLER = ("from app.pricing import segment_count\n\n\n"
          "def estimate(text):\n    return segment_count(text) * 2\n")


@pytest.fixture(scope="module", autouse=True)
def grammars():
    import tree_sitter_language_pack as pack
    pack.download(["python", "javascript", "typescript"])


@pytest.fixture
def review(tmp_path):
    n = {"i": 0}

    def _run(base: dict, head: dict, model=None, config: str | None = None):
        n["i"] += 1
        root = tmp_path / f"r{n['i']}"
        root.mkdir()
        if config is not None:
            base = {**base, ".github/bandwidth-reviewer.yml": config}
        bundle = make_bundle(root, base, head, agents={"blast-radius"})
        agent = load_agent("blast-radius")
        clients = ClientFactory(fake=model) if model is not None else ClientFactory(mode="none")
        res = run_one(agent, bundle, clients)
        assert res.status == "ok", res.detail
        return res, bundle, agent
    return _run


def rules(res) -> list[str]:
    return sorted(f.rule for f in res.findings)


def test_new_required_parameter_breaks_caller_not_updated(review):
    res, bundle, _ = review({"app/pricing.py": PRICING, "app/bulk.py": CALLER},
                            {"app/pricing.py": "def segment_count(text, encoding):\n    return len(text)\n"})
    [f] = [f for f in res.findings if f.rule == ARITY]
    assert f.deterministic and f.file == "app/pricing.py" and f.placement == "inline"
    assert any("app/bulk.py" in a for a in f.affected)
    assert f.line in bundle.ctx.diff["app/pricing.py"].valid


def test_removed_function_still_called(review):
    res, _, _ = review({"app/pricing.py": PRICING + "\n\ndef other():\n    return 1\n", "app/bulk.py": CALLER},
                       {"app/pricing.py": "def other():\n    return 1\n"})
    assert REMOVED in rules(res)
    [f] = [f for f in res.findings if f.rule == REMOVED]
    assert any("app/bulk.py" in a for a in f.affected)


def test_clean_refactor_with_callers_updated_has_no_findings(review):
    res, _, _ = review({"app/pricing.py": PRICING, "app/bulk.py": CALLER},
                       {"app/pricing.py": "def segment_count(text, encoding):\n    return len(text)\n",
                        "app/bulk.py": CALLER.replace("segment_count(text)", "segment_count(text, 'gsm7')")})
    assert res.findings == []


def test_contract_field_removed_while_a_client_reads_it(review):
    spec = ("openapi: 3.0.0\npaths:\n  /v1/bulk:\n    post:\n      responses:\n        '200':\n"
            "          content:\n            application/json:\n              schema:\n"
            "                type: object\n                properties:\n                  segments: {type: integer}\n"
            "                  cost: {type: number}\n")
    client = "export async function send() {\n  const r = await fetch('/v1/bulk');\n  return (await r.json()).segments;\n}\n"
    res, _, _ = review({"openapi/messaging.yaml": spec, "web/bulk.ts": client},
                       {"openapi/messaging.yaml": spec.replace("                  segments: {type: integer}\n", "")})
    assert CONTRACT in rules(res)


def test_does_not_apply_to_added_code_only(review):
    _, bundle, agent = review({"app/pricing.py": PRICING}, {"app/new.py": "def fresh():\n    return 1\n"})
    a = agent.applies_to(bundle.ctx, bundle)
    assert not a.applies and "no changed" in a.reason


def test_checks_can_be_turned_off_in_repo_config(review):
    res, _, _ = review({"app/pricing.py": PRICING, "app/bulk.py": CALLER},
                       {"app/pricing.py": "def segment_count(text, encoding):\n    return len(text)\n"},
                       config="agents:\n  blast-radius:\n    checks:\n      arity-mismatch: off\n")
    assert ARITY not in rules(res)


def test_invalid_setting_falls_back_to_defaults_with_a_note(review):
    res, _, _ = review({"app/pricing.py": PRICING, "app/bulk.py": CALLER},
                       {"app/pricing.py": "def segment_count(text, encoding):\n    return len(text)\n"},
                       config="agents:\n  blast-radius:\n    hub_threshold: 0\n")
    assert ARITY in rules(res)
    assert any("hub_threshold" in n for n in res.notes)


def _behavior_model(affected: list[str] | None):
    finding = {"rule": "behavior", "change": "behavior", "file": "app/pricing.py", "line": 2, "severity": "high",
               "confidence": 0.9, "title": "segment_count now rounds down", "symbol": "segment_count",
               "body": "160 characters were 2 segments and are now 1, so estimate() undercharges.",
               "example": "segment_count('x' * 160) == 1 (was 2)", "evidence": ["app/bulk.py:5"]}
    if affected is not None:
        finding["affected"] = affected

    def answer(request):
        names = {t["toolSpec"]["name"] for t in request["toolConfig"]["tools"] if "toolSpec" in t}
        if "submit_verdict" in names:
            return tool_use(("submit_verdict", {"verdict": "confirm", "confidence": 0.9, "reason": "scripted"}))
        return submit([finding])
    return FakeClient(answer)


BEHAVIOR_HEAD = {"app/pricing.py": "def segment_count(text):\n    return len(text) // 153\n"}


def test_model_behavior_finding_names_affected_callers(review):
    res, _, _ = review({"app/pricing.py": PRICING, "app/bulk.py": CALLER}, BEHAVIOR_HEAD,
                       model=_behavior_model(["app/bulk.py:5 estimate"]))
    [f] = [f for f in res.findings if f.rule == "blast-radius/behavior"]
    assert not f.deterministic and f.kind == "behavior" and f.affected == ["app/bulk.py:5 estimate"]


def test_model_finding_without_affected_caller_is_dropped(review):
    res, _, _ = review({"app/pricing.py": PRICING, "app/bulk.py": CALLER}, BEHAVIOR_HEAD,
                       model=_behavior_model([]))
    assert not [f for f in res.findings if f.rule == "blast-radius/behavior"]


def test_without_a_model_says_so(review):
    res, _, _ = review({"app/pricing.py": PRICING, "app/bulk.py": CALLER}, BEHAVIOR_HEAD)
    assert res.findings == []
    assert any("model" in n.lower() for n in res.notes)
