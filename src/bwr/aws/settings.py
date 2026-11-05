"""Environment for every handler (docs/pipeline-contract.md, "Environment variables")."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path


def _ids(raw: str | None) -> set[int]:
    out = set()
    for part in (raw or "").replace(" ", "").split(","):
        if part.isdigit():
            out.add(int(part))
    return out


@dataclass
class Settings:
    env: str = "dev"
    table: str = ""
    runs_bucket: str = ""
    knowledge_bucket: str = ""
    prompts_bucket: str = ""
    commands_queue_url: str = ""
    events_queue_url: str = ""
    state_machine_arn: str = ""
    webhook_secret_arn: str = ""
    app_id: str = ""
    app_key_id: str = ""
    token_broker_function: str = ""
    token_broker_alias: str = ""
    allowed_installations: set[int] = field(default_factory=set)
    trigger: str = "@bandwidth-reviewer"
    appconfig_application: str = ""
    appconfig_environment: str = ""
    appconfig_profile: str = ""
    agent_functions: dict[str, str] = field(default_factory=dict)
    agent_name: str = ""
    model_sonnet: str = ""
    model_haiku: str = ""
    agents_dir: str = ""
    github_api: str = "https://api.github.com"
    index_function: str = ""          # events → index (async)
    learner_function: str = ""        # dispatcher → learner (async, the `learn` command)
    purge_function: str = ""          # events → purge (async, uninstall)
    bot_login: str = "bandwidth-reviewer[bot]"
    tmp_dir: str = "/tmp"

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> Settings:
        e = os.environ if env is None else env
        try:
            functions = json.loads(e.get("BWR_AGENT_FUNCTIONS") or "{}")
        except json.JSONDecodeError:
            functions = {}
        default_agents = str(Path(__file__).resolve().parents[3] / "agents")
        return cls(
            env=e.get("BWR_ENV", "dev"),
            table=e.get("BWR_TABLE", ""),
            runs_bucket=e.get("BWR_RUNS_BUCKET", ""),
            knowledge_bucket=e.get("BWR_KNOWLEDGE_BUCKET", ""),
            prompts_bucket=e.get("BWR_PROMPTS_BUCKET", ""),
            commands_queue_url=e.get("BWR_COMMANDS_QUEUE_URL", ""),
            events_queue_url=e.get("BWR_EVENTS_QUEUE_URL", ""),
            state_machine_arn=e.get("BWR_STATE_MACHINE_ARN", ""),
            webhook_secret_arn=e.get("BWR_WEBHOOK_SECRET_ARN", ""),
            app_id=e.get("BWR_APP_ID", ""),
            app_key_id=e.get("BWR_APP_KEY_ID", ""),
            token_broker_function=e.get("BWR_TOKEN_BROKER_FUNCTION", ""),
            token_broker_alias=e.get("BWR_TOKEN_BROKER_ALIAS", ""),
            allowed_installations=_ids(e.get("BWR_ALLOWED_INSTALLATIONS")),
            trigger=e.get("BWR_TRIGGER") or "@bandwidth-reviewer",
            appconfig_application=e.get("BWR_APPCONFIG_APPLICATION", ""),
            appconfig_environment=e.get("BWR_APPCONFIG_ENVIRONMENT", ""),
            appconfig_profile=e.get("BWR_APPCONFIG_PROFILE", ""),
            agent_functions=functions if isinstance(functions, dict) else {},
            agent_name=e.get("AGENT_NAME", ""),
            model_sonnet=e.get("BWR_MODEL_SONNET", ""),
            model_haiku=e.get("BWR_MODEL_HAIKU", ""),
            agents_dir=e.get("BWR_AGENTS_DIR") or default_agents,
            github_api=e.get("BWR_GITHUB_API") or "https://api.github.com",
            index_function=e.get("BWR_INDEX_FUNCTION", ""),
            learner_function=e.get("BWR_LEARNER_FUNCTION", ""),
            purge_function=e.get("BWR_PURGE_FUNCTION", ""),
            bot_login=e.get("BWR_BOT_LOGIN") or "bandwidth-reviewer[bot]",
            tmp_dir=e.get("BWR_TMP_DIR") or "/tmp",
        )

    def installation_allowed(self, installation_id) -> bool:
        """Only allowlisted installations are served. An empty allowlist serves nobody."""
        try:
            return int(installation_id) in self.allowed_installations
        except (TypeError, ValueError):
            return False

    @property
    def html_base(self) -> str:
        api = self.github_api.rstrip("/")
        if api == "https://api.github.com":
            return "https://github.com"
        return api.removesuffix("/api/v3")
