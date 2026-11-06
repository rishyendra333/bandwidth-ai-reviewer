"""Runtime flags from AppConfig (docs/pipeline-contract.md, "Runtime flags").

Read through the AppConfig Lambda extension on localhost:2772 and cached for a short time. Without the extension
(tests, local) or when it fails, the contract's defaults are used, merged key by key with whatever was read.
"""

from __future__ import annotations

import copy
import json
import logging
import time
import urllib.request

log = logging.getLogger("bwr.flags")

DEFAULTS = {"kill_switch": False, "paused_orgs": [], "default_agents": "all",
            "paused_agents": [], "shadow_agents": [],
            "quotas": {"per_user_daily": 30, "per_repo_daily": 100, "per_org_daily": 1000}}
CACHE_S = 30
_cache: dict[str, tuple[float, dict]] = {}


def defaults() -> dict:
    return copy.deepcopy(DEFAULTS)


def merge(raw: dict | None) -> dict:
    out = defaults()
    if not isinstance(raw, dict):
        return out
    for k, v in raw.items():
        if k == "quotas" and isinstance(v, dict):
            out["quotas"].update({q: int(n) for q, n in v.items() if isinstance(n, (int, float))})
        elif k == "default_agents":
            if v == "all" or (isinstance(v, list) and all(isinstance(x, str) for x in v)):
                out[k] = v
        elif k in DEFAULTS and type(v) is type(DEFAULTS[k]):
            out[k] = v
    return out


def _fetch(url: str, timeout: float = 1.0) -> dict:
    with urllib.request.urlopen(url, timeout=timeout) as r:   # noqa: S310 - fixed localhost URL
        return json.loads(r.read().decode() or "{}")


def get_flags(settings=None, fetch=None, now: float | None = None) -> dict:
    """The flags in effect. `fetch(url) -> dict` is injectable for tests."""
    app = getattr(settings, "appconfig_application", "") if settings else ""
    env = getattr(settings, "appconfig_environment", "") if settings else ""
    prof = getattr(settings, "appconfig_profile", "") if settings else ""
    if not (app and env and prof):
        return defaults()
    url = f"http://localhost:2772/applications/{app}/environments/{env}/configurations/{prof}"
    t = now if now is not None else time.monotonic()
    hit = _cache.get(url)
    if hit and t - hit[0] < CACHE_S:
        return copy.deepcopy(hit[1])
    try:
        flags = merge((fetch or _fetch)(url))
    except Exception as e:   # noqa: BLE001 - the extension isn't there, or the config is malformed
        log.warning("AppConfig unavailable (%s); using defaults", type(e).__name__)
        flags = hit[1] if hit else defaults()
    _cache[url] = (t, flags)
    return copy.deepcopy(flags)


def clear_cache() -> None:
    _cache.clear()
