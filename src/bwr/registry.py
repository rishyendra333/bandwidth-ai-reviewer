"""Agent registry and router (spec 5.2). No model decides routing.

Registry: `agents/*/manifest.yaml`, each with an `agent.py` defining `class Agent(BaseAgent)`.
Router order:
  1. the agents named in the command (`all` = every enabled agent)
  2. otherwise the default set (AppConfig; `all` by default), narrowed by the repo config's `agents.default`
  3. minus agents disabled in config or paused in AppConfig
  4. minus agents whose applies_to is false ("Not run", with the reason)
"""

from __future__ import annotations

import difflib
import importlib.util
import os
import sys
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from .agent import BaseAgent
from .models import AgentManifest, RepoConfig

AGENTS_DIR = Path(os.environ.get("BWR_AGENTS_DIR", Path(__file__).resolve().parents[2] / "agents"))
DEFAULT_SET = "all"   # every enabled agent whose applies_to passes; the live value is the AppConfig flag


class RegistryError(ValueError):
    pass


@dataclass
class Registry:
    agents: dict[str, BaseAgent] = field(default_factory=dict)
    aliases: dict[str, str] = field(default_factory=dict)

    @property
    def names(self) -> list[str]:
        return sorted(self.agents)   # every agent is equal: no agent ranks or runs ahead of another

    def resolve(self, name: str) -> str | None:
        n = name.strip().lower()
        return n if n in self.agents else self.aliases.get(n)

    def suggest(self, name: str) -> str | None:
        m = difflib.get_close_matches(name.lower(), list(self.agents) + list(self.aliases), n=1, cutoff=0.6)
        return self.resolve(m[0]) if m else None

    def manifest(self, name: str) -> AgentManifest:
        return self.agents[name].manifest


def load_manifest(path: Path) -> AgentManifest:
    try:
        data = yaml.safe_load(path.read_text())
    except yaml.YAMLError as e:
        raise RegistryError(f"{path}: not valid YAML: {e}") from e
    try:
        return AgentManifest.model_validate(data)
    except Exception as e:   # noqa: BLE001
        raise RegistryError(f"{path}: {e}") from e


def _load_module(folder: Path, name: str):
    mod_name = f"bwr_agent_{name.replace('-', '_')}"
    spec = importlib.util.spec_from_file_location(mod_name, folder / "agent.py",
                                                  submodule_search_locations=[str(folder)])
    if spec is None or spec.loader is None:
        raise RegistryError(f"{folder}/agent.py can't be imported")
    module = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = module
    spec.loader.exec_module(module)
    return module


def load_registry(agents_dir: str | Path | None = None, only: list[str] | None = None) -> Registry:
    root = Path(agents_dir or AGENTS_DIR)
    reg = Registry()
    for mpath in sorted(root.glob("*/manifest.yaml")):
        manifest = load_manifest(mpath)
        if only and manifest.name not in only:
            continue
        folder = mpath.parent
        if not (folder / "agent.py").exists():
            raise RegistryError(f"{folder}: manifest.yaml without agent.py")
        module = _load_module(folder, manifest.name)
        cls = getattr(module, "Agent", None)
        if cls is None or not issubclass(cls, BaseAgent):
            raise RegistryError(f"{folder}/agent.py must define `class Agent(BaseAgent)`")
        if manifest.name in reg.agents:
            raise RegistryError(f"two agents named `{manifest.name}`")
        reg.agents[manifest.name] = cls(manifest, folder)
        for alias in manifest.aliases:
            if alias in reg.aliases or alias in reg.agents:
                raise RegistryError(f"alias `{alias}` is used twice")
            reg.aliases[alias] = manifest.name
    if not reg.agents:
        raise RegistryError(f"no agents found in {root}")
    return reg


@dataclass
class Route:
    selected: list[str]
    not_run: dict[str, str] = field(default_factory=dict)      # agent → reason
    unknown: dict[str, str | None] = field(default_factory=dict)  # name typed → suggestion


def route(reg: Registry, requested: list[str] | None, config: RepoConfig, default_set: list[str] | str | None = None,
          paused: set[str] | None = None, run_all: bool = False) -> Route:
    """Pick agents before applies_to. Call `apply_applicability` once the context exists."""
    paused = paused or set()
    unknown: dict[str, str | None] = {}
    if run_all:
        chosen = list(reg.names)
    elif requested:
        chosen = []
        for name in requested:
            r = reg.resolve(name)
            if r is None:
                unknown[name] = reg.suggest(name)
            elif r not in chosen:
                chosen.append(r)
    else:
        ds = default_set or DEFAULT_SET
        base = list(reg.names) if ds == "all" else [a for a in ds if a in reg.agents]
        if config.default_agents is not None:
            base = [a for a in base if a in config.default_agents] or [
                a for a in config.default_agents if a in reg.agents]
        chosen = base
    out = Route(selected=[], unknown=unknown)
    for name in chosen:
        if not config.for_agent(name).enabled:
            out.not_run[name] = "disabled in this repo's config"
        elif name in paused:
            out.not_run[name] = "paused by the platform team"
        else:
            out.selected.append(name)
    out.selected.sort()
    return out


def apply_applicability(reg: Registry, rt: Route, ctx, bundle) -> Route:
    keep = []
    for name in rt.selected:
        try:
            a = reg.agents[name].applies_to(ctx, bundle)
        except Exception as e:   # noqa: BLE001
            rt.not_run[name] = f"couldn't decide whether it applies ({type(e).__name__})"
            continue
        if a.applies:
            keep.append(name)
        else:
            rt.not_run[name] = a.reason or "doesn't apply to this PR"
    rt.selected = keep
    return rt
