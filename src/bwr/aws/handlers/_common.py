"""Shared bits for the handlers: run IDs, trigger extraction from webhook payloads, replies, git fetch."""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

log = logging.getLogger("bwr")
if not logging.getLogger().handlers:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")


class ForcePushed(Exception):
    """The commit to review no longer exists (Step Functions error name: ForcePushed)."""


class ReviewError(Exception):
    pass


def run_id_for(delivery_id: str) -> str:
    return "r-" + hashlib.sha256(delivery_id.encode()).hexdigest()[:8]


def is_bot(user: dict | None) -> bool:
    user = user or {}
    return user.get("type") == "Bot" or str(user.get("login", "")).endswith("[bot]")


@dataclass
class Trigger:
    event: str
    kind: str                         # issue_comment | review | review_comment | check_run
    installation_id: int
    repo: str
    repo_id: int
    pr: int | None
    user: str
    body: str = ""
    comment_id: int | None = None
    in_reply_to: int | None = None
    pr_author: str | None = None
    is_pr: bool = True
    bot: bool = False
    check_run: dict = field(default_factory=dict)
    action: str = ""
    requested_action: str | None = None


def extract_trigger(event: str, p: dict) -> Trigger | None:
    """The command-bearing part of a webhook payload, or None for anything that can't carry a command."""
    action = p.get("action", "")
    inst = int((p.get("installation") or {}).get("id") or 0)
    repo = (p.get("repository") or {}).get("full_name", "")
    repo_id = int((p.get("repository") or {}).get("id") or 0)
    sender = p.get("sender") or {}
    if event == "issue_comment" and action == "created":
        c, issue = p.get("comment") or {}, p.get("issue") or {}
        return Trigger(event, "issue_comment", inst, repo, repo_id, issue.get("number"), (c.get("user") or {}).get(
            "login", ""), c.get("body") or "", c.get("id"), None, (issue.get("user") or {}).get("login"),
            is_pr=bool(issue.get("pull_request")), bot=is_bot(c.get("user")), action=action)
    if event == "pull_request_review" and action == "submitted":
        r, pr = p.get("review") or {}, p.get("pull_request") or {}
        return Trigger(event, "review", inst, repo, repo_id, pr.get("number"), (r.get("user") or {}).get("login", ""),
                       r.get("body") or "", None, None, (pr.get("user") or {}).get("login"),
                       bot=is_bot(r.get("user")), action=action)
    if event == "pull_request_review_comment" and action == "created":
        c, pr = p.get("comment") or {}, p.get("pull_request") or {}
        return Trigger(event, "review_comment", inst, repo, repo_id, pr.get("number"),
                       (c.get("user") or {}).get("login", ""), c.get("body") or "", c.get("id"),
                       c.get("in_reply_to_id"), (pr.get("user") or {}).get("login"), bot=is_bot(c.get("user")),
                       action=action)
    if event == "check_run" and action in ("rerequested", "requested_action"):
        cr = p.get("check_run") or {}
        prs = cr.get("pull_requests") or []
        return Trigger(event, "check_run", inst, repo, repo_id, prs[0]["number"] if prs else None,
                       sender.get("login", ""), "", None, None, None, bot=is_bot(sender), check_run=cr,
                       action=action, requested_action=(p.get("requested_action") or {}).get("identifier"))
    return None


def reply(gh, t: Trigger, body: str) -> dict | None:
    """Reply where the command was typed: in the thread for review-comment commands, else on the Conversation."""
    if t.pr is None:
        return None
    if t.kind == "review_comment" and t.comment_id:
        return gh.reply_review_comment(t.repo, t.pr, t.in_reply_to or t.comment_id, body)
    return gh.create_issue_comment(t.repo, t.pr, body)


def sqs_messages(event: dict) -> list[tuple[str, dict]]:
    out = []
    for rec in event.get("Records") or []:
        out.append((rec.get("messageId", ""), json.loads(rec["body"])))
    return out


def execution_arn(state_machine_arn: str, run_id: str) -> str:
    return state_machine_arn.replace(":stateMachine:", ":execution:") + f":{run_id}"


# ---------- git (Fetch and Events: outside the VPC; objects only, never parsed) ----------

_HEADER_ARG = re.compile(r"extraheader=.*", re.I)


def _git_env(home: str) -> dict:
    return {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": home, "GIT_TERMINAL_PROMPT": "0",
            "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_ASKPASS": "/bin/false"}


def git(git_dir: str | Path, *args: str, token: str | None = None, url_prefix: str = "https://github.com/",
        check: bool = True) -> subprocess.CompletedProcess:
    """Run git in `git_dir`. A token goes only into this command's `http.<prefix>.extraheader` (never the URL,
    never config); error messages show `[auth header]` in its place."""
    cmd = ["git", "-c", "core.hooksPath=/dev/null", "-c", "protocol.version=2"]
    if token:
        basic = base64.b64encode(f"x-access-token:{token}".encode()).decode()
        cmd += ["-c", f"http.{url_prefix}.extraheader=AUTHORIZATION: basic {basic}"]
    cmd += list(args)
    proc = subprocess.run(cmd, cwd=str(git_dir), capture_output=True, env=_git_env(str(git_dir)))
    if check and proc.returncode != 0:
        shown = " ".join("[auth header]" if "extraheader" in a.lower() else a for a in args)
        err = proc.stderr.decode("utf-8", "replace").strip()
        if token:
            err = err.replace(token, "[redacted]")
        raise ReviewError(f"git {shown} failed: {_HEADER_ARG.sub('[auth header]', err)[:400]}")
    return proc


def has_commit(git_dir: str | Path, sha: str) -> bool:
    return git(git_dir, "cat-file", "-e", f"{sha}^{{commit}}", check=False).returncode == 0


def fetch_objects(dest: str | Path, remote: str, shas: list[str], refspecs: list[str] | None = None,
                  token: str | None = None, url_prefix: str = "https://github.com/") -> Path:
    """`git init --bare` in `dest` and fetch `shas` (depth 1: just their trees) plus `refspecs`."""
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    git(dest, "init", "--bare", "-q")
    wants = [s for s in dict.fromkeys(shas) if s]
    proc = git(dest, "fetch", "--no-tags", "--quiet", "--depth=1", remote, *wants, *(refspecs or []),
               token=token, url_prefix=url_prefix, check=False)
    if proc.returncode != 0:
        # One missing SHA fails the whole fetch: fetch them one at a time so the caller can tell which is gone.
        for ref in [*(refspecs or []), *wants]:
            git(dest, "fetch", "--no-tags", "--quiet", "--depth=1", remote, ref, token=token, url_prefix=url_prefix,
                check=False)
    for i, sha in enumerate(wants):
        if has_commit(dest, sha):
            git(dest, "update-ref", f"refs/bwr/c{i}", sha)
    return dest


def url_prefix_of(clone_url: str) -> str:
    m = re.match(r"(https://[^/]+/)", clone_url or "")
    return m.group(1) if m else "https://github.com/"
