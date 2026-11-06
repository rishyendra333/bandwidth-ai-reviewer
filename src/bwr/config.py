"""`.github/bandwidth-reviewer.yml` (spec section 9).

Every key is optional. Unknown keys and bad values fall back to defaults; each problem is recorded with its line
and the closest valid key, and the review summary shows them. Thresholds can only raise an agent's calibrated
floor (enforced where the floor is applied, in the findings pipeline).
"""

from __future__ import annotations

import difflib
from typing import Any

import yaml

from .models import SEVERITY_RANK, AgentSettings, RepoConfig

CONFIG_PATH = ".github/bandwidth-reviewer.yml"
TOP_KEYS = {"version", "agents", "ignore_paths", "max_comments", "min_severity", "log_prompts", "model",
            "reviewers"}   # older files: `reviewers.<agent>` is read as `agents.<agent>`; `model` is ignored
AGENT_COMMON = {"enabled", "min_confidence"}


def _line_of(text: str, key: str) -> int | None:
    for i, raw in enumerate(text.splitlines(), 1):
        if raw.strip().startswith(f"{key}:"):
            return i
    return None


def _closest(key: str, options: set[str]) -> str:
    m = difflib.get_close_matches(key, sorted(options), n=1, cutoff=0.5)
    return f"; did you mean `{m[0]}`?" if m else ""


def parse_config(text: str | None, known_agents: set[str] | None = None, source: str = CONFIG_PATH) -> RepoConfig:
    known_agents = known_agents or set()
    if not text or not text.strip():
        return RepoConfig()
    problems: list[str] = []

    def problem(key: str, msg: str) -> None:
        ln = _line_of(text, key)
        problems.append(f"`{source}`{f' line {ln}' if ln else ''}: {msg}")

    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as e:
        mark = getattr(e, "problem_mark", None)
        where = f" line {mark.line + 1}" if mark else ""
        return RepoConfig(problems=[f"`{source}`{where}: not valid YAML, so defaults are used"])
    if data is None:
        return RepoConfig()
    if not isinstance(data, dict):
        return RepoConfig(problems=[f"`{source}`: expected a mapping at the top level, so defaults are used"])

    legacy = data.get("reviewers")
    if isinstance(legacy, dict):
        agents = data.get("agents") if isinstance(data.get("agents"), dict) else {}
        data = {k: v for k, v in data.items() if k != "reviewers"}
        data["agents"] = {**legacy, **agents}

    out: dict[str, Any] = {}
    for key, value in data.items():
        key = str(key)
        if key not in TOP_KEYS:
            problem(key, f"unknown key `{key}` ignored{_closest(key, TOP_KEYS)}")
            continue
        if key == "version":
            if value != 1:
                problem(key, f"`version: {value}` isn't supported; reading it as version 1")
        elif key == "ignore_paths":
            if isinstance(value, list) and all(isinstance(v, str) for v in value):
                out["ignore_paths"] = value
            else:
                problem(key, "`ignore_paths` must be a list of glob strings; ignored")
        elif key == "max_comments":
            if isinstance(value, int) and 0 <= value <= 50:
                out["max_comments"] = value
            else:
                problem(key, "`max_comments` must be a number from 0 to 50; using 10")
        elif key == "min_severity":
            if str(value).lower() in SEVERITY_RANK:
                out["min_severity"] = str(value).lower()
            else:
                problem(key, f"`min_severity` must be one of {', '.join(SEVERITY_RANK)}; using medium")
        elif key == "log_prompts":
            if isinstance(value, bool):
                out["log_prompts"] = value
            else:
                problem(key, "`log_prompts` must be true or false; using false")
        elif key == "agents":
            if not isinstance(value, dict):
                problem(key, "`agents` must be a mapping; ignored")
                continue
            agents: dict[str, AgentSettings] = {}
            for name, settings in value.items():
                name = str(name)
                if name == "default":
                    if isinstance(settings, list) and all(isinstance(s, str) for s in settings):
                        unknown = [s for s in settings if known_agents and s not in known_agents]
                        for s in unknown:
                            problem("default", f"unknown agent `{s}` in `agents.default`{_closest(s, known_agents)}")
                        out["default_agents"] = [s for s in settings if s not in unknown]
                    else:
                        problem("default", "`agents.default` must be a list of agent names; ignored")
                    continue
                if known_agents and name not in known_agents:
                    problem(name, f"unknown agent `{name}` ignored{_closest(name, known_agents)}")
                    continue
                if settings is None:
                    settings = {}
                if not isinstance(settings, dict):
                    problem(name, f"`agents.{name}` must be a mapping; ignored")
                    continue
                clean: dict[str, Any] = {}
                for k, v in settings.items():
                    if k == "enabled" and not isinstance(v, bool):
                        problem(k, f"`agents.{name}.enabled` must be true or false; ignored")
                    elif k == "min_confidence" and not (isinstance(v, (int, float)) and 0 <= v <= 1):
                        problem(k, f"`agents.{name}.min_confidence` must be between 0 and 1; ignored")
                    else:
                        clean[k] = v
                agents[name] = AgentSettings(**clean)
            out["agents"] = agents
    out["problems"] = problems
    return RepoConfig(**out)


def load_repo_config(bundle, known_agents: set[str], path: str | None = None) -> RepoConfig:
    """Config from `--config PATH`, else the file at the merge base (the default branch side of the PR).

    When the PR changes the config, its version is validated too and any problems are added (but not used)."""
    from pathlib import Path
    if path:
        return parse_config(Path(path).read_text(), known_agents, source=path)
    cfg = parse_config(bundle.read(CONFIG_PATH, side="base"), known_agents)
    if CONFIG_PATH in bundle.ctx.diff:
        pr_cfg = parse_config(bundle.read(CONFIG_PATH, side="head"), known_agents, source=f"{CONFIG_PATH} (this PR)")
        cfg.problems.extend(pr_cfg.problems or [])
        if not pr_cfg.problems:
            cfg.problems.append(f"`{CONFIG_PATH}` changed in this PR: the new version is valid and takes effect "
                                "after it merges.")
    return cfg
