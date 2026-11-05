"""Learner λ (spec 7.3): weekly, and on `learn`. Fetches the review comments of the last N merged PRs and calls
`agents/conventions/learner.py`'s `learn(comments, sdk_like, linter_config_files)` when that module exists; replies
on the PR (for `learn`) with the proposed `conventions.md` in a collapsed block."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

from ...github.status import trigger_handle
from ..deps import Deps, get_deps
from ._common import is_bot, log

DEFAULT_N = 50


class _Bundle:
    """Just enough of a Bundle for an AgentSDK that never reads code (the learner only labels comments)."""

    def __init__(self, repo: str):
        from ...models import ReviewContext
        z = "0" * 40
        self.ctx = ReviewContext(run_id="r-learn", repo=repo, base=z, head=z, merge_base=z)


def make_sdk(deps: Deps, repo: str):
    """An AgentSDK for the conventions manifest (its `structured()` labels comments), or None: the learner then
    uses its deterministic keyword fallback."""
    try:
        from ...sdk import AgentSDK
        from ...sdk.client import ClientFactory
        from ..deps import load_registry_safe
        reg = load_registry_safe(deps.settings.agents_dir, only=["conventions"])
        if "conventions" not in reg.agents:
            return None
        return AgentSDK(reg.manifest("conventions"), _Bundle(repo), ClientFactory(mode=deps.clients_mode))
    except Exception as e:   # noqa: BLE001
        log.warning("no model for the learner (%s); keyword fallback", type(e).__name__)
        return None


def load_learner(agents_dir: str | Path):
    for folder in (Path(agents_dir) / "conventions",):
        path = folder / "learner.py"
        if path.exists():
            spec = importlib.util.spec_from_file_location("bwr_conventions_learner", path,
                                                          submodule_search_locations=[str(folder)])
            if spec and spec.loader:
                mod = importlib.util.module_from_spec(spec)
                sys.modules["bwr_conventions_learner"] = mod
                if str(folder) not in sys.path:
                    sys.path.insert(0, str(folder))
                spec.loader.exec_module(mod)
                return getattr(mod, "learn", None)
    return None


def _markdown(result) -> str | None:
    if isinstance(result, tuple) and result:
        result = result[0]
    if result is None or isinstance(result, str):
        return result
    if isinstance(result, dict):
        return result.get("markdown") or result.get("conventions_md")
    return getattr(result, "markdown", None) or str(result)


def collect_comments(gh, repo: str, n: int) -> list[dict]:
    out = []
    for pr in gh.list_merged_prs(repo, limit=n):
        for c in gh.list_review_comments(repo, pr["number"]):
            if is_bot(c.get("user")):
                continue
            user = c.get("user") or {}
            out.append({"pr": pr["number"], "path": c.get("path"), "line": c.get("line"), "body": c.get("body") or "",
                        "author": user.get("login"), "author_type": user.get("type"),
                        "author_association": c.get("author_association"), "url": c.get("html_url")})
    return out


def handler(event, context=None, deps: Deps | None = None):
    deps = deps or get_deps()
    s = deps.settings
    repo, pr = event["repo"], event.get("pr")
    gh = deps.github(event["installation_id"], event["repo_id"])
    comments = collect_comments(gh, repo, int(event.get("limit") or DEFAULT_N))
    learn = load_learner(s.agents_dir)
    if learn is None:
        text = "The conventions learner isn't available in this deployment yet."
        proposal = None
    else:
        try:
            result = learn(comments, make_sdk(deps, repo), {})
            proposal = _markdown(result)
            text = (f"Proposed conventions from {len(comments)} review comments on recent merged pull requests. "
                    "Commit it as `.github/bandwidth-reviewer/conventions.md` to use it.")
        except Exception as e:   # noqa: BLE001
            log.error("learner failed: %s", type(e).__name__)
            proposal, text = None, f"Learning conventions didn't finish ({type(e).__name__})."
    deps.store.put_setup(repo, conventions="proposed" if proposal else "not set up yet")
    if pr:
        body = text
        if proposal:
            body += ("\n\n<details><summary>Proposed conventions.md</summary>\n\n```markdown\n"
                     + proposal.replace("```", "ˋˋˋ") + "\n```\n</details>")
        body += f"\n\n<sub>`{trigger_handle(s.trigger)} learn` re-learns.</sub>"
        gh.create_issue_comment(repo, int(pr), body)
    return {"repo": repo, "comments": len(comments), "proposed": bool(proposal)}
