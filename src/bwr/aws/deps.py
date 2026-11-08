"""Everything a handler talks to, built lazily from the environment. Tests and `bwr.aws.local` replace it with
`set_deps(...)`, so the same handler code runs against moto, fakes, or real AWS and GitHub."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .settings import Settings

log = logging.getLogger("bwr")


def _boto3():
    import boto3
    return boto3


def s3_client(region: str | None = None):
    """S3 on the Region's own endpoint, so presigned URLs name `<bucket>.s3.<region>.amazonaws.com`.

    By default boto3 presigns against the legacy global `<bucket>.s3.amazonaws.com`. Inside the VPC that name is
    blocked by the DNS Firewall and, outside us-east-1, isn't served by the Region's S3 gateway endpoint, so agents
    couldn't download their bundle."""
    import os

    from botocore.config import Config
    region = region or os.environ.get("AWS_REGION") or os.environ.get("AWS_DEFAULT_REGION") or "us-east-1"
    return _boto3().client("s3", region_name=region, endpoint_url=f"https://s3.{region}.amazonaws.com",
                           config=Config(signature_version="s3v4", s3={"addressing_style": "virtual"}))


@dataclass
class Deps:
    settings: Settings
    _clients: dict[str, Any] = field(default_factory=dict)
    store_: Any = None
    github_factory: Callable[[int, int], Any] | None = None     # (installation_id, repository_id) → GitHub client
    flags_fn: Callable[[], dict] | None = None
    http_get: Callable[[str], bytes] | None = None              # presigned GET (agent)
    http_put: Callable[[str, bytes], None] | None = None        # presigned PUT (agent)
    git_remote: Callable[[dict], tuple[str, str | None]] | None = None   # (fetch input) → (remote URL, token)
    invoke_async: Callable[[str, dict], None] | None = None     # (function name, payload)
    signer: Any = None                                          # token broker's JWT signer
    http_session: Any = None                                    # token broker's requests session
    clients_mode: str = "auto"                                  # ClientFactory mode for agents
    secrets: list[str] | None = None                            # webhook secrets (ingress)
    token_fn: Callable[[int, int], str] | None = None           # (installation_id, repository_id) → token
    clock: Callable[[], float] = time.time
    metrics_fn: Callable[[list[dict]], None] | None = None      # custom metrics (tests inject a recorder)

    def metrics(self, data: list[dict]) -> None:
        """Publish custom metrics (bwr.aws.metrics). In Lambda: CloudWatch. Elsewhere, unless injected: nothing."""
        if self.metrics_fn is None:
            import os

            from .metrics import cloudwatch_publisher, null_publisher
            self.metrics_fn = (cloudwatch_publisher(lambda: self.client("cloudwatch"))
                               if os.environ.get("AWS_LAMBDA_FUNCTION_NAME") else null_publisher)
        self.metrics_fn(data)

    def client(self, name: str):
        if name not in self._clients:
            self._clients[name] = s3_client() if name == "s3" else _boto3().client(name)
        return self._clients[name]

    @property
    def s3(self):
        return self.client("s3")

    @property
    def sqs(self):
        return self.client("sqs")

    @property
    def sfn(self):
        return self.client("stepfunctions")

    @property
    def lambda_(self):
        return self.client("lambda")

    @property
    def store(self):
        if self.store_ is None:
            from .store import Store
            self.store_ = Store(self.settings.table)
        return self.store_

    def flags(self) -> dict:
        if self.flags_fn is not None:
            return self.flags_fn()
        from .flags import get_flags
        return get_flags(self.settings)

    def github(self, installation_id: int, repository_id: int):
        if self.github_factory is not None:
            return self.github_factory(installation_id, repository_id)
        from ..github.client import GitHub
        return GitHub(lambda: self.token(installation_id, repository_id), api=self.settings.github_api)

    def token(self, installation_id: int, repository_id: int) -> str:
        if self.token_fn is not None:
            return self.token_fn(installation_id, repository_id)
        from .tokens import get_token
        return get_token(self.settings, installation_id, repository_id, self.lambda_)

    def get(self, url: str) -> bytes:
        if self.http_get is not None:
            return self.http_get(url)
        from .s3 import http_get
        return http_get(url)

    def put(self, url: str, data: bytes) -> None:
        if self.http_put is not None:
            return self.http_put(url, data)
        from .s3 import http_put
        return http_put(url, data)

    def invoke(self, function: str, payload: dict) -> None:
        """Asynchronous Lambda invoke (index, learner, purge)."""
        if self.invoke_async is not None:
            return self.invoke_async(function, payload)
        if not function:
            log.warning("no function configured for an async invoke; skipped")
            return None
        import json
        self.lambda_.invoke(FunctionName=function, InvocationType="Event", Payload=json.dumps(payload).encode())
        return None

    def webhook_secrets(self) -> list[str]:
        if self.secrets is not None:
            return self.secrets
        import json
        raw = self.client("secretsmanager").get_secret_value(SecretId=self.settings.webhook_secret_arn)
        data = json.loads(raw["SecretString"])
        self.secrets = [s for s in (data.get("current"), data.get("previous")) if s]
        return self.secrets

    def registry(self):
        return load_registry_safe(self.settings.agents_dir)


_deps: Deps | None = None


def get_deps() -> Deps:
    global _deps
    if _deps is None:
        _deps = Deps(Settings.from_env())
    return _deps


def set_deps(d: Deps | None) -> None:
    global _deps
    _deps = d


def load_registry_safe(agents_dir: str | Path | None = None, only: list[str] | None = None):
    """Like `bwr.registry.load_registry`, but one broken agent folder is skipped (and logged) instead of taking the
    whole review down."""
    from ..registry import AGENTS_DIR, Registry, RegistryError, _load_module, load_manifest
    from ..agent import BaseAgent
    root = Path(agents_dir or AGENTS_DIR)
    reg = Registry()
    for mpath in sorted(root.glob("*/manifest.yaml")):
        try:
            manifest = load_manifest(mpath)
            if only and manifest.name not in only:
                continue
            folder = mpath.parent
            if not (folder / "agent.py").exists():
                raise RegistryError(f"{folder.name}: manifest.yaml without agent.py")
            cls = getattr(_load_module(folder, manifest.name), "Agent", None)
            if cls is None or not issubclass(cls, BaseAgent):
                raise RegistryError(f"{folder.name}/agent.py must define `class Agent(BaseAgent)`")
            if manifest.name in reg.agents:
                raise RegistryError(f"two agents named `{manifest.name}`")
            reg.agents[manifest.name] = cls(manifest, folder)
            for alias in manifest.aliases:
                if alias not in reg.aliases and alias not in reg.agents:
                    reg.aliases[alias] = manifest.name
        except Exception as e:   # noqa: BLE001
            log.error("agent folder %s skipped: %s", mpath.parent.name, str(e)[:300])
    return reg
