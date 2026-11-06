"""Blast-radius settings, from `agents.blast-radius` in the repo's `.github/bandwidth-reviewer.yml`.

Unknown keys are ignored (the platform's config parser reports them); invalid values fall back to defaults.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from bwr.code.defaults import DEFAULT_CONTRACTS, DEFAULT_TEST_GLOBS


class Checks(BaseModel):
    model_config = ConfigDict(extra="ignore", populate_by_name=True)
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


class Settings(BaseModel):
    model_config = ConfigDict(extra="ignore")
    max_behavior_depth: int = Field(3, ge=1, le=3)
    hub_threshold: int = Field(20, ge=1)
    max_packet_nodes: int = Field(40, ge=1)
    entry_points: list[str] = []
    contract_globs: list[str] = DEFAULT_CONTRACTS
    test_globs: list[str] = DEFAULT_TEST_GLOBS
    checks: Checks = Checks()


def settings(extra: dict | None) -> tuple[Settings, str | None]:
    """Settings from the agent's config block, plus a problem message when a value was rejected."""
    extra = dict(extra or {})
    added = extra.pop("contract_globs", None)
    try:
        s = Settings.model_validate(extra)
        problem = None
    except ValidationError as e:
        err = e.errors()[0]
        s, problem = Settings(), f"`agents.blast-radius.{'.'.join(map(str, err['loc']))}` {err['msg'].lower()}"
    if isinstance(added, list):
        s.contract_globs = list(DEFAULT_CONTRACTS) + [str(x) for x in added]
    return s, problem
