"""Command parsing (spec 3.2). A command is read from the FIRST line of a Conversation comment, a review body or
an inline review-thread reply, and must start with the trigger handle (`BWR_TRIGGER`, default
`@bandwidth-reviewer`).

    review [agents…] [--full]     review all [--full]     cancel     status     learn     help
    dismiss wrong [reason]        dismiss wontfix [reason]

Agent names and aliases resolve through the registry (anything with `resolve(name)` / `suggest(name)`). A mention
that is close to the handle (edit distance ≤ 2, e.g. `@bandwidth-review`, `@bandwidthreviewer`) is a near miss: it
gets one reply with the right handle.
"""

from __future__ import annotations

import difflib
import os
import re
from dataclasses import dataclass, field
from typing import Protocol

DEFAULT_TRIGGER = "@bandwidth-reviewer"
COMMANDS = ("review", "cancel", "status", "learn", "help", "dismiss")
DISMISS_KINDS = {"wrong": "wrong", "wontfix": "wontfix", "wont-fix": "wontfix", "won't-fix": "wontfix",
                 "won’t-fix": "wontfix", "wont_fix": "wontfix", "won'tfix": "wontfix"}
MENTION = re.compile(r"@[A-Za-z0-9][A-Za-z0-9_-]*(?:\[bot\])?")


class Resolver(Protocol):
    def resolve(self, name: str) -> str | None: ...
    def suggest(self, name: str) -> str | None: ...


@dataclass
class Command:
    kind: str                                   # review | cancel | status | learn | help | dismiss | near_miss | invalid
    agents: list[str] = field(default_factory=list)                 # canonical names (review)
    unknown: dict[str, str | None] = field(default_factory=dict)    # typed name → suggestion
    run_all: bool = False
    full: bool = False
    dismiss: str | None = None                  # wrong | wontfix
    reason: str = ""
    handle: str = ""                            # the handle that was typed (near_miss)
    error: str = ""                             # invalid: what to tell the user
    line: str = ""                              # the first line, as typed

    @property
    def is_command(self) -> bool:
        return self.kind not in ("near_miss", "invalid")


def trigger_handle(trigger: str | None = None) -> str:
    t = (trigger or os.environ.get("BWR_TRIGGER") or DEFAULT_TRIGGER).strip()
    return t if t.startswith("@") else "@" + t


def first_line(body: str | None) -> str:
    for raw in (body or "").splitlines():
        if raw.strip():
            return raw.strip()
    return ""


def edit_distance(a: str, b: str, limit: int = 3) -> int:
    """Levenshtein distance, cut off at `limit` (returns `limit` when it's at least that)."""
    if abs(len(a) - len(b)) >= limit:
        return limit
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        if min(cur) >= limit:
            return limit
        prev = cur
    return min(prev[-1], limit)


def is_near_miss(mention: str, handle: str) -> bool:
    m, h = mention.lower().removesuffix("[bot]"), handle.lower()
    if m == h:
        return False
    # `@bandwidth-reviewer-dev` vs `@bandwidth-reviewer`: another environment's real handle, not a typo.
    if m.startswith(h + "-"):
        return False
    return edit_distance(m, h) <= 2


def parse_command(body: str | None, trigger: str | None = None, registry: Resolver | None = None) -> Command | None:
    """The command in `body`'s first line, a near miss, or None (not addressed to the bot)."""
    handle = trigger_handle(trigger)
    line = first_line(body)
    if not line:
        return None
    tokens = line.split()
    head = tokens[0].rstrip(":,.")
    if head.lower().removesuffix("[bot]") != handle.lower():
        for m in MENTION.findall(line):
            if is_near_miss(m, handle):
                return Command(kind="near_miss", handle=m, line=line)
        return None
    words = tokens[1:]
    if not words:
        return Command(kind="help", line=line)
    verb = words[0].lower().rstrip(":,.")
    rest = words[1:]
    if verb == "review":
        return _review(rest, registry, line)
    if verb in ("cancel", "status", "learn", "help"):
        return Command(kind=verb, line=line)
    if verb == "dismiss":
        kind = DISMISS_KINDS.get(rest[0].lower().rstrip(":,.")) if rest else None
        if kind is None:
            return Command(kind="invalid", line=line,
                           error=f"`dismiss` needs a reason type: `{handle} dismiss wrong` (a false positive) or "
                                 f"`{handle} dismiss wontfix` (correct, but accepted).")
        return Command(kind="dismiss", dismiss=kind, reason=" ".join(rest[1:]).strip(), line=line)
    m = difflib.get_close_matches(verb, COMMANDS, n=1, cutoff=0.6)
    hint = f" Did you mean `{handle} {m[0]}`?" if m else ""
    return Command(kind="invalid", line=line,
                   error=f"I don't know the command `{_safe(verb)}`.{hint} `{handle} help` lists the commands.")


def _safe(s: str) -> str:
    return s.replace("`", "'")[:40]


def _review(words: list[str], registry: Resolver | None, line: str) -> Command:
    cmd = Command(kind="review", line=line)
    for w in words:
        lw = w.lower().strip(",")
        if not lw:
            continue
        if lw in ("--full", "full", "-f"):
            cmd.full = True
        elif lw == "all":
            cmd.run_all = True
        elif lw.startswith("-"):
            cmd.unknown[_safe(w)] = "--full" if edit_distance(lw, "--full") <= 2 else None
        else:
            for part in (p for p in lw.split(",") if p):
                if registry is None:
                    if part not in cmd.agents:
                        cmd.agents.append(part)
                    continue
                r = registry.resolve(part)
                if r is None:
                    cmd.unknown[_safe(part)] = registry.suggest(part)
                elif r not in cmd.agents:
                    cmd.agents.append(r)
    if cmd.run_all:
        cmd.agents = []
    return cmd


def mentions_bot(body: str | None, trigger: str | None = None) -> bool:
    """True when the first line is a command or a near-miss mention (what Ingress keeps)."""
    return parse_command(body, trigger) is not None
