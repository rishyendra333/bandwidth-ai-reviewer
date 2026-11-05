"""Shared helpers for the tests agent's tests: throwaway repos, a scripted model, and a runner. Offline."""

from __future__ import annotations

import importlib

import pytest

from bwr.runner import run_one
from bwr.sdk.client import ClientFactory, FakeClient, tool_use
from bwr.testing import load_agent, make_bundle

PRICING_BASE = {
    "app/__init__.py": "",
    "app/pricing.py": "def total(x):\n    return x * 2\n",
    "tests/test_pricing.py": "from app.pricing import total\n\n\ndef test_total():\n    assert total(2) == 4\n",
}

GOOD_TEST = '''from app.pricing import estimate_cost


def test_estimate_cost_rounds_the_difference():
    assert estimate_cost(5.555, 1) == 4.55


def test_estimate_cost_is_zero_when_b_is_larger():
    assert estimate_cost(1, 5) == 0
'''


@pytest.fixture(scope="session")
def agent():
    return load_agent("tests")


@pytest.fixture(scope="session")
def lint_mod(agent):
    return importlib.import_module("bwr_agent_tests.rules.lint")


@pytest.fixture(scope="session")
def fw_mod(agent):
    return importlib.import_module("bwr_agent_tests.rules.frameworks")


@pytest.fixture
def bundle_of(tmp_path):
    made = []

    def make(base, head, **kw):
        b = make_bundle(tmp_path / f"r{len(made)}", base, head, **kw)
        made.append(b)
        return b
    yield make
    for b in made:
        b.close()


def tool_name(request) -> str:
    return request["toolConfig"]["tools"][0]["toolSpec"]["name"]


def prompt_text(request) -> str:
    return request["messages"][0]["content"][0]["text"]


def scripted(verdict="confirm", confidence=0.9, code: str | None = GOOD_TEST, test_path="tests/test_pricing.py",
             verdicts: dict[str, str] | None = None):
    """A FakeClient answering judge requests with `verdict` (or per-rule `verdicts`) and test requests with `code`."""
    def answer(request):
        name = tool_name(request)
        if name == "submit_judgments":
            text = prompt_text(request)
            out = []
            i = 0
            while f"## Candidate {i}:" in text:
                head = text.split(f"## Candidate {i}:", 1)[1].split("\n", 1)[0]
                v = next((vv for rule, vv in (verdicts or {}).items() if rule in head), verdict)
                out.append({"index": i, "verdict": v, "confidence": confidence, "reason": f"scripted {v}"})
                i += 1
            return tool_use(("submit_judgments", {"judgments": out}))
        if name == "write_test":
            return tool_use(("write_test", {"framework": "pytest", "test_path": test_path, "code": code}))
        raise AssertionError(f"unexpected tool {name}")
    return FakeClient(answer)


def run(agent, bundle, fake=None):
    clients = ClientFactory(fake=fake) if fake is not None else ClientFactory(mode="none")
    return run_one(agent, bundle, clients)


def by_rule(result, rule):
    return [f for f in result.findings if f.rule == rule]


@pytest.fixture(scope="session")
def kit():
    """The helpers above, as one fixture (test modules can't import conftest under --import-mode=importlib)."""
    import types
    return types.SimpleNamespace(scripted=scripted, run=run, by_rule=by_rule, GOOD_TEST=GOOD_TEST,
                                 PRICING_BASE=PRICING_BASE, tool_name=tool_name, prompt_text=prompt_text)
