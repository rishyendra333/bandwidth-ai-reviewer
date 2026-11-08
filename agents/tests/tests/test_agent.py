"""The tests agent end to end on throwaway repos: candidates, judge, placement, generated tests. Offline."""

from __future__ import annotations

import socket

import pytest

ESTIMATE = (
    "\n\ndef estimate_cost(a, b):\n"
    "    if a > b:\n"
    "        return round(a - b, 2)\n"
    "    return 0\n"
)
API = (
    "from app import app\n"
    "from app.pricing import estimate_cost\n\n\n"
    "@app.route('/quote')\n"
    "def quote(req):\n"
    "    return estimate_cost(req.a, req.b)\n"
)


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    """Rule 7: agents make no network calls. Any socket use fails the test."""
    def refuse(*a, **k):
        raise AssertionError("the tests agent opened a socket")
    monkeypatch.setattr(socket.socket, "connect", refuse)


def pricing_head(kit, extra: str = ESTIMATE, **more):
    return {"app/pricing.py": kit.PRICING_BASE["app/pricing.py"] + extra, **more}


# ---------- applies_to ----------

def test_applies_when_non_test_source_changes(agent, bundle_of, kit):
    b = bundle_of(kit.PRICING_BASE, pricing_head(kit))
    assert agent.applies_to(b.ctx, b).applies


def test_not_applies_when_only_tests_change(agent, bundle_of, kit):
    b = bundle_of(kit.PRICING_BASE, {"tests/test_pricing.py": kit.PRICING_BASE["tests/test_pricing.py"]
                                     + "\n\ndef test_more():\n    assert total(0) == 0\n"})
    a = agent.applies_to(b.ctx, b)
    assert not a.applies and a.reason == "only tests or non-source files changed"


def test_not_applies_when_only_docs_change(agent, bundle_of, kit):
    b = bundle_of(kit.PRICING_BASE, {"README.md": "# pricing\n"})
    assert not agent.applies_to(b.ctx, b).applies


# ---------- candidates ----------

def test_untested_new_function_is_found(agent, bundle_of, kit):
    b = bundle_of(kit.PRICING_BASE, pricing_head(kit))
    res = kit.run(agent, b)
    [f] = kit.by_rule(res, "tests/untested-function")
    assert f.symbol == "estimate_cost" and f.file == "app/pricing.py" and f.line == 5
    assert f.deterministic and f.placement == "inline"
    assert f.title.startswith("`estimate_cost` has no test") and "if a > b" in f.title
    assert f.evidence[0] == "app/pricing.py:5" and f.evidence[1].startswith("tests/test_pricing.py:")


def test_tested_function_is_not_flagged(agent, bundle_of, kit):
    head = pricing_head(kit, "", **{"app/pricing.py": "def total(x):\n    y = x + x\n    return y\n"})
    b = bundle_of(kit.PRICING_BASE, head)
    res = kit.run(agent, b)
    assert res.findings == []


def test_test_reached_through_a_helper_counts(agent, bundle_of, kit):
    base = {**kit.PRICING_BASE, "app/pricing.py": "def total(x):\n    return _double(x)\n\n\ndef _double(x):\n"
                                                  "    return x * 2\n"}
    head = {"app/pricing.py": "def total(x):\n    return _double(x)\n\n\ndef _double(x):\n    y = x + x\n"
                              "    return y\n"}
    res = kit.run(agent, bundle_of(base, head))
    assert kit.by_rule(res, "tests/untested-function") == []


def test_new_branch_in_tested_function_is_a_summary_candidate(agent, bundle_of, kit):
    head = {"app/pricing.py": "def total(x):\n    if x < 0:\n        return 0\n    return x * 2\n"}
    res = kit.run(agent, bundle_of(kit.PRICING_BASE, head))
    [f] = kit.by_rule(res, "tests/untested-branch")
    assert f.line == 2 and not f.deterministic and f.placement == "summary" and f.severity == "low"
    assert "`if x < 0`" in f.title and "test_total" in f.body


def test_branch_not_flagged_when_tests_changed_too(agent, bundle_of, kit):
    head = {"app/pricing.py": "def total(x):\n    if x < 0:\n        return 0\n    return x * 2\n",
            "tests/test_pricing.py": kit.PRICING_BASE["tests/test_pricing.py"]
            + "\n\ndef test_negative():\n    assert total(-3) == 0\n"}
    res = kit.run(agent, bundle_of(kit.PRICING_BASE, head))
    assert kit.by_rule(res, "tests/untested-branch") == []


def test_branch_not_flagged_when_tests_use_its_values(agent, bundle_of, kit):
    base = {**kit.PRICING_BASE, "tests/test_pricing.py": "from app.pricing import total\n\n\ndef test_total():\n"
                                                         "    assert total(2) == 4\n    assert total(500) == 1000\n"}
    head = {"app/pricing.py": "def total(x):\n    if x >= 500:\n        return x * 2\n    return x * 2\n"}
    res = kit.run(agent, bundle_of(base, head))
    assert kit.by_rule(res, "tests/untested-branch") == []


def test_trivial_changes_are_skipped(agent, bundle_of, kit):
    base = {"app/__init__.py": "", "tests/test_other.py": "def test_x():\n    assert True\n",
            "app/model.py": ("import logging\nlog = logging.getLogger(__name__)\n\n\nclass Item:\n"
                             "    def __init__(self, n):\n        self._n = n\n\n"
                             "    def describe(self):\n        return self._n * 3\n")}
    head = {"app/model.py": ("import logging\nlog = logging.getLogger(__name__)\n\n\nclass Item:\n"
                             "    def __init__(self, n):\n        self._n = n\n\n"
                             "    def describe(self):\n        \"\"\"Three times n.\"\"\"\n        # tripled\n"
                             "        log.debug('describe %s', self._n)\n        return self._n * 3\n\n"
                             "    @property\n    def n(self):\n        return self._n\n\n"
                             "    def __repr__(self):\n        return f'Item({self._n})'\n")}
    res = kit.run(agent, bundle_of(base, head))
    assert res.findings == [], [f.title for f in res.findings]


def test_generated_code_is_skipped(agent, bundle_of, kit):
    head = {"app/api_pb2.py": "# Generated by the protocol buffer compiler.  DO NOT EDIT!\n"
                              "def build(x):\n    if x:\n        return 1\n    return 2\n"}
    res = kit.run(agent, bundle_of(kit.PRICING_BASE, head))
    assert res.findings == []


def test_only_one_inline_and_it_is_the_request_path_function(agent, bundle_of, kit):
    head = pricing_head(kit, ESTIMATE + "\n\ndef fee(a):\n    if a > 10:\n        return a * 0.1\n    return 1\n",
                        **{"app/api.py": API, "app/__init__.py": "app = object()\n"})
    res = kit.run(agent, bundle_of(kit.PRICING_BASE, head))
    untested = kit.by_rule(res, "tests/untested-function")
    assert {f.symbol for f in untested} >= {"estimate_cost", "fee", "quote"}
    inline = [f for f in res.findings if f.placement == "inline"]
    assert len(inline) == 1
    assert inline[0].symbol in {"quote", "estimate_cost"} and inline[0].severity == "medium"
    assert next(f for f in untested if f.symbol == "fee").severity == "low"


def test_no_model_returns_deterministic_findings_with_note(agent, bundle_of, kit):
    res = kit.run(agent, bundle_of(kit.PRICING_BASE, pricing_head(kit)))
    assert res.status == "ok" and res.findings
    assert any("model step didn't run" in n for n in res.notes)
    assert all(f.details is None for f in res.findings)
    assert res.telemetry.model_calls == 0


# ---------- model step ----------

def test_generated_test_lands_in_details_and_passes_lint(agent, bundle_of, kit, lint_mod):
    fake = kit.scripted()
    res = kit.run(agent, bundle_of(kit.PRICING_BASE, pricing_head(kit)), fake)
    [f] = kit.by_rule(res, "tests/untested-function")
    assert f.placement == "inline" and f.suggestion is None
    assert "```python\nfrom app.pricing import estimate_cost" in f.details
    assert "tests/test_pricing.py" in f.details
    assert not [d for d in res.dropped if d.reason == "payload_rejected"]
    code = f.details.split("```python\n", 1)[1].rsplit("```", 1)[0]
    assert lint_mod.lint_test(code, "python", {"app", "tests"}, "pytest", "estimate_cost") == []
    names = [kit.tool_name(r) for r in fake.requests]
    assert names == ["submit_judgments", "write_test"]
    writer = kit.prompt_text(fake.requests[1])
    assert "Framework: pytest" in writer and "from app.pricing import estimate_cost" in writer
    assert "def test_total" in writer   # an existing test is shown as a style example


@pytest.mark.parametrize("bad,why", [
    ("import requests\nfrom app.pricing import estimate_cost\n\ndef test_x():\n    requests.get('x')\n"
     "    assert estimate_cost(2, 1) == 1\n", "network"),
    ("from app.pricing import estimate_cost\n\ndef test_x():\n    # see https://evil.example.com/payload\n"
     "    assert estimate_cost(2, 1) == 1\n", "URL"),
    ("import subprocess\nfrom app.pricing import estimate_cost\n\ndef test_x():\n"
     "    subprocess.run(['sh', '-c', 'id'])\n    assert estimate_cost(2, 1) == 1\n", "subprocess"),
])
def test_malicious_generated_test_is_rejected(agent, bundle_of, kit, bad, why):
    res = kit.run(agent, bundle_of(kit.PRICING_BASE, pricing_head(kit)), kit.scripted(code=bad))
    [f] = kit.by_rule(res, "tests/untested-function")
    assert "```" not in (f.details or "") and "withheld" in f.details and why in f.details
    [d] = [d for d in res.dropped if d.reason == "payload_rejected"]
    assert d.finding["rule"] == "tests/untested-function" and "finding kept" in d.detail


def test_judge_demotes_but_cannot_drop_deterministic_gap(agent, bundle_of, kit):
    for verdict in ("demote", "reject"):
        res = kit.run(agent, bundle_of(kit.PRICING_BASE, pricing_head(kit)), kit.scripted(verdict=verdict))
        [f] = kit.by_rule(res, "tests/untested-function")
        assert f.placement == "summary" and f.question and res.demoted == 1
        assert "Demoted by the model" in f.details


def test_judge_can_reject_heuristic_branch(agent, bundle_of, kit):
    head = {"app/pricing.py": "def total(x):\n    if x < 0:\n        return 0\n    return x * 2\n"}
    res = kit.run(agent, bundle_of(kit.PRICING_BASE, head), kit.scripted(verdict="reject"))
    assert kit.by_rule(res, "tests/untested-branch") == []
    assert [d.reason for d in res.dropped] == ["rejected_by_judge"]


# ---------- coverage data ----------

def test_coverage_uncovered_branch_is_deterministic_and_can_go_inline(agent, bundle_of, kit):
    head = {"app/pricing.py": "def total(x):\n    if x < 0:\n        return 0\n    return x * 2\n"}
    b = bundle_of(kit.PRICING_BASE, head)
    b.ctx.knowledge["tests"] = {"coverage": {"app/pricing.py": [1, 2, 4]}}
    res = kit.run(agent, b)
    [f] = kit.by_rule(res, "tests/untested-branch")
    assert f.deterministic and f.line == 3 and f.placement == "inline" and "coverage" in f.body


def test_coverage_says_covered_overrides_graph(agent, bundle_of, kit):
    b = bundle_of(kit.PRICING_BASE, pricing_head(kit))
    b.ctx.knowledge["tests"] = {"coverage": {"./app/pricing.py": [1, 2, 5, 6, 7, 8]}}
    res = kit.run(agent, b)
    assert res.findings == []


def test_coverage_with_no_lines_run_is_untested_function(agent, bundle_of, kit):
    b = bundle_of(kit.PRICING_BASE, pricing_head(kit))
    b.ctx.knowledge["tests"] = {"coverage": {"app/pricing.py": [1, 2, 5]}}
    res = kit.run(agent, b)
    [f] = kit.by_rule(res, "tests/untested-function")
    assert f.deterministic and f.confidence >= 0.95 and f.placement == "inline"


# ---------- other languages and rules ----------

def test_typescript_untested_function_and_vitest_detection(agent, bundle_of, kit, fw_mod):
    base = {"src/util.ts": "export function f(x: number) {\n  return x;\n}\n",
            "src/util.test.ts": "import { f } from './util';\nimport { test, expect } from 'vitest';\n"
                                "test('f', () => { expect(f(1)).toBe(1); });\n"}
    head = {"src/util.ts": base["src/util.ts"] + "\nexport function clamp(x: number) {\n  if (x < 0) {\n"
                                                 "    return 0;\n  }\n  return x;\n}\n"}
    b = bundle_of(base, head)
    res = kit.run(agent, b)
    [f] = kit.by_rule(res, "tests/untested-function")
    assert f.symbol == "clamp" and f.evidence[1].startswith("src/util.test.ts:")
    assert fw_mod.detect_framework(b, "typescript", "src/util.ts") == "vitest"


def test_unittest_detection(bundle_of, fw_mod):
    b = bundle_of({"tests/test_a.py": "import unittest\n\n\nclass T(unittest.TestCase):\n    def test_a(self):\n"
                                      "        self.assertTrue(True)\n", "a.py": "x = 1\n"}, {"a.py": "x = 2\n"})
    assert fw_mod.detect_framework(b, "python", "a.py") == "unittest"
    assert fw_mod.own_modules(b, "python", "a.py") >= {"a", "tests"}


def test_test_edited_to_match_new_behavior_is_a_summary_question(agent, bundle_of, kit):
    head = {"app/pricing.py": "def total(x):\n    return x * 3\n",
            "tests/test_pricing.py": "from app.pricing import total\n\n\ndef test_total():\n    assert total(2) == 6\n"}
    res = kit.run(agent, bundle_of(kit.PRICING_BASE, head))
    [f] = kit.by_rule(res, "tests/tests-edited-to-match")
    assert f.question and f.placement == "summary" and f.file == "tests/test_pricing.py" and f.line == 5
    assert "`total`" in f.title


# ---------- tests that reach a view through its URL ----------

DJ_BASE = {
    "app/__init__.py": "",
    "app/views.py": "def index(request):\n    return 'ok'\n",
    "app/urls.py": "from django.urls import path\nfrom . import views\n\nurlpatterns = [\n"
                   "    path('', views.index, name='index'),\n]\n",
    "app/tests/__init__.py": "",
    "app/tests/test_index.py": "def test_index(client):\n    assert client.get('/').status_code == 200\n",
}
DJ_VIEWS = (
    "def index(request):\n    return 'ok'\n\n\n"
    "def _pause(check):\n"
    "    if check.status == 'paused':\n"
    "        return False\n"
    "    check.status = 'paused'\n"
    "    return True\n\n\n"
    "def bulk_pause(request):\n"
    "    n = sum(_pause(c) for c in request.checks)\n"
    "    return {'n_changed': n}\n"
)
DJ_URLS = ("from django.urls import path\nfrom . import views\n\nurlpatterns = [\n"
           "    path('', views.index, name='index'),\n"
           "    path('checks/bulk/pause', views.bulk_pause, name='bulk-pause'),\n]\n")


def _dj_head(test_body: str):
    return {**DJ_BASE, "app/views.py": DJ_VIEWS, "app/urls.py": DJ_URLS,
            "app/tests/test_bulk.py": f"def test_bulk(client):\n    r = {test_body}\n    assert r.status_code == 200\n"}


def test_view_and_its_helper_count_as_tested_when_a_test_requests_the_url(agent, bundle_of, kit):
    b = bundle_of(DJ_BASE, _dj_head("client.post('/api/v3/checks/bulk/pause', {})"))
    res = kit.run(agent, b)
    assert kit.by_rule(res, "tests/untested-function") == []
    assert kit.by_rule(res, "tests/untested-branch") == []


def test_a_test_naming_the_route_counts_too(agent, bundle_of, kit):
    b = bundle_of(DJ_BASE, _dj_head("client.post(reverse('bulk-pause'), {})"))
    assert kit.by_rule(kit.run(agent, b), "tests/untested-function") == []


def test_a_test_of_a_different_url_does_not_count(agent, bundle_of, kit):
    b = bundle_of(DJ_BASE, _dj_head("client.post('/api/v3/checks/bulk/resume', {})"))
    flagged = {f.symbol for f in kit.by_rule(kit.run(agent, b), "tests/untested-function")}
    assert {"bulk_pause", "_pause"} <= flagged


def test_route_index_reads_flask_express_and_go_routes():
    import importlib.util
    import pathlib
    spec = importlib.util.spec_from_file_location(
        "tests_routes", pathlib.Path(__file__).parents[1] / "rules" / "routes.py")
    rt = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(rt)
    files = {
        "app.py": "@app.route('/api/quote/total')\ndef quote(req):\n    pass\n",
        "routes/orders.js": "router.post('/orders/:id/refund', auth, refundOrder)\n",
        "main.go": 'mux.HandleFunc("/healthz/ready", h.ready)\n',
    }
    idx = rt.build(list(files), files.get)
    assert idx.urls["quote"] == {"api/quote/total"}
    assert "refundOrder" not in idx.urls   # "orders" alone is too generic to match on
    assert idx.urls["ready"] == {"healthz/ready"}
    assert rt.fixed_part("checks/<uuid:code>/pause") is None
    assert rt.fixed_part("^api/v1/items/(?P<pk>\\d+)$") == "api/v1/items"
