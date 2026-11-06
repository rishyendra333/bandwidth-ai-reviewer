"""What the code graph knows about definitions, references and changed symbols.

Shared by every agent through the run bundle (`Bundle.graph()`) and the SDK tools.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass
class Sym:
    """One definition found by the indexer."""

    id: str
    name: str
    qualname: str
    kind: str
    file: str
    lang: str
    start_line: int
    end_line: int
    header_start_line: int
    header_hash: str
    body_hash: str
    header_text: str
    body_text: str
    exported: bool
    is_test: bool = False
    is_entry: bool = False
    params: dict | None = None       # parameter adapter output, when one exists for the language
    in_degree: int = 0


@dataclass
class Ref:
    """One reference site found by the indexer."""

    src: str                 # enclosing symbol id, or the file's <module> id
    name: str
    kind: str                # call | class | type | inherit | import | text
    file: str
    line: int
    col: int
    receiver: str | None = None   # "obj" in obj.method()
    args: dict | None = None      # call-site argument shape from a parameter adapter


@dataclass
class SymbolChange:
    qualname: str
    name: str
    kind: str
    file: str                       # head path (base path for removed symbols)
    old_file: str | None
    lang: str
    classes: set[str]
    head_id: str | None             # graph id in the head graph, when the symbol still exists
    old_name: str | None = None     # for renames
    head_line: int | None = None
    base_line: int | None = None
    old_header: str = ""
    new_header: str = ""
    body_diff: str = ""
    anchor_line: int | None = None  # a commentable line in the diff for findings about this symbol
    new_params: dict | None = None
    old_params: dict | None = None

    @property
    def label(self) -> str:
        return f"{self.qualname} ({self.file})"


@dataclass
class CallerNode:
    id: str
    qualname: str
    file: str
    line: int              # call site line in `file`
    hop: int
    via: str               # qualname of the node it calls on the path back to the changed symbol
    confidence: float
    is_test: bool
    is_entry: bool
    touched: bool = False  # the call site is on a line this PR added or changed
