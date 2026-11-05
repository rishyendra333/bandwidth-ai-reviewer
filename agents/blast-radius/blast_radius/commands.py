"""Parse `@bandwidth-reviewer ...` comments."""

from __future__ import annotations

from dataclasses import dataclass, field

TRIGGER = "@bandwidth-reviewer"
REVIEWERS = {"blast-radius"}


@dataclass
class Command:
    action: str                 # review | help | none
    reviewers: list[str] = field(default_factory=list)
    rerun: bool = False
    unknown: list[str] = field(default_factory=list)


def parse(body: str, trigger: str = TRIGGER) -> Command:
    line = next((ln.strip() for ln in (body or "").splitlines() if ln.strip()), "")
    tokens = line.split()
    if not tokens or tokens[0].lower() != trigger.lower():
        return Command("none")
    rest = [t for t in tokens[1:]]
    action = rest.pop(0).lower() if rest and not rest[0].startswith("-") else "review"
    if action in REVIEWERS:
        rest.insert(0, action)
        action = "review"
    if action not in ("review", "help"):
        return Command("review", unknown=[action])
    cmd = Command(action)
    for t in rest:
        if t in ("--rerun", "--full"):
            cmd.rerun = True
        elif t.lower() in REVIEWERS:
            cmd.reviewers.append(t.lower())
        elif not t.startswith("-"):
            cmd.unknown.append(t)
    return cmd
