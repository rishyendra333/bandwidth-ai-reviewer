"""Shared data shapes. Findings follow the parent spec's Finding schema."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

from pydantic import BaseModel, Field

ChangeClass = Literal["removed", "renamed", "moved", "signature", "behavior", "export", "added", "contract"]
Severity = Literal["critical", "high", "medium", "low", "info"]


class Finding(BaseModel):
    reviewer: str = "blast-radius"
    rule_id: str
    file: str
    line: int
    end_line: int | None = None
    severity: Severity
    confidence: float = Field(ge=0, le=1)
    title: str
    body: str
    suggestion: str | None = None
    evidence: list[str] = []


class BlastRadiusFinding(Finding):
    change: Literal["removed", "renamed", "moved", "signature", "behavior", "export", "contract"]
    affected: list[str] = []          # "app/bulk_send.py:22 estimate_cost"
    ci_catchable: bool = False
    contract_key: str | None = None
    symbol: str | None = None         # qualified name of the changed symbol
    source: Literal["rule", "model"] = "model"
    finding_id: str | None = None     # "BR-3", assigned by the aggregator

    def fingerprint(self) -> str:
        callers = ",".join(sorted(a.split(" ")[-1] for a in self.affected))
        return f"{self.rule_id}|{self.symbol or self.file}|{callers}"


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
class ChangedSymbol:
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
class ImpactNode:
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


@dataclass
class Impact:
    symbol: ChangedSymbol
    direct: list[ImpactNode] = field(default_factory=list)
    stale: list[ImpactNode] = field(default_factory=list)      # refs still using a removed/renamed/moved name
    indirect: list[ImpactNode] = field(default_factory=list)
    tests: list[ImpactNode] = field(default_factory=list)
    entry_points: list[ImpactNode] = field(default_factory=list)
    text_hits: list[tuple[str, int, str]] = field(default_factory=list)   # (file, line, text)
    hub: bool = False
    hub_count: int = 0
    notes: list[str] = field(default_factory=list)

    @property
    def not_updated(self) -> list[ImpactNode]:
        seen, out = set(), []
        for n in self.stale + self.direct:
            if not n.touched and not n.is_test and (n.file, n.line) not in seen:
                seen.add((n.file, n.line))
                out.append(n)
        return out


@dataclass
class ContractChange:
    file: str
    key: str               # "openapi/messaging.yaml#POST /v1/bulk/response.segments"
    kind: str              # operation | field
    path: str              # "/v1/bulk"
    method: str
    field: str | None
    uses: list[tuple[str, int, str]] = field(default_factory=list)
    anchor_line: int | None = None
