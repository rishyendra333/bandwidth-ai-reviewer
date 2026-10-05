"""Reviewer configuration, read from .github/bandwidth-reviewer.yml on the default branch."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

DEFAULT_MODEL = "openai.gpt-oss-120b-1:0"
DEFAULT_BUDGETS = {DEFAULT_MODEL: 120_000}
CLAUDE_BUDGET = 60_000

DEFAULT_TEST_GLOBS = [
    "**/test_*.py", "**/*_test.py", "**/tests/**", "**/__tests__/**",
    "**/*.test.ts", "**/*.test.js", "**/*.spec.ts", "**/*_test.go", "**/*Test.java", "**/*Test.kt",
]
DEFAULT_IGNORE = [
    ".github/**", "**/node_modules/**", "**/vendor/**", "**/dist/**", "**/build/**", "**/generated/**",
    "**/*.min.js", "**/*.lock", "**/package-lock.json", "**/yarn.lock", "**/pnpm-lock.yaml",
    "**/go.sum", "**/poetry.lock", "**/uv.lock",
]
DEFAULT_CONTRACTS = [
    "**/openapi*.y*ml", "**/openapi/**/*.y*ml", "**/swagger*.y*ml", "**/*.proto",
    "**/schema.graphql", "**/migrations/**",
]


class Checks(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)
    arity_mismatch: Literal["on", "off"] = Field("on", alias="arity-mismatch")
    removed_still_used: Literal["on", "off"] = Field("on", alias="removed-still-used")
    contract_field_removed: Literal["on", "off"] = Field("on", alias="contract-field-removed")

    @field_validator("*", mode="before")
    @classmethod
    def _yaml_bools(cls, v):
        # YAML reads bare on/off as booleans
        return {True: "on", False: "off"}.get(v, v) if isinstance(v, bool) else v

    def enabled(self, rule: str) -> bool:
        return getattr(self, rule.replace("-", "_")) == "on"


class BlastRadiusConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    min_confidence: float = Field(0.75, ge=0, le=1)
    max_behavior_depth: int = Field(3, ge=1, le=3)
    hub_threshold: int = Field(20, ge=1)
    max_packet_nodes: int = Field(40, ge=1)
    max_turns: int = Field(10, ge=1, le=30)
    entry_points: list[str] = []
    contract_globs: list[str] = DEFAULT_CONTRACTS
    checks: Checks = Checks()


class Reviewers(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)
    blast_radius: BlastRadiusConfig = Field(BlastRadiusConfig(), alias="blast-radius")


class Config(BaseModel):
    model_config = ConfigDict(extra="forbid")
    model: str = DEFAULT_MODEL
    budgets: dict[str, int] = {}
    reviewers: Reviewers = Reviewers()
    test_globs: list[str] = DEFAULT_TEST_GLOBS
    ignore_paths: list[str] = []
    max_comments: int = Field(8, ge=0)

    @property
    def br(self) -> BlastRadiusConfig:
        return self.reviewers.blast_radius

    @property
    def model_enabled(self) -> bool:
        return self.model.lower() != "none"

    def budget_for(self, model_id: str) -> int:
        if model_id in self.budgets:
            return self.budgets[model_id]
        if "anthropic" in model_id or "claude" in model_id:
            return CLAUDE_BUDGET
        return DEFAULT_BUDGETS.get(model_id, 120_000)

    @property
    def all_ignores(self) -> list[str]:
        return DEFAULT_IGNORE + self.ignore_paths


class ConfigError(Exception):
    """Invalid config file. The message names the key and line."""


def _line_of(text: str, key: str) -> int | None:
    for i, line in enumerate(text.splitlines(), 1):
        if line.strip().startswith(f"{key}:"):
            return i
    return None


def parse_config(text: str, source: str = ".github/bandwidth-reviewer.yml") -> Config:
    try:
        data = yaml.safe_load(text) or {}
    except yaml.YAMLError as e:
        mark = getattr(e, "problem_mark", None)
        where = f"{source}:{mark.line + 1}" if mark else source
        raise ConfigError(f"Config error at `{where}`: not valid YAML ({getattr(e, 'problem', e)})") from e
    if not isinstance(data, dict):
        raise ConfigError(f"Config error in `{source}`: the file must be a mapping of keys to values")
    try:
        return Config.model_validate(data)
    except ValidationError as e:
        err = e.errors()[0]
        key = str(err["loc"][-1]) if err["loc"] else "?"
        line = _line_of(text, key)
        where = f"{source}:{line}" if line else source
        raise ConfigError(f"Config error at `{where}`: `{'.'.join(map(str, err['loc']))}` {err['msg'].lower()}") from e


def load_config(text: str | None = None, path: str | Path | None = None) -> Config:
    if path is not None:
        p = Path(path)
        return parse_config(p.read_text(), str(p))
    if text is None:
        return Config()
    return parse_config(text)
