"""Installation tokens for GitHub callers (spec 4.2).

Each caller invokes its own broker alias (`BWR_TOKEN_BROKER_FUNCTION:BWR_TOKEN_BROKER_ALIAS`); the scope comes from
the alias, never from the request. The token is cached in memory until 5 minutes before it expires, and is never
logged, returned in Step Functions output, or put in an exception message.
"""

from __future__ import annotations

import json
import threading
import time
from datetime import datetime

_cache: dict[tuple[str, int, int], tuple[float, str]] = {}
_lock = threading.Lock()


class TokenUnavailable(RuntimeError):
    pass


def _expiry(expires_at: str | None) -> float:
    if not expires_at:
        return time.time() + 50 * 60
    try:
        return datetime.fromisoformat(expires_at.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return time.time() + 50 * 60


def get_token(settings, installation_id: int, repository_id: int, lambda_client=None) -> str:
    fn, alias = settings.token_broker_function, settings.token_broker_alias
    if not fn or not alias:
        raise TokenUnavailable("BWR_TOKEN_BROKER_FUNCTION and BWR_TOKEN_BROKER_ALIAS must be set")
    key = (alias, int(installation_id), int(repository_id))
    with _lock:
        hit = _cache.get(key)
        if hit and hit[0] - 300 > time.time():
            return hit[1]
    if lambda_client is None:
        import boto3
        lambda_client = boto3.client("lambda")
    r = lambda_client.invoke(FunctionName=f"{fn}:{alias}", InvocationType="RequestResponse",
                             Payload=json.dumps({"installation_id": int(installation_id),
                                                 "repository_id": int(repository_id)}).encode())
    body = r["Payload"].read() if hasattr(r.get("Payload"), "read") else r.get("Payload")
    if r.get("FunctionError"):
        raise TokenUnavailable(f"token broker ({alias}) failed")
    try:
        data = json.loads(body)
        token = data["token"]
    except Exception:   # noqa: BLE001 - never echo the payload: it may hold a token
        raise TokenUnavailable(f"token broker ({alias}) returned no token") from None
    with _lock:
        _cache[key] = (_expiry(data.get("expires_at")), token)
    return token


def clear_cache() -> None:
    with _lock:
        _cache.clear()
