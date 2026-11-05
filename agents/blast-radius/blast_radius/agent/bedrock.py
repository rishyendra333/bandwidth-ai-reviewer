"""Model clients: the real Bedrock Converse client, a rule-enforcing fake, and a recorder."""

from __future__ import annotations

import itertools
import json
import os
from pathlib import Path
from typing import Protocol

# Rough USD per million tokens (input, output), for the run log's cost estimate only.
PRICES = {
    "openai.gpt-oss-120b-1:0": (0.15, 0.60),
    "openai.gpt-oss-20b-1:0": (0.07, 0.30),
    "qwen.qwen3-coder-30b-a3b-v1:0": (0.15, 0.60),
}
DEFAULT_PRICE = (3.0, 15.0)


def estimate_cost(model_id: str, input_tokens: int, output_tokens: int) -> float:
    pin, pout = PRICES.get(model_id, DEFAULT_PRICE)
    return round(input_tokens / 1e6 * pin + output_tokens / 1e6 * pout, 5)


class ModelClient(Protocol):
    def converse(self, **request) -> dict: ...


class BedrockClient:
    def __init__(self, region: str | None = None):
        import boto3
        from botocore.config import Config

        self.client = boto3.client(
            "bedrock-runtime",
            region_name=region or os.environ.get("AWS_REGION", "us-west-2"),
            config=Config(retries={"mode": "adaptive", "max_attempts": 6}, read_timeout=120),
        )

    def converse(self, **request) -> dict:
        return self.client.converse(**request)


class ConverseRuleError(AssertionError):
    """The request would be rejected by Bedrock Converse."""


def check_messages(messages: list[dict]) -> None:
    """Enforce the Converse rules the loop depends on, so tests fail where Bedrock would."""
    if not messages or messages[0]["role"] != "user":
        raise ConverseRuleError("conversation must start with a user message")
    for prev, cur in zip(messages, messages[1:], strict=False):
        if prev["role"] == cur["role"]:
            raise ConverseRuleError("roles must alternate")
    for i, m in enumerate(messages):
        if m["role"] != "assistant":
            continue
        uses = [b["toolUse"]["toolUseId"] for b in m["content"] if "toolUse" in b]
        if not uses:
            continue
        if i + 1 >= len(messages):
            raise ConverseRuleError("toolUse blocks must be answered before the next request")
        results = [b["toolResult"]["toolUseId"] for b in messages[i + 1]["content"] if "toolResult" in b]
        if sorted(results) != sorted(uses):
            raise ConverseRuleError(f"toolUse {uses} answered with toolResult {results}")


class FakeClient:
    """Replays scripted responses and checks every request against Converse's rules."""

    def __init__(self, responses: list[dict]):
        self.responses = list(responses)
        self.requests: list[dict] = []

    def converse(self, **request) -> dict:
        check_messages(request["messages"])
        self.requests.append(json.loads(json.dumps(request, default=str)))
        if not self.responses:
            raise ConverseRuleError("fake client ran out of scripted responses")
        return self.responses.pop(0)


class RecordingClient:
    """Wraps a real client and saves every response, so the run can be replayed in tests."""

    def __init__(self, inner: ModelClient, path: str | Path):
        self.inner, self.path, self.responses = inner, Path(path), []

    def converse(self, **request) -> dict:
        resp = self.inner.converse(**request)
        self.responses.append({k: v for k, v in resp.items() if k != "ResponseMetadata"})
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self.responses, indent=1, default=str))
        return resp


def load_transcript(path: str | Path) -> FakeClient:
    client = FakeClient(json.loads(Path(path).read_text()))
    client.replayed = True   # the review footer says so instead of naming a model and token counts
    return client


# ---------- helpers for writing scripted responses in tests ----------

_ids = itertools.count(1)

def tool_use(*calls: tuple[str, dict], text: str = "", tokens=(1000, 100)) -> dict:
    content = [{"text": text}] if text else []
    content += [{"toolUse": {"toolUseId": f"tool-{next(_ids)}", "name": n, "input": i}} for n, i in calls]
    return {"output": {"message": {"role": "assistant", "content": content}}, "stopReason": "tool_use",
            "usage": {"inputTokens": tokens[0], "outputTokens": tokens[1]}}


def text_reply(text: str, stop: str = "end_turn", tokens=(1000, 100)) -> dict:
    return {"output": {"message": {"role": "assistant", "content": [{"text": text}]}}, "stopReason": stop,
            "usage": {"inputTokens": tokens[0], "outputTokens": tokens[1]}}
