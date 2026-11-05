"""Shared helpers for the infra agent tests: throwaway repos, a scripted judge, and no network."""

from __future__ import annotations

import re
import socket
import subprocess

import pytest

from bwr.runner import run_one
from bwr.sdk.client import ClientFactory, FakeClient, tool_use
from bwr.testing import load_agent, make_bundle


@pytest.fixture(autouse=True)
def no_network_no_terraform(monkeypatch):
    """Outbound connections fail, and the only subprocess allowed is git (used by the bundle)."""
    def refuse(*a, **k):
        raise OSError("network disabled in infra agent tests")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    real_popen = subprocess.Popen

    class GitOnlyPopen(real_popen):   # type: ignore[misc, valid-type]
        def __init__(self, args, *a, **k):
            argv = [args] if isinstance(args, str) else list(args)
            prog = str(argv[0]).rsplit("/", 1)[-1] if argv else ""
            if prog != "git":
                raise AssertionError(f"infra agent started a subprocess: {argv[:3]}")
            super().__init__(args, *a, **k)

    monkeypatch.setattr(subprocess, "Popen", GitOnlyPopen)
    yield


@pytest.fixture
def agent():
    return load_agent("infra")


@pytest.fixture
def bundle(tmp_path):
    made = []

    def make(base: dict, head: dict, **kw):
        b = make_bundle(tmp_path / f"r{len(made)}", base, head, **kw)
        made.append(b)
        return b

    yield make
    for b in made:
        b.close()


def judge_client(verdict: str = "confirm", reason: str = "worth asking", confidence: float = 0.9,
                 per_rule: dict | None = None, verify: str = "confirm") -> FakeClient:
    """A fake Bedrock client: answers submit_judgments for every candidate in the prompt, and submit_verdict."""
    per_rule = per_rule or {}

    def answer(request):
        tool = request["toolConfig"]["tools"][0]["toolSpec"]["name"]
        text = request["messages"][0]["content"][0]["text"]
        if tool == "submit_verdict":
            return tool_use(("submit_verdict", {"verdict": verify, "confidence": 0.9, "reason": "cited code shows it"}))
        judgments = []
        for m in re.finditer(r"## Candidate (\d+): (\S+) at", text):
            v, r = per_rule.get(m.group(2), (verdict, reason))
            judgments.append({"index": int(m.group(1)), "verdict": v, "confidence": confidence, "reason": r})
        return tool_use(("submit_judgments", {"judgments": judgments}))

    return FakeClient(answer)


@pytest.fixture
def run():
    def go(agent, bundle, client=None):
        clients = ClientFactory(fake=client) if client is not None else ClientFactory(mode="none")
        return run_one(agent, bundle, clients)
    return go


@pytest.fixture
def judge():
    """`judge(verdict=..., reason=..., per_rule={rule: (verdict, reason)})` → a FakeClient."""
    return judge_client
