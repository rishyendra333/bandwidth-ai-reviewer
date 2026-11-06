"""Blast-radius analysis shapes: impacts, contract changes and the analysis's own findings."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

from pydantic import BaseModel, Field

from bwr.code.symbols import CallerNode, SymbolChange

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
class Impact:
    symbol: SymbolChange
    direct: list[CallerNode] = field(default_factory=list)
    stale: list[CallerNode] = field(default_factory=list)      # refs still using a removed/renamed/moved name
    indirect: list[CallerNode] = field(default_factory=list)
    tests: list[CallerNode] = field(default_factory=list)
    entry_points: list[CallerNode] = field(default_factory=list)
    text_hits: list[tuple[str, int, str]] = field(default_factory=list)   # (file, line, text)
    hub: bool = False
    hub_count: int = 0
    notes: list[str] = field(default_factory=list)

    @property
    def not_updated(self) -> list[CallerNode]:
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
