"""Events λ (spec 4.2, 8): SQS events queue. Nothing here posts.

- push to the default branch → fetch its head as git objects → Index (async)
- pull_request closed → 👍/👎 reactions on the bot's review comments → feedback
- pull_request_review_thread resolved → feedback ("acknowledged")
- installation / installation_repositories → record the install, allowlist check, setup (index), purge on removal
"""

from __future__ import annotations

from pathlib import Path

from ...github.post import agent_of_comment
from ...github.status import parse_fingerprint
from .. import s3 as s3u
from ..deps import Deps, get_deps
from ._common import fetch_objects, is_bot, log, sqs_messages, url_prefix_of

REACTIONS = {"+1": "thumbs_up", "-1": "thumbs_down"}


def handler(event, context=None, deps: Deps | None = None):
    deps = deps or get_deps()
    failures = []
    for message_id, msg in sqs_messages(event):
        try:
            process(msg, deps)
        except Exception as e:   # noqa: BLE001
            log.error("event %s failed: %s", msg.get("event"), type(e).__name__)
            failures.append({"itemIdentifier": message_id})
    return {"batchItemFailures": failures}


def process(msg: dict, deps: Deps) -> str:
    name, p = msg.get("event"), msg.get("payload") or {}
    s = deps.settings
    inst = int((p.get("installation") or {}).get("id") or 0)
    if name in ("installation", "installation_repositories"):
        return _installation(name, p, inst, deps)
    if not s.installation_allowed(inst):
        return "not_allowed"
    repo = (p.get("repository") or {}).get("full_name", "")
    repo_id = int((p.get("repository") or {}).get("id") or 0)
    if name == "push":
        default = (p.get("repository") or {}).get("default_branch")
        if p.get("deleted") or p.get("ref") != f"refs/heads/{default}" or not p.get("after"):
            return "ignored"
        return index_repo(deps, inst, repo, repo_id, p["after"],
                          (p.get("repository") or {}).get("clone_url") or f"{s.html_base}/{repo}.git")
    if name == "pull_request" and p.get("action") == "closed":
        return collect_reactions(deps, inst, repo, repo_id, int(p["pull_request"]["number"]))
    if name == "pull_request_review_thread" and p.get("action") == "resolved":
        return thread_resolved(deps, repo, p)
    return "ignored"


def index_repo(deps: Deps, inst: int, repo: str, repo_id: int, sha: str, clone_url: str) -> str:
    s = deps.settings
    work = Path(s.tmp_dir) / f"bwr-index-fetch-{sha[:12]}"
    s3u.wipe(work)
    try:
        if deps.git_remote is not None:
            remote, token = deps.git_remote({"repo": repo, "head_sha": sha})
        else:
            remote, token = clone_url, deps.token(inst, repo_id)
        git_dir = fetch_objects(work / "git", remote, [sha], token=token, url_prefix=url_prefix_of(clone_url))
        key = s3u.raw_key(repo, sha)
        s3u.put_bytes(deps.s3, s.runs_bucket, key, s3u.tar_dir(git_dir), "application/gzip")
    finally:
        s3u.wipe(work)
        work.rmdir()
    deps.invoke(s.index_function, {"repo": repo, "sha": sha, "raw_key": key, "installation_id": inst})
    return "index"


def collect_reactions(deps: Deps, inst: int, repo: str, repo_id: int, pr: int) -> str:
    s, store = deps.settings, deps.store
    gh = deps.github(inst, repo_id)
    known = store.fingerprints(repo)
    n = 0
    for c in gh.list_review_comments(repo, pr):
        if (c.get("user") or {}).get("login") != s.bot_login or c.get("in_reply_to_id"):
            continue
        fp, _ = parse_fingerprint(c.get("body"))
        if not fp:
            continue
        info = known.get(fp) or {}
        agent = info.get("agent") or agent_of_comment(c.get("body") or "")
        for r in gh.review_comment_reactions(repo, c["id"]):
            signal = REACTIONS.get(r.get("content"))
            if signal and not is_bot(r.get("user")):
                store.put_feedback(repo, fp, signal, agent, info.get("version"), by=(r.get("user") or {}).get("login"),
                                   pr=pr)
                n += 1
    return f"feedback:{n}"


def thread_resolved(deps: Deps, repo: str, p: dict) -> str:
    s, store = deps.settings, deps.store
    sender = p.get("sender") or {}
    if is_bot(sender):
        return "ignored"   # the bot resolving its own fixed threads isn't feedback
    comments = (p.get("thread") or {}).get("comments") or []
    if not comments or (comments[0].get("user") or {}).get("login") != s.bot_login:
        return "ignored"
    fp, _ = parse_fingerprint(comments[0].get("body"))
    if not fp:
        return "ignored"
    info = store.fingerprints(repo).get(fp) or {}
    store.put_feedback(repo, fp, "resolved", info.get("agent") or agent_of_comment(comments[0].get("body") or ""),
                       info.get("version"), by=sender.get("login"), pr=(p.get("pull_request") or {}).get("number"))
    return "feedback:resolved"


def _installation(name: str, p: dict, inst: int, deps: Deps) -> str:
    s, store = deps.settings, deps.store
    action = p.get("action", "")
    account = ((p.get("installation") or {}).get("account") or {}).get("login", "")
    allowed = s.installation_allowed(inst)
    current = store.get_install(inst) or {}
    repos = set(current.get("repos") or [])
    if name == "installation":
        listed = [r for r in p.get("repositories") or []]
        if action in ("deleted", "suspend"):
            store.put_install(inst, account, sorted(repos | {r["full_name"] for r in listed}), allowed, deleted=True)
            targets = sorted(repos | {r["full_name"] for r in listed})
            if targets:
                deps.invoke(s.purge_function, {"repos": targets})
            return "uninstalled"
        added, removed = listed, []
    else:
        added, removed = p.get("repositories_added") or [], p.get("repositories_removed") or []
    repos |= {r["full_name"] for r in added}
    repos -= {r["full_name"] for r in removed}
    store.put_install(inst, account, sorted(repos), allowed)
    if removed:
        deps.invoke(s.purge_function, {"repos": [r["full_name"] for r in removed]})
    if not allowed:
        log.warning("installation %s (%s) isn't on the allowlist; nothing is set up", inst, account)
        return "not_allowed"
    gh = None
    for r in added:   # background setup: the code index for each repo's default branch. Nothing is posted.
        try:
            gh = gh or deps.github(inst, r["id"])
            info = gh.get_repo(r["full_name"])
            sha = gh.get_branch_sha(r["full_name"], info["default_branch"])
            index_repo(deps, inst, r["full_name"], r["id"], sha, info.get("clone_url") or "")
            store.put_setup(r["full_name"], conventions="not set up yet")
        except Exception as e:   # noqa: BLE001 - setup retries on the next push
            log.warning("setup of %s failed: %s", r.get("full_name"), type(e).__name__)
    return "installed"
