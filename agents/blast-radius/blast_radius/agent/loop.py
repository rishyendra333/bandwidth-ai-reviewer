"""The Converse tool-use loop, with explicit handling for every stopReason.

Rules this loop follows (Bedrock rejects requests that break them):
- every toolUse in an assistant turn is answered by a toolResult with the same id in the next user turn;
- assistant messages are sent back exactly as returned (including reasoningContent blocks);
- the full tool list stays in toolConfig for the whole conversation; toolChoice isn't used.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field

from .bedrock import ModelClient, estimate_cost
from .tools import ToolBox, validate_findings

FORCE_TEXT = ("You've reached the limit for this review. Call submit_findings now with the findings you have "
              "(an empty list is fine). Don't call any other tool.")
NUDGE_TEXT = "Call submit_findings now with your findings (an empty list is fine)."


@dataclass
class AgentResult:
    findings: list = field(default_factory=list)
    status: str = "ok"          # ok | forced | no_submit | blocked | error
    detail: str = ""
    error_class: str | None = None
    turns: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cost: float = 0.0
    log: list[dict] = field(default_factory=list)


def _blocks(resp: dict) -> list[dict]:
    return resp.get("output", {}).get("message", {}).get("content", []) or []


def _try_parse_findings(text: str):
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end <= start:
        return None
    try:
        data = json.loads(text[start:end + 1])
    except json.JSONDecodeError:
        return None
    return data.get("findings") if isinstance(data, dict) else None


def run_agent(client: ModelClient, model_id: str, system: str, packet: str, tools: ToolBox,
              max_turns: int = 10, input_budget: int = 120_000, deadline_s: float = 300.0,
              max_tokens: int = 4000) -> AgentResult:
    res = AgentResult()
    messages: list[dict] = [{"role": "user", "content": [{"text": packet}]}]
    tool_config = {"tools": tools.specs()}
    started = time.monotonic()
    nudged = retried = forcing = False

    while True:
        over = (res.turns >= max_turns - 1 or res.input_tokens >= input_budget
                or time.monotonic() - started > deadline_s)
        if over and not forcing:
            forcing = True
            res.status = "forced"
            _append_user_text(messages, FORCE_TEXT)
        try:
            resp = client.converse(
                modelId=model_id, system=[{"text": system}], messages=messages, toolConfig=tool_config,
                inferenceConfig={"maxTokens": max_tokens, "temperature": 0},
            )
        except Exception as e:  # botocore ClientError, ParamValidationError, network errors
            code = getattr(e, "response", {}).get("Error", {}).get("Code") if hasattr(e, "response") else None
            res.status, res.error_class, res.detail = "error", code or type(e).__name__, str(e)[:300]
            return res
        res.turns += 1
        usage = resp.get("usage", {})
        res.input_tokens += usage.get("inputTokens", 0)
        res.output_tokens += usage.get("outputTokens", 0)
        res.cost = estimate_cost(model_id, res.input_tokens, res.output_tokens)
        stop = resp.get("stopReason")
        blocks = _blocks(resp)
        res.log.append({"turn": res.turns, "stopReason": stop, "usage": usage,
                        "tool_calls": [b["toolUse"]["name"] for b in blocks if "toolUse" in b],
                        "text": " ".join(b.get("text", "") for b in blocks)[:500]})
        messages.append({"role": "assistant", "content": blocks})

        if stop in ("content_filtered", "guardrail_intervened"):
            res.status, res.detail = "blocked", f"model output was blocked ({stop})"
            _close_open_tool_uses(messages)
            return res

        uses = [b["toolUse"] for b in blocks if "toolUse" in b]
        if stop == "tool_use" or uses:
            submit = next((u for u in uses if u["name"] == "submit_findings"), None)
            results = []
            if submit is not None:
                findings, errors = validate_findings((submit.get("input") or {}).get("findings", []))
                if errors and not retried and not forcing:
                    retried = True
                    for u in uses:
                        msg = ("Invalid findings: " + "; ".join(errors) + ". Fix them and call submit_findings again."
                               if u is submit else "ignored")
                        results.append(_result(u, msg, error=u is submit))
                    messages.append({"role": "user", "content": results})
                    continue
                res.findings = findings
                if errors:
                    res.detail = f"{len(errors)} invalid finding(s) dropped"
                if res.status != "forced":
                    res.status = "ok"
                for u in uses:   # answer everything so the transcript stays valid
                    results.append(_result(u, "Review finished." if u is submit else "ignored: review finished"))
                messages.append({"role": "user", "content": results})
                return res
            if forcing:
                res.status, res.detail = "no_submit", "model called other tools after being asked to submit"
                _close_open_tool_uses(messages)
                return res
            for u in uses:
                if stop == "max_tokens" and u is uses[-1]:
                    results.append(_result(u, "Your tool input was cut off. Retry with a shorter input.", error=True))
                    continue
                results.append(_result(u, tools.run(u["name"], u.get("input") or {})))
            messages.append({"role": "user", "content": results})
            continue

        # end_turn / max_tokens / stop_sequence with text only
        text = " ".join(b.get("text", "") for b in blocks)
        if not nudged and not forcing:
            nudged = True
            messages.append({"role": "user", "content": [{"text": NUDGE_TEXT}]})
            continue
        parsed = _try_parse_findings(text)
        if parsed is not None:
            res.findings, errors = validate_findings(parsed)
            res.detail = "findings parsed from text"
            return res
        res.status, res.detail = "no_submit", "model ended without calling submit_findings"
        return res


def _result(use: dict, text: str, error: bool = False) -> dict:
    block = {"toolResult": {"toolUseId": use["toolUseId"], "content": [{"text": text}]}}
    if error:
        block["toolResult"]["status"] = "error"
    return block


def _append_user_text(messages: list[dict], text: str) -> None:
    """Add text to the next user turn. If the last message is a user turn (tool results), extend it."""
    if messages[-1]["role"] == "user":
        messages[-1]["content"].append({"text": text})
    else:
        messages.append({"role": "user", "content": [{"text": text}]})


def _close_open_tool_uses(messages: list[dict]) -> None:
    last = messages[-1]
    if last["role"] == "assistant":
        uses = [b["toolUse"] for b in last["content"] if "toolUse" in b]
        if uses:
            messages.append({"role": "user", "content": [_result(u, "ignored: review finished") for u in uses]})
