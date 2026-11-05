"""The agent interface (spec 5.1). An agent is a folder: manifest.yaml, prompt.md, agent.py, rules/, tests/.

`agent.py` defines `class Agent(BaseAgent)`. The runner calls, in order:
    applies_to(ctx, bundle) -> Applicability      plain code; False lists the agent as "Not run" with the reason
    candidates(ctx, bundle) -> list[Candidate]     deterministic leads; no model
    run(ctx, bundle, cands, sdk) -> AgentResult    candidates → judge → verify → findings

Rules every agent follows:
- Read code only through `bundle` and `sdk.tools()`. No network, no subprocesses, no GitHub.
- Every finding uses the shared Finding schema and cites evidence that exists at the head commit.
- The model can't drop deterministic findings: it may only demote them (`sdk.demote`). `sdk.judge` enforces it.
- Model-only findings (no deterministic candidate) go through `sdk.verify_all`.
- Return findings at the confidence you believe; the findings pipeline applies the calibrated threshold.
"""

from __future__ import annotations

from pathlib import Path

from .bundle import Bundle
from .models import AgentManifest, AgentResult, Applicability, Candidate, ReviewContext
from .sdk import AgentSDK

SOURCE_LANGS = {"python", "typescript", "javascript", "tsx", "go", "java", "kotlin", "ruby", "rust", "csharp", "php",
                "c", "cpp", "scala", "swift"}
TEST_HINTS = ("test_", "_test.", ".test.", ".spec.", "/tests/", "/test/", "__tests__/", "tests/", "spec/")


def is_test_path(path: str) -> bool:
    p = "/" + path.lower()
    name = p.rsplit("/", 1)[-1]
    return any(h in p for h in ("/tests/", "/test/", "/__tests__/", "/spec/")) or name.startswith("test_") or any(
        h in name for h in ("_test.", ".test.", ".spec.", "_spec."))


def is_source_path(path: str, language: str | None) -> bool:
    if language in SOURCE_LANGS:
        return True
    return path.rsplit(".", 1)[-1].lower() in {"py", "ts", "tsx", "js", "jsx", "mjs", "cjs", "go", "java", "kt", "rb",
                                                "rs", "cs", "php", "scala", "swift", "c", "cc", "cpp", "h"}


class BaseAgent:
    manifest: AgentManifest
    folder: Path

    def __init__(self, manifest: AgentManifest, folder: Path):
        self.manifest = manifest
        self.folder = folder

    @property
    def name(self) -> str:
        return self.manifest.name

    def prompt(self, name: str = "prompt.md") -> str:
        path = self.folder / name
        return path.read_text() if path.exists() else ""

    def applies_to(self, ctx: ReviewContext, bundle: Bundle) -> Applicability:
        if any(is_source_path(p, d.language) for p, d in ctx.diff.items() if d.status != "removed"):
            return Applicability(applies=True)
        return Applicability(applies=False, reason="no source files changed")

    def candidates(self, ctx: ReviewContext, bundle: Bundle) -> list[Candidate]:
        return []

    def run(self, ctx: ReviewContext, bundle: Bundle, cands: list[Candidate], sdk: AgentSDK) -> AgentResult:
        raise NotImplementedError

    def result(self, sdk: AgentSDK, findings, status: str = "ok", detail: str = "") -> AgentResult:
        """Package findings with the SDK's dropped list, demotion count, notes and telemetry."""
        return AgentResult(agent=self.name, version=self.manifest.version, status=status, detail=detail,
                           findings=list(findings), dropped=list(sdk.dropped), demoted=sdk.demoted,
                           notes=list(dict.fromkeys(sdk.notes)), telemetry=sdk.telemetry)

    def changed_source_files(self, ctx: ReviewContext, include_tests: bool = False) -> list[str]:
        out = []
        for p, d in sorted(ctx.diff.items()):
            if d.status == "removed" or not is_source_path(p, d.language):
                continue
            if not include_tests and is_test_path(p):
                continue
            out.append(p)
        return out
