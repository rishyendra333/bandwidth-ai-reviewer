"""Model clients for the Bedrock Converse API: the real one, a rule-enforcing fake, a recorder and a replayer.

Record and replay (spec 5.3): every model call can be saved and replayed exactly. Replay is keyed by a hash of
the request (agent, role, system prompt and the conversation so far), so a replayed review is deterministic and
needs no AWS credentials. A request with no recording raises `NoRecording`; agents treat that like an
unavailable model and still post their deterministic findings.
"""

from __future__ import annotations

import hashlib
import itertools
import json
import os
import random
import time
from pathlib import Path
from typing import Protocol

# Model aliases used in manifests → Bedrock model or inference-profile IDs. Override per environment with
# BWR_MODEL_SONNET / BWR_MODEL_HAIKU (Terraform sets them on every agent function). Confirm the IDs your
# account can call with `bwr doctor --live` on day 1.
DEFAULT_MODELS = {
    "sonnet": "anthropic.claude-sonnet-5-5",
    "haiku": "anthropic.claude-haiku-5-5",
}

# Rough USD per million tokens (input, output), for the cost estimate only. Bedrock bills separately.
PRICES = {
    "sonnet": (2.0, 10.0),
    "haiku": (0.10, 0.50),
    "openai.gpt-oss-120b-1:0": (0.15, 0.60),
}
DEFAULT_PRICE = (3.0, 15.0)


def resolve_model(alias: str | None) -> str:
    if not alias:
        alias = "sonnet"
    if alias.lower() == "none":
        return "none"
    env = os.environ.get(f"BWR_MODEL_{alias.upper().replace('-', '_')}")
    return env or DEFAULT_MODELS.get(alias, alias)


def estimate_cost(model_id: str, input_tokens: int, output_tokens: int) -> float:
    key = next((k for k in PRICES if k in model_id), None)
    pin, pout = PRICES.get(key, DEFAULT_PRICE) if key else DEFAULT_PRICE
    return round(input_tokens / 1e6 * pin + output_tokens / 1e6 * pout, 6)


class ModelClient(Protocol):
    def converse(self, **request) -> dict: ...


class ModelUnavailable(RuntimeError):
    """No model for this call: no credentials, `model: none`, throttled after retries, or no recording."""


class NoRecording(ModelUnavailable):
    pass


THROTTLE_CODES = {"ThrottlingException", "TooManyRequestsException", "ServiceUnavailableException",
                  "ModelNotReadyException"}


class BedrockClient:
    """bedrock-runtime Converse with jittered backoff on throttling."""

    def __init__(self, region: str | None = None, max_attempts: int = 5):
        import boto3
        from botocore.config import Config

        self.client = boto3.client(
            "bedrock-runtime", region_name=region or os.environ.get("AWS_REGION", "us-west-2"),
            config=Config(retries={"mode": "standard", "max_attempts": 2}, read_timeout=120, connect_timeout=5),
        )
        self.max_attempts = max_attempts

    def converse(self, **request) -> dict:
        for attempt in range(self.max_attempts):
            try:
                return self.client.converse(**request)
            except Exception as e:   # noqa: BLE001
                code = getattr(e, "response", {}).get("Error", {}).get("Code") if hasattr(e, "response") else None
                if code in THROTTLE_CODES and attempt < self.max_attempts - 1:
                    time.sleep(min(20.0, (2 ** attempt) + random.uniform(0, 1)))
                    continue
                if code in THROTTLE_CODES:
                    raise ModelUnavailable(f"Bedrock throttled after {self.max_attempts} attempts") from e
                raise
        raise ModelUnavailable("unreachable")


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
    """Scripted responses, in order, with every request checked against Converse's rules.

    `responses` may also be a callable(request) -> response, for tests that answer based on the prompt."""

    replayed = True

    def __init__(self, responses=None):
        self.script = responses if callable(responses) else list(responses or [])
        self.requests: list[dict] = []

    def converse(self, **request) -> dict:
        check_messages(request["messages"])
        self.requests.append(json.loads(json.dumps(request, default=str)))
        if callable(self.script):
            return self.script(request)
        if not self.script:
            raise ConverseRuleError("fake client ran out of scripted responses")
        return self.script.pop(0)


def request_key(request: dict, agent: str = "", role: str = "") -> str:
    """Stable key for a Converse request: same agent, role, system prompt and messages → same key."""
    body = {"agent": agent, "role": role, "system": request.get("system"), "messages": request.get("messages")}
    raw = json.dumps(body, sort_keys=True, default=str, ensure_ascii=False)
    return hashlib.sha256(raw.encode()).hexdigest()[:24]


class RecordingClient:
    """Wraps a real client and saves each response under its request key in `dir/<agent>.json`."""

    def __init__(self, inner: ModelClient, directory: str | Path, agent: str, role: str = ""):
        self.inner, self.dir, self.agent, self.role = inner, Path(directory), agent, role

    def converse(self, **request) -> dict:
        resp = self.inner.converse(**request)
        path = self.dir / f"{self.agent}.json"
        self.dir.mkdir(parents=True, exist_ok=True)
        data = json.loads(path.read_text()) if path.exists() else {}
        data[request_key(request, self.agent, self.role)] = {k: v for k, v in resp.items() if k != "ResponseMetadata"}
        path.write_text(json.dumps(data, indent=1, sort_keys=True, default=str))
        return resp


class ReplayClient:
    """Answers from recordings made by RecordingClient. Unknown requests raise NoRecording."""

    replayed = True

    def __init__(self, directory: str | Path, agent: str, role: str = ""):
        self.agent, self.role = agent, role
        path = Path(directory) / f"{agent}.json"
        self.data = json.loads(path.read_text()) if path.exists() else {}

    def converse(self, **request) -> dict:
        check_messages(request["messages"])
        key = request_key(request, self.agent, self.role)
        if key not in self.data:
            raise NoRecording(f"no recorded response for {self.agent}/{self.role} request {key}")
        return self.data[key]


class ClientFactory:
    """Hands each agent and role its client: live Bedrock, recording, replay, a fake, or none."""

    def __init__(self, mode: str = "auto", replay_dir: str | Path | None = None, record_dir: str | Path | None = None,
                 fake: ModelClient | None = None, region: str | None = None):
        self.mode, self.replay_dir, self.record_dir, self.fake, self.region = mode, replay_dir, record_dir, fake, region
        self._live: ModelClient | None = None

    @staticmethod
    def has_credentials() -> bool:
        if os.environ.get("AWS_BEARER_TOKEN_BEDROCK") or os.environ.get("AWS_ACCESS_KEY_ID"):
            return True
        if os.environ.get("AWS_PROFILE") or os.environ.get("AWS_LAMBDA_FUNCTION_NAME"):
            return True
        try:
            import boto3
            return boto3.Session().get_credentials() is not None
        except Exception:   # noqa: BLE001
            return False

    def for_agent(self, agent: str, role: str = "") -> ModelClient | None:
        if self.fake is not None:
            return self.fake
        if self.mode == "none":
            return None
        if self.replay_dir:
            return ReplayClient(self.replay_dir, agent, role)
        if self.mode == "auto" and not self.has_credentials():
            return None
        if self._live is None:
            self._live = BedrockClient(self.region)
        if self.record_dir:
            return RecordingClient(self._live, self.record_dir, agent, role)
        return self._live


# ---------- helpers for scripted responses in tests ----------

_ids = itertools.count(1)


def tool_use(*calls: tuple[str, dict], text: str = "", tokens=(1000, 100)) -> dict:
    content = [{"text": text}] if text else []
    content += [{"toolUse": {"toolUseId": f"tool-{next(_ids)}", "name": n, "input": i}} for n, i in calls]
    return {"output": {"message": {"role": "assistant", "content": content}}, "stopReason": "tool_use",
            "usage": {"inputTokens": tokens[0], "outputTokens": tokens[1]}}


def text_reply(text: str, stop: str = "end_turn", tokens=(1000, 100)) -> dict:
    return {"output": {"message": {"role": "assistant", "content": [{"text": text}]}}, "stopReason": stop,
            "usage": {"inputTokens": tokens[0], "outputTokens": tokens[1]}}


def submit(findings: list[dict], tokens=(1000, 100)) -> dict:
    return tool_use(("submit_findings", {"findings": findings}), tokens=tokens)
