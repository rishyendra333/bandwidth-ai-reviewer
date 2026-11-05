"""Shared schemas (production spec, appendix A). Every agent, the findings pipeline, the renderer, the AWS
handlers and the eval contract use these. Change them in their own PR."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

Severity = Literal["critical", "high", "medium", "low"]
SEVERITY_RANK = {"critical": 4, "high": 3, "medium": 2, "low": 1}
Placement = Literal["inline", "summary"]
SCHEMA = "bwr.review/v1"

# Stage reasons recorded in `dropped` (spec section 8). The eval contract lists the same names.
DROP_REASONS = ("schema_invalid", "unverified_evidence", "ignored", "below_threshold", "suppressed", "merged",
                "moved_to_summary", "capped", "payload_rejected", "demoted", "rejected_by_verify",
                "rejected_by_judge")


class Finding(BaseModel):
    """One issue. Also the `findings[]` entries of bwr.review/v1."""

    model_config = ConfigDict(extra="ignore")

    id: str = ""                                  # "SEC-1", assigned by the aggregator
    agent: str
    rule: str                                     # "security/sql-interpolation", "conventions/C-07"
    severity: Severity
    confidence: float = Field(ge=0, le=1)
    file: str
    line: int = Field(ge=1)
    end_line: int | None = None
    symbol: str | None = None
    affected: list[str] = []                      # "app/bulk_send.py:31 send_bulk"
    title: str                                    # ≤ 100 characters; states the problem
    body: str                                     # markdown, ≤ ~120 visible words; the renderer adds structure
    example: str | None = None                    # an input and the wrong result; required for behavior findings
    suggestion: str | None = None                 # exact replacement for line..end_line; payload-linted
    possible_fix: str | None = None               # a short snippet when the fix isn't exact
    details: str | None = None                    # extra markdown shown collapsed (e.g. a generated test)
    evidence: list[str] = []                      # ["app/db.py:40"]; verified in stage 2
    quotes: list[str] = []                        # code the finding quotes; must appear at the head commit
    deterministic: bool = False                   # from a rule: the model may demote, never drop
    question: bool = False                        # phrased as a question (low-confidence or unprovable)
    kind: str | None = None                       # "behavior", "signature", ... (agent-specific)
    placement: Placement = "inline"
    fingerprint: str = ""
    agents: list[str] = []                        # set when findings from several agents were merged
    sections: list[dict[str, Any]] = []           # same line, different issues: one comment, a section each

    @field_validator("title")
    @classmethod
    def _title(cls, v: str) -> str:
        v = " ".join(v.split())
        return v if len(v) <= 100 else v[:99].rstrip() + "…"

    @property
    def rank(self) -> int:
        return SEVERITY_RANK[self.severity]


class Hunk(BaseModel):
    source_start: int
    source_len: int
    target_start: int
    target_len: int
    lines: list[int] = []                         # RIGHT-side line numbers in this hunk (added + context)


class FileDiff(BaseModel):
    path: str
    old_path: str | None = None
    status: Literal["added", "modified", "removed", "renamed"] = "modified"
    patch: str = ""
    hunks: list[Hunk] = []
    added: list[int] = []                         # RIGHT-side lines added or changed
    valid: list[int] = []                         # commentable RIGHT-side lines (added + context)
    has_patch: bool = True                        # False: GitHub showed no patch (large or binary): summary-only
    language: str | None = None
    binary: bool = False

    def hunk_of(self, line: int) -> Hunk | None:
        return next((h for h in self.hunks if line in h.lines), None)


class ChangedSymbol(BaseModel):
    name: str
    qualname: str
    kind: str                                     # function | method | class | ...
    file: str
    language: str | None = None
    changes: list[str] = []                       # signature | behavior | removed | renamed | moved | added | contract
    start_line: int | None = None                 # head side
    end_line: int | None = None
    old_text: str = ""
    new_text: str = ""


class Limits(BaseModel):
    skipped_files: list[str] = []                 # over the file cap, or excluded
    summary_only_files: list[str] = []            # no patch from GitHub
    text_only_languages: list[str] = []           # no code index for these
    notes: list[str] = []


class AgentSettings(BaseModel):
    model_config = ConfigDict(extra="allow")
    enabled: bool = True
    min_confidence: float | None = None


class RepoConfig(BaseModel):
    """`.github/bandwidth-reviewer.yml` (spec section 9), after validation and fallbacks."""

    model_config = ConfigDict(extra="ignore")

    version: int = 1
    default_agents: list[str] | None = None       # agents.default
    agents: dict[str, AgentSettings] = {}
    ignore_paths: list[str] = []
    max_comments: int = 10
    min_severity: Severity = "medium"
    log_prompts: bool = False
    problems: list[str] = []                      # config problems, for the review summary

    def for_agent(self, name: str) -> AgentSettings:
        return self.agents.get(name) or AgentSettings()


class ReviewContext(BaseModel):
    """Everything an agent may know about the review. Written to the run bundle as context.json."""

    run_id: str
    repo: str                                     # "owner/name"
    pr: int | None = None
    base: str
    head: str
    merge_base: str
    title: str = ""
    body: str = ""
    author: str | None = None
    diff: dict[str, FileDiff] = {}                # keyed by head path (base path for removed files)
    changed_symbols: list[ChangedSymbol] = []
    config: RepoConfig = RepoConfig()
    agents: list[str] = []
    knowledge: dict[str, Any] = {}                # per-agent slices, keyed by agent name
    limits: Limits = Limits()
    html_url: str | None = None                   # https://github.com/<repo>, for permalinks

    def changed_files(self, include_removed: bool = False) -> list[str]:
        return sorted(p for p, d in self.diff.items() if include_removed or d.status != "removed")

    def is_added(self, path: str, line: int) -> bool:
        d = self.diff.get(path)
        return bool(d and line in d.added)

    def is_commentable(self, path: str, line: int) -> bool:
        d = self.diff.get(path)
        return bool(d and d.has_patch and line in d.valid)

    def permalink(self, path: str, line: int | None = None, end: int | None = None) -> str:
        base = self.html_url or f"https://github.com/{self.repo}"
        anchor = "" if line is None else f"#L{line}" + (f"-L{end}" if end and end != line else "")
        return f"{base}/blob/{self.head}/{path}{anchor}"


class Budgets(BaseModel):
    turns: int = 12
    input_tokens: int = 120_000
    output_tokens: int = 8_000
    seconds: int = 300


class AgentManifest(BaseModel):
    """agents/<name>/manifest.yaml (spec section 5.1). Validated in CI; drives Terraform and IAM."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(pattern=r"^[a-z][a-z0-9-]{1,30}$")
    version: str = Field(pattern=r"^\d+\.\d+\.\d+$")
    owner: str
    summary: str
    aliases: list[str] = []
    prefix: str = Field(pattern=r"^[A-Z]{2,4}$")  # finding ID prefix: "SEC" → SEC-1
    priority: int = 50                             # rank tiebreak; security first (lower = earlier)
    applies_to: dict[str, Any] = {}
    languages: list[str] = []
    models: dict[str, str] = {}                    # role → model alias (sonnet | haiku | <model id>)
    budgets: Budgets = Budgets()
    tools: list[str] = []
    knowledge: list[str] = []
    thresholds: dict[str, float] = {"min_confidence": 0.8}
    max_inline: int = 4
    summary_only_rules: list[str] = []             # rules posted to the summary only (e.g. until precision is proven)
    memory_mb: int = 1024
    timeout_s: int = 300

    @property
    def min_confidence(self) -> float:
        return float(self.thresholds.get("min_confidence", 0.8))


class Applicability(BaseModel):
    applies: bool
    reason: str = ""


class Candidate(BaseModel):
    """A deterministic lead an agent found without a model. May become a finding directly (skip_judge)."""

    model_config = ConfigDict(extra="allow")

    rule: str
    file: str
    line: int
    end_line: int | None = None
    symbol: str | None = None
    title: str
    detail: str = ""                               # what the code does, for the judge
    deterministic: bool = True
    skip_judge: bool = False                       # certain (verified secret format, removed-but-used, arity)
    severity: Severity = "medium"
    confidence: float = 0.9
    evidence: list[str] = []
    data: dict[str, Any] = {}


class Dropped(BaseModel):
    agent: str
    reason: str
    stage: str = ""
    detail: str = ""
    finding: dict[str, Any] = {}


class Telemetry(BaseModel):
    seconds: float = 0.0
    turns: int = 0
    tool_calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0
    model_calls: int = 0


class AgentResult(BaseModel):
    agent: str
    version: str
    status: Literal["ok", "partial", "skipped", "timeout", "error", "paused"] = "ok"
    detail: str = ""                               # why it was skipped, or what failed
    findings: list[Finding] = []
    dropped: list[Dropped] = []
    demoted: int = 0                               # deterministic candidates the model demoted
    notes: list[str] = []                          # shown in the summary ("model step didn't finish")
    telemetry: Telemetry = Telemetry()
