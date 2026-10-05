"""Resolve references to definitions by name, ranked by how close the definition is.

tags.scm gives names, not bindings, so this is a ranking heuristic:
  1 same file, 2 a file the referencing file imports, 3 same directory, 4 anywhere.
Ties at the best rank split confidence 1/k. More than MAX_CANDIDATES ties (names like
`get`, `run`, `__init__`) write no edges; such refs are only reachable by text search.
"""

from __future__ import annotations

import re
from collections import defaultdict
from pathlib import PurePosixPath

from . import languages as L
from .store import Graph

MAX_CANDIDATES = 8
METHOD_CAP = 0.5
LOW_CONFIDENCE = 0.3
SELF_RECEIVERS = {"self", "this", "cls", "super()"}


def imports_file(import_lines: list[str], target_path: str) -> bool:
    for key in L.module_keys(target_path):
        pat = re.compile(r"(?<![\w.])" + re.escape(key) + r"(?![\w])")
        if any(pat.search(line) for line in import_lines):
            return True
    return False


def rank_candidate(ref_file: str, import_lines: list[str], cand_file: str) -> int:
    if cand_file == ref_file:
        return 1
    if imports_file(import_lines, cand_file):
        return 2
    if PurePosixPath(cand_file).parent == PurePosixPath(ref_file).parent:
        return 3
    return 4


def resolve(graph: Graph) -> None:
    db = graph.db
    by_name: dict[str, list] = defaultdict(list)
    for row in db.execute("SELECT id, name, file, kind, qualname FROM symbols WHERE kind != 'module'"):
        by_name[row["name"]].append(row)
    imports: dict[str, list[str]] = defaultdict(list)
    for path, line in db.execute("SELECT path, line FROM file_imports"):
        imports[path].append(line)

    edges, resolved = [], []
    for ref in db.execute("SELECT * FROM refs WHERE kind != 'text'").fetchall():
        cands = [c for c in by_name.get(ref["name"], []) if c["id"] != ref["src"] or ref["kind"] == "call"]
        if not cands:
            continue
        ranked = sorted(((rank_candidate(ref["file"], imports[ref["file"]], c["file"]), c) for c in cands),
                        key=lambda rc: (rc[0], rc[1]["id"]))
        best = ranked[0][0]
        top = [c for r, c in ranked if r == best]
        if len(top) > MAX_CANDIDATES:
            continue
        conf = 1.0 / len(top)
        receiver = (ref["receiver"] or "").strip()
        if receiver:
            receiver_ok = receiver in SELF_RECEIVERS and best == 1
            if not receiver_ok:
                last = receiver.split(".")[-1]
                receiver_ok = any(last == PurePosixPath(c["file"]).stem
                                  or (c["qualname"].count(".") and c["qualname"].split(".")[-2] == last)
                                  for c in top) and best <= 2
            if not receiver_ok:
                if best == 4:
                    continue  # obj.method() on an object of unknown type: don't guess across the repo
                if best == 3:
                    # same folder (e.g. a Go package): believable only if the name is unique in the repo
                    conf = METHOD_CAP if len(cands) == 1 else LOW_CONFIDENCE
                else:
                    conf = min(conf, METHOD_CAP)
        for c in top:
            edges.append((ref["src"], c["id"], ref["kind"], ref["file"], ref["line"], conf, best, ref["id"]))
        resolved.append((ref["id"],))
    db.executemany("INSERT INTO edges VALUES (?,?,?,?,?,?,?,?)", edges)
    db.executemany("UPDATE refs SET resolved = 1 WHERE id = ?", resolved)
    db.execute(
        "UPDATE symbols SET in_degree = (SELECT COUNT(DISTINCT e.src) FROM edges e WHERE e.dst = symbols.id)"
    )
    db.commit()
