"""Shared fixtures: the agent from the registry, its helper modules, and a prompt-aware fake model."""

import importlib

import pytest

from bwr.sdk.client import FakeClient, submit, tool_use
from bwr.testing import load_agent

CONV = r"""# Conventions

### C-01: Use the shared HTTP client
Call `http.get`, never `requests` directly: it adds retries and timeouts.

Applies to: `src/**/*.py`
Pattern: `\brequests\.get\(`
Severity: medium
Good:
```python
http.get(url)
```

### C-02: Log with the logger, not print
Use `log.info` so output has levels.
Severity: high
"""


@pytest.fixture
def agent():
    return load_agent("conventions")


@pytest.fixture
def cmd(agent):
    return importlib.import_module("bwr_agent_conventions.conventions_md")


@pytest.fixture
def learner(agent):
    return importlib.import_module("bwr_agent_conventions.learner")


def tools_in(request) -> list[str]:
    return [t["toolSpec"]["name"] for t in request.get("toolConfig", {}).get("tools", []) if "toolSpec" in t]


def fake_model(findings=None, judgments=None, verdict="confirm", verdict_conf=0.95):
    """A FakeClient answering the review loop, the judge and verify by which submit tool is offered."""
    def answer(request):
        names = tools_in(request)
        if "submit_findings" in names:
            return submit(findings or [])
        if "submit_judgments" in names:
            return tool_use(("submit_judgments", {"judgments": judgments or []}))
        if "submit_verdict" in names:
            return tool_use(("submit_verdict", {"verdict": verdict, "confidence": verdict_conf, "reason": "checked"}))
        raise AssertionError(f"unexpected request with tools {names}")
    return FakeClient(answer)


@pytest.fixture
def conv():
    return CONV


@pytest.fixture
def fake():
    return fake_model
