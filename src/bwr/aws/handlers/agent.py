"""Agent λ (spec 4.3 step 5; in the VPC; one function per manifest, `AGENT_NAME` from the environment).

Wipes its /tmp work dir at start and end, downloads the bundle through its presigned GET URL, runs the agent with
`bwr.runner.run_one`, and PUTs the AgentResult JSON through its presigned PUT URL. No GitHub credentials, no other
S3 access.
"""

from __future__ import annotations

import shutil
from pathlib import Path

from ...bundle import Bundle
from ...runner import run_one
from ...sdk.client import ClientFactory
from .. import s3 as s3u
from ..deps import Deps, get_deps, load_registry_safe


def handler(event, context=None, deps: Deps | None = None):
    deps = deps or get_deps()
    s = deps.settings
    name = s.agent_name or event.get("agent")
    if event.get("agent") != name:
        raise ValueError(f"this function runs {name}, not {event.get('agent')}")
    work = Path(s.tmp_dir) / f"bwr-agent-{name}"
    s3u.wipe(work)
    try:
        s3u.untar(deps.get(event["bundle_url"]), work / "bundle")
        reg = load_registry_safe(s.agents_dir, only=[name])
        if name not in reg.agents:
            raise RuntimeError(f"agent {name} isn't in this image")
        deadline = None
        if context is not None and hasattr(context, "get_remaining_time_in_millis"):
            deadline = max(10.0, context.get_remaining_time_in_millis() / 1000 - 20)
        with Bundle.load(work / "bundle", work_dir=work / "scratch") as bundle:
            res = run_one(reg.agents[name], bundle, ClientFactory(mode=deps.clients_mode), deadline_s=deadline)
        deps.put(event["out_url"], res.model_dump_json().encode())
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return {"agent": name, "run_id": event.get("run_id"), "status": res.status, "out_key": event["out_key"],
            "detail": (res.detail or "")[:300], "shadow": bool(event.get("shadow"))}
