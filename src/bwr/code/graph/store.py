"""The code graph: one SQLite database per commit."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from ..symbols import Ref, Sym

SCHEMA_VERSION = "1"

SCHEMA = """
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE files (path TEXT PRIMARY KEY, language TEXT, parsed INTEGER, error TEXT);
CREATE TABLE file_imports (path TEXT, line TEXT);
CREATE TABLE symbols (
  id TEXT PRIMARY KEY, name TEXT NOT NULL, qualname TEXT NOT NULL, kind TEXT NOT NULL,
  file TEXT NOT NULL, lang TEXT, start_line INTEGER, end_line INTEGER, header_start_line INTEGER,
  header_hash TEXT, body_hash TEXT, header_text TEXT, exported INTEGER, is_test INTEGER,
  is_entry INTEGER, params TEXT, in_degree INTEGER DEFAULT 0
);
CREATE TABLE refs (
  id INTEGER PRIMARY KEY, src TEXT, name TEXT NOT NULL, kind TEXT NOT NULL, file TEXT NOT NULL,
  line INTEGER, col INTEGER, receiver TEXT, args TEXT, resolved INTEGER DEFAULT 0
);
CREATE TABLE edges (
  src TEXT, dst TEXT, kind TEXT, file TEXT, line INTEGER, confidence REAL, rank INTEGER, ref_id INTEGER
);
CREATE TABLE contract_keys (key TEXT, file TEXT, line INTEGER, role TEXT);
CREATE INDEX edges_dst ON edges(dst);
CREATE INDEX edges_src ON edges(src);
CREATE INDEX refs_name ON refs(name);
CREATE INDEX refs_file ON refs(file);
CREATE INDEX symbols_name ON symbols(name);
CREATE INDEX symbols_file ON symbols(file);
"""


class Graph:
    def __init__(self, path: str | Path = ":memory:", create: bool = True):
        self.path = str(path)
        if create and self.path != ":memory:" and Path(self.path).exists():
            Path(self.path).unlink()
        self.db = sqlite3.connect(self.path, check_same_thread=False)  # shared read-only across agent threads
        self.db.row_factory = sqlite3.Row
        if create:
            self.db.executescript(SCHEMA)

    # ---------- writes ----------

    def set_meta(self, **kv: str) -> None:
        self.db.executemany("INSERT OR REPLACE INTO meta VALUES (?, ?)", [(k, str(v)) for k, v in kv.items()])

    def add_file(self, path: str, lang: str | None, parsed: bool, error: str | None, imports: list[str]) -> None:
        self.db.execute("INSERT OR REPLACE INTO files VALUES (?, ?, ?, ?)", (path, lang, int(parsed), error))
        self.db.executemany("INSERT INTO file_imports VALUES (?, ?)", [(path, ln) for ln in imports])

    def add_symbols(self, syms: list[Sym]) -> None:
        self.db.executemany(
            "INSERT OR REPLACE INTO symbols VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,0)",
            [(s.id, s.name, s.qualname, s.kind, s.file, s.lang, s.start_line, s.end_line, s.header_start_line,
              s.header_hash, s.body_hash, s.header_text, int(s.exported), int(s.is_test), int(s.is_entry),
              json.dumps(s.params) if s.params else None) for s in syms],
        )

    def add_refs(self, refs: list[Ref]) -> None:
        self.db.executemany(
            "INSERT INTO refs (src, name, kind, file, line, col, receiver, args) VALUES (?,?,?,?,?,?,?,?)",
            [(r.src, r.name, r.kind, r.file, r.line, r.col, r.receiver, json.dumps(r.args) if r.args else None)
             for r in refs],
        )

    def commit(self) -> None:
        self.db.commit()

    # ---------- reads ----------

    def meta(self, key: str) -> str | None:
        row = self.db.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return row[0] if row else None

    def symbol(self, sym_id: str) -> sqlite3.Row | None:
        return self.db.execute("SELECT * FROM symbols WHERE id = ?", (sym_id,)).fetchone()

    def symbols_by_name(self, name: str) -> list[sqlite3.Row]:
        return self.db.execute("SELECT * FROM symbols WHERE name = ? AND kind != 'module'", (name,)).fetchall()

    def symbols_in_file(self, path: str) -> list[sqlite3.Row]:
        return self.db.execute("SELECT * FROM symbols WHERE file = ? ORDER BY start_line", (path,)).fetchall()

    def find(self, name_or_id: str) -> list[sqlite3.Row]:
        row = self.symbol(name_or_id)
        if row:
            return [row]
        rows = self.db.execute(
            "SELECT * FROM symbols WHERE (qualname = ? OR name = ?) AND kind != 'module' ORDER BY file",
            (name_or_id, name_or_id),
        ).fetchall()
        return rows

    def callers_of(self, sym_id: str) -> list[sqlite3.Row]:
        return self.db.execute(
            "SELECT e.*, s.qualname, s.is_test, s.is_entry, s.in_degree FROM edges e "
            "JOIN symbols s ON s.id = e.src WHERE e.dst = ? ORDER BY e.confidence DESC, e.file, e.line",
            (sym_id,),
        ).fetchall()

    def callees_of(self, sym_id: str) -> list[sqlite3.Row]:
        return self.db.execute(
            "SELECT e.*, s.qualname, s.file AS dst_file FROM edges e JOIN symbols s ON s.id = e.dst "
            "WHERE e.src = ? ORDER BY e.line",
            (sym_id,),
        ).fetchall()

    def refs_by_name(self, name: str) -> list[sqlite3.Row]:
        return self.db.execute("SELECT * FROM refs WHERE name = ? ORDER BY file, line", (name,)).fetchall()

    def edges_for_ref(self, ref_id: int) -> list[sqlite3.Row]:
        return self.db.execute("SELECT * FROM edges WHERE ref_id = ?", (ref_id,)).fetchall()

    def imports_of(self, path: str) -> list[str]:
        return [r[0] for r in self.db.execute("SELECT line FROM file_imports WHERE path = ?", (path,))]

    def files(self) -> list[sqlite3.Row]:
        return self.db.execute("SELECT * FROM files ORDER BY path").fetchall()

    def counts(self) -> dict[str, int]:
        q = lambda sql: self.db.execute(sql).fetchone()[0]  # noqa: E731
        return {
            "files": q("SELECT COUNT(*) FROM files"),
            "symbols": q("SELECT COUNT(*) FROM symbols WHERE kind != 'module'"),
            "refs": q("SELECT COUNT(*) FROM refs"),
            "edges": q("SELECT COUNT(*) FROM edges"),
            "unresolved_refs": q("SELECT COUNT(*) FROM refs WHERE resolved = 0"),
        }
