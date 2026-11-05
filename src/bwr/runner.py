"""Run agents: one at a time in a Lambda, in parallel locally. A failing agent never fails the review."""

from __future__ import annotations

import concurrent.futures as cf
import time
import traceback

from .agent import BaseAgent
from .bundle import Bundle
from .models import AgentResult
from .sdk import AgentSDK
from .sdk.client import ClientFactory


def run_one(agent: BaseAgent, bundle: Bundle, clients: ClientFactory, deadline_s: float | None = None) -> AgentResult:
    started = time.monotonic()
    sdk = AgentSDK(agent.manifest, bundle, clients, deadline_s=deadline_s)
    try:
        cands = agent.candidates(bundle.ctx, bundle)
        res = agent.run(bundle.ctx, bundle, cands, sdk)
    except Exception as e:   # noqa: BLE001 - the agent's own bug; recorded, others still post
        tb = traceback.format_exc(limit=4)
        res = AgentResult(agent=agent.name, version=agent.manifest.version, status="error",
                          detail=f"{type(e).__name__}: {str(e)[:200]}", notes=[], telemetry=sdk.telemetry)
        res.notes.append(f"{agent.name} didn't finish: internal error ({type(e).__name__}).")
        res.dropped = list(sdk.dropped)
        import logging
        logging.getLogger("bwr").error("agent %s failed: %s", agent.name, tb)
    for f in res.findings:
        f.agent = agent.name
    res.telemetry.seconds = round(time.monotonic() - started, 2)
    return res


def run_agents(agents: list[BaseAgent], bundle: Bundle, clients: ClientFactory, parallel: bool = True,
               timeout_s: float | None = None) -> list[AgentResult]:
    if not agents:
        return []
    if not parallel or len(agents) == 1:
        return [run_one(a, bundle, clients) for a in agents]
    out: dict[str, AgentResult] = {}
    pool = cf.ThreadPoolExecutor(max_workers=min(5, len(agents)))
    futs = {pool.submit(run_one, a, bundle, clients): a for a in agents}
    limit = timeout_s or max(a.manifest.timeout_s for a in agents) + 30
    done, pending = cf.wait(futs, timeout=limit)
    for fut in done:
        out[futs[fut].name] = fut.result()
    for fut in pending:
        a = futs[fut]
        out[a.name] = AgentResult(agent=a.name, version=a.manifest.version, status="timeout",
                                  detail=f"didn't finish in {int(limit)} s",
                                  notes=[f"{a.name} didn't finish in time."])
    pool.shutdown(wait=False, cancel_futures=True)   # a stuck agent thread can't hold up the review
    return [out[a.name] for a in agents]
