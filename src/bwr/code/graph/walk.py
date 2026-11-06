"""Breadth-first walk from a symbol to its callers, with hop and stop rules."""

from __future__ import annotations

from dataclasses import dataclass, field

from ..symbols import CallerNode
from .store import Graph

MIN_FOLLOW_CONFIDENCE = 0.3
HUB_SAMPLES = 3


@dataclass
class WalkResult:
    nodes: list[CallerNode] = field(default_factory=list)
    hub: bool = False
    hub_count: int = 0
    capped: int = 0
    hubs_passed: list[str] = field(default_factory=list)


def walk_callers(graph: Graph, start_id: str, max_depth: int, hub_threshold: int,
                 node_cap: int = 200) -> WalkResult:
    res = WalkResult()
    start = graph.symbol(start_id)
    if start is None:
        return res
    visited = {start_id}
    frontier = [(start_id, start["qualname"])]
    if start["in_degree"] > hub_threshold:
        res.hub, res.hub_count = True, start["in_degree"]
    for hop in range(1, max_depth + 1):
        nxt = []
        for node_id, node_q in frontier:
            rows = graph.callers_of(node_id)
            is_hub = len({r["src"] for r in rows}) > hub_threshold
            if is_hub:
                if node_id != start_id:
                    res.hubs_passed.append(node_q)
                rows = _sample(rows)
            for r in rows:
                if r["src"] in visited:
                    continue
                if len(res.nodes) >= node_cap:
                    res.capped += 1
                    continue
                visited.add(r["src"])
                n = CallerNode(
                    id=r["src"], qualname=r["qualname"], file=r["file"], line=r["line"], hop=hop,
                    via=node_q, confidence=r["confidence"], is_test=bool(r["is_test"]),
                    is_entry=bool(r["is_entry"]),
                )
                res.nodes.append(n)
                expandable = not (is_hub or n.is_test or n.is_entry or n.confidence < MIN_FOLLOW_CONFIDENCE)
                if expandable:
                    nxt.append((r["src"], r["qualname"]))
        frontier = nxt
    return res


def _sample(rows):
    seen, out = set(), []
    for r in sorted(rows, key=lambda r: (-r["confidence"], r["is_test"], r["file"], r["line"])):
        if r["src"] in seen:
            continue
        seen.add(r["src"])
        out.append(r)
        if len(out) == HUB_SAMPLES:
            break
    return out
