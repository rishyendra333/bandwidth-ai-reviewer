"""The Converse tool-use loop, grown from the blast-radius prototype's (spec 5.3).

Rules it follows, because Bedrock rejects requests that break them:
- every toolUse in an assistant turn is answered by a toolResult with the same id in the next user turn
- assistant messages are sent back exactly as returned
- the tool list stays the same for the whole conversation; toolChoice isn't forced

Budgets: turns, input tokens and wall time. When one runs out, the loop answers pending tool calls and asks
for `submit_findings` (a forced finish). Invalid findings get one retry with the validation errors.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field

from .client import ModelClient, ModelUnavailable, estimate_cost

FORCE_TEXT = ("You've reached the limit for this review. Call submit_findings now with the findings you have "
              "(an empty list is fine). Don't call any other tool.")
NUDGE_TEXT = "Call submit_findings now with your findings (an empty list is fine)."
SEVERITIES = {"critical", "high", "medium", "low"}


@dataclass
class LoopResult:
    findings: list[dict] = field(default_factory=list)
    status: str = "ok"           # ok | forced | no_submit | blocked | unavailable | error
    detail: str = ""
    turns: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cost: float = 0.0
    tool_calls: int = 0
    log: list[dict] = field(default_factory=list)


def validate_raw(items, required: list[str]) -> tuple[list[dict], list[str]]:
    """Light validation of model output; full validation happens when findings are built."""
    if not isinstance(items, list):
        return [], ["`findings` must be a list"]
    ok, errors = [], []
    for i, f in enumerate(items):
        if not isinstance(f, dict):
            errors.append(f"finding {i} is not an object")
            continue
        missing = [k for k in required if f.get(k) in (None, "")]
        if missing:
            errors.append(f"finding {i} is missing {', '.join(missing)}")
            continue
        try:
            f["line"] = int(f["line"])
            f["confidence"] = float(f["confidence"])
        except (TypeError, ValueError):
            errors.append(f"finding {i}: line must be an integer and confidence a number")
            continue
        if f["confidence"] > 1 and f["confidence"] <= 100:
            f["confidence"] /= 100
        if not 0 <= f["confidence"] <= 1:
            errors.append(f"finding {i}: confidence must be between 0 and 1")
            continue
        sev = str(f.get("severity", "")).lower()
        if "severity" in required and sev not in SEVERITIES:
            errors.append(f"finding {i}: severity must be one of {', '.join(sorted(SEVERITIES))}")
            continue
        if sev:
            f["severity"] = sev
        ok.append(f)
    return ok, errors


def _blocks(resp: dict) -> list[dict]:
    return resp.get("output", {}).get("message", {}).get("content", []) or []


def _try_parse(text: str):
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end <= start:
        return None
    try:
        data = json.loads(text[start:end + 1])
    except json.JSONDecodeError:
        return None
    return data.get("findings") if isinstance(data, dict) else None


def _result(use: dict, text: str, error: bool = False) -> dict:
    block = {"toolResult": {"toolUseId": use["toolUseId"], "content": [{"text": text}]}}
    if error:
        block["toolResult"]["status"] = "error"
    return block


def _append_user_text(messages: list[dict], text: str) -> None:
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


def run_loop(client: ModelClient, model_id: str, system: str, packet: str, tool_specs: list[dict], run_tool,
             required: list[str], max_turns: int = 12, input_budget: int = 120_000, deadline_s: float = 300.0,
             max_tokens: int = 4000, cache: bool = True) -> LoopResult:
    """`run_tool(name, input) -> str` answers tool calls. `submit_findings` ends the loop."""
    res = LoopResult()
    user_content = [{"text": packet}]
    if cache:
        user_content.append({"cachePoint": {"type": "default"}})
    messages: list[dict] = [{"role": "user", "content": user_content}]
    sys_blocks = [{"text": system}] + ([{"cachePoint": {"type": "default"}}] if cache else [])
    tool_config = {"tools": tool_specs + ([{"cachePoint": {"type": "default"}}] if cache else [])}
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
            resp = client.converse(modelId=model_id, system=sys_blocks, messages=messages, toolConfig=tool_config,
                                   inferenceConfig={"maxTokens": max_tokens})
        except ModelUnavailable as e:
            res.status, res.detail = "unavailable", str(e)[:300]
            return res
        except Exception as e:   # noqa: BLE001 - botocore ClientError, validation, network
            code = getattr(e, "response", {}).get("Error", {}).get("Code") if hasattr(e, "response") else None
            res.status, res.detail = "error", f"{code or type(e).__name__}: {str(e)[:250]}"
            return res
        res.turns += 1
        usage = resp.get("usage", {})
        res.input_tokens += usage.get("inputTokens", 0) + usage.get("cacheReadInputTokens", 0)
        res.output_tokens += usage.get("outputTokens", 0)
        res.cost = estimate_cost(model_id, res.input_tokens, res.output_tokens)
        stop = resp.get("stopReason")
        blocks = _blocks(resp)
        uses = [b["toolUse"] for b in blocks if "toolUse" in b]
        res.log.append({"turn": res.turns, "stopReason": stop, "usage": usage,
                        "tool_calls": [u["name"] for u in uses]})
        messages.append({"role": "assistant", "content": blocks})

        if stop in ("content_filtered", "guardrail_intervened"):
            res.status, res.detail = "blocked", f"model output was blocked ({stop})"
            _close_open_tool_uses(messages)
            return res

        if stop == "tool_use" or uses:
            submit = next((u for u in uses if u["name"] == "submit_findings"), None)
            results = []
            if submit is not None:
                findings, errors = validate_raw((submit.get("input") or {}).get("findings", []), required)
                if errors and not retried and not forcing:
                    retried = True
                    for u in uses:
                        msg = ("Invalid findings: " + "; ".join(errors[:10]) + ". Fix them and call submit_findings "
                               "again." if u is submit else "ignored")
                        results.append(_result(u, msg, error=u is submit))
                    messages.append({"role": "user", "content": results})
                    continue
                res.findings = findings
                if errors:
                    res.detail = f"{len(errors)} invalid finding(s) dropped"
                if res.status != "forced":
                    res.status = "ok"
                messages.append({"role": "user", "content": [
                    _result(u, "Review finished." if u is submit else "ignored: review finished") for u in uses]})
                return res
            if forcing:
                res.status, res.detail = "no_submit", "the model called other tools after being asked to submit"
                _close_open_tool_uses(messages)
                return res
            for u in uses:
                if stop == "max_tokens" and u is uses[-1]:
                    results.append(_result(u, "Your tool input was cut off. Retry with a shorter input.", error=True))
                    continue
                res.tool_calls += 1
                results.append(_result(u, run_tool(u["name"], u.get("input") or {})))
            messages.append({"role": "user", "content": results})
            continue

        text = " ".join(b.get("text", "") for b in blocks)
        if not nudged and not forcing:
            nudged = True
            messages.append({"role": "user", "content": [{"text": NUDGE_TEXT}]})
            continue
        parsed = _try_parse(text)
        if parsed is not None:
            res.findings, _ = validate_raw(parsed, required)
            res.detail = "findings parsed from text"
            return res
        res.status, res.detail = "no_submit", "the model ended without calling submit_findings"
        return res
