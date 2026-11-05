"""The whole pipeline in one process, for tests and demos: no AWS account and no GitHub.

    from bwr.github.fake import FakeGitHub
    gh = FakeGitHub(); gh.add_pr("org/repo", 7, head_sha, base_sha)
    result = run_local_pipeline("issue_comment", payload, gh, repo_path)

Webhook → Ingress (real signature check) → SQS (moto) → Dispatcher → [Step Functions, simulated in order:
Fetch (from the local repo instead of GitHub) → Prepare → Map(agent + progress) → Aggregate → Post] → Finalizer on
failure. S3, DynamoDB and SQS are moto; GitHub is the `FakeGitHub` you pass (or anything with its methods).
Needs the dev dependency `moto`.
"""

from __future__ import annotations

import base64
import json
import os
import tempfile
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

from ..github.webhook import sign
from .deps import Deps, load_registry_safe, set_deps
from .settings import Settings

REGION = "us-east-1"


class _AlreadyExists(Exception):
    def __init__(self, name: str):
        super().__init__(f"ExecutionAlreadyExists: {name}")
        self.response = {"Error": {"Code": "ExecutionAlreadyExists", "Message": name}}


class LocalStepFunctions:
    """Records StartExecution / StopExecution; `LocalAWS.run` then executes the states in order."""

    def __init__(self):
        self.executions: dict[str, dict] = {}
        self.order: list[str] = []

    def start_execution(self, stateMachineArn: str, name: str, input: str):   # noqa: A002 - boto3 parameter name
        if name in self.executions:
            raise _AlreadyExists(name)
        self.executions[name] = {"input": json.loads(input), "status": "RUNNING", "output": None}
        self.order.append(name)
        return {"executionArn": f"{stateMachineArn}:{name}".replace(":stateMachine:", ":execution:")}

    def stop_execution(self, executionArn: str, cause: str = ""):
        name = executionArn.rsplit(":", 1)[-1]
        if name in self.executions and self.executions[name]["status"] == "RUNNING":
            self.executions[name]["status"] = "ABORTED"
        return {}


@dataclass
class LocalResult:
    ingress: list[dict] = field(default_factory=list)
    dispatched: list[dict] = field(default_factory=list)
    executions: dict[str, dict] = field(default_factory=dict)
    run_ids: list[str] = field(default_factory=list)
    reviews: dict[str, dict] = field(default_factory=dict)      # run_id → review.json
    contracts: dict[str, dict] = field(default_factory=dict)    # run_id → contract.json


def _s3_location(url: str) -> tuple[str, str]:
    u = urlparse(url)
    host = u.netloc
    if ".s3" in host and not host.startswith("s3"):
        return host.split(".s3")[0], unquote(u.path.lstrip("/"))
    parts = u.path.lstrip("/").split("/", 1)
    return parts[0], unquote(parts[1] if len(parts) > 1 else "")


class LocalAWS:
    """A moto-backed AWS (S3, DynamoDB, SQS) plus a simulated state machine, wired to the real handlers."""

    def __init__(self, github, repo_path: str | Path, installation_id: int = 123, agents_dir: str | Path | None = None,
                 clients_mode: str = "none", flags: dict | None = None, secret: str = "local-webhook-secret",
                 trigger: str = "@bandwidth-reviewer", tmp_dir: str | Path | None = None):
        self.github, self.repo_path = github, Path(repo_path)
        self.installation_id, self.secret, self.clients_mode = installation_id, secret, clients_mode
        self.agents_dir, self.flags, self.trigger = agents_dir, flags, trigger
        self.tmp_dir = Path(tmp_dir or tempfile.mkdtemp(prefix="bwr-local-"))
        self._mock = None
        self._env_backup: dict[str, str | None] = {}
        self.deps: Deps | None = None
        self.sfn = LocalStepFunctions()
        self.invoked: list[tuple[str, dict]] = []

    # ---------- setup ----------

    def __enter__(self) -> LocalAWS:
        from moto import mock_aws
        for k, v in {"AWS_ACCESS_KEY_ID": "testing", "AWS_SECRET_ACCESS_KEY": "testing", "AWS_SESSION_TOKEN": "testing",
                     "AWS_DEFAULT_REGION": REGION, "AWS_REGION": REGION}.items():
            self._env_backup[k] = os.environ.get(k)
            os.environ[k] = v
        self._mock = mock_aws()
        self._mock.start()
        import boto3
        from .store import Store, create_table
        s3 = boto3.client("s3", region_name=REGION)
        for b in ("bwr-runs", "bwr-knowledge", "bwr-prompts"):
            s3.create_bucket(Bucket=b)
            s3.put_bucket_versioning(Bucket=b, VersioningConfiguration={"Status": "Enabled"})
        ddb = boto3.resource("dynamodb", region_name=REGION)
        create_table(ddb, "bwr")
        sqs = boto3.client("sqs", region_name=REGION)
        cq = sqs.create_queue(QueueName="bwr-commands")["QueueUrl"]
        eq = sqs.create_queue(QueueName="bwr-events")["QueueUrl"]
        reg = load_registry_safe(self.agents_dir) if self.agents_dir else load_registry_safe()
        settings = Settings(
            env="local", table="bwr", runs_bucket="bwr-runs", knowledge_bucket="bwr-knowledge",
            prompts_bucket="bwr-prompts", commands_queue_url=cq, events_queue_url=eq,
            state_machine_arn="arn:aws:states:us-east-1:000000000000:stateMachine:bwr-review",
            allowed_installations={int(self.installation_id)}, trigger=self.trigger,
            agent_functions={a: f"arn:aws:lambda:us-east-1:000000000000:function:bwr-agent-{a}:live"
                             for a in reg.agents},
            agents_dir=str(self.agents_dir or Settings.from_env({}).agents_dir),
            index_function="bwr-index", learner_function="bwr-learner", purge_function="bwr-purge",
            tmp_dir=str(self.tmp_dir))

        def http_get(url: str) -> bytes:
            b, k = _s3_location(url)
            return s3.get_object(Bucket=b, Key=k)["Body"].read()

        def http_put(url: str, data: bytes) -> None:
            b, k = _s3_location(url)
            s3.put_object(Bucket=b, Key=k, Body=data)

        flags = self.flags
        self.deps = Deps(settings=settings, store_=Store("bwr", resource=ddb),
                         github_factory=lambda inst, repo_id: self.github,
                         flags_fn=(lambda: _merge_flags(flags)), http_get=http_get, http_put=http_put,
                         git_remote=lambda ev: (str(self.repo_path), None),
                         invoke_async=lambda fn, payload: self.invoked.append((fn, payload)),
                         token_fn=lambda inst, repo_id: "local-token-not-used", clients_mode=self.clients_mode,
                         secrets=[self.secret])
        self.deps._clients.update({"s3": s3, "sqs": sqs, "stepfunctions": self.sfn})
        set_deps(self.deps)
        return self

    def __exit__(self, *exc) -> None:
        set_deps(None)
        if self._mock is not None:
            self._mock.stop()
        for k, v in self._env_backup.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    @property
    def store(self):
        return self.deps.store

    # ---------- driving ----------

    def webhook_event(self, event_name: str, payload: dict, delivery: str | None = None, b64: bool = False,
                      secret: str | None = None) -> dict:
        raw = json.dumps(payload).encode()
        return {"headers": {"X-GitHub-Event": event_name, "X-GitHub-Delivery": delivery or str(uuid.uuid4()),
                            "X-Hub-Signature-256": sign(raw, secret or self.secret),
                            "Content-Type": "application/json"},
                "body": base64.b64encode(raw).decode() if b64 else raw.decode(), "isBase64Encoded": b64}

    def drain(self, result: LocalResult) -> None:
        from .handlers import dispatcher, events
        s = self.deps.settings
        for url, fn in ((s.commands_queue_url, dispatcher.handler), (s.events_queue_url, events.handler)):
            while True:
                r = self.deps.sqs.receive_message(QueueUrl=url, MaxNumberOfMessages=10, WaitTimeSeconds=0)
                msgs = r.get("Messages") or []
                if not msgs:
                    break
                records = [{"messageId": m["MessageId"], "body": m["Body"]} for m in msgs]
                out = fn({"Records": records}, None, self.deps)
                result.dispatched.append(out)
                for m in msgs:
                    self.deps.sqs.delete_message(QueueUrl=url, ReceiptHandle=m["ReceiptHandle"])

    def run(self, event_name: str, payload: dict, delivery: str | None = None) -> LocalResult:
        from .handlers import ingress
        result = LocalResult()
        result.ingress.append(ingress.handler(self.webhook_event(event_name, payload, delivery), None, self.deps))
        self.drain(result)
        self.run_executions(result)
        return result

    def run_executions(self, result: LocalResult) -> None:
        for name in list(self.sfn.order):
            ex = self.sfn.executions[name]
            if ex.get("done"):
                continue
            ex["done"] = True
            result.run_ids.append(name)
            if ex["status"] == "ABORTED":
                self._finalize(name, "ABORTED", "", "")
            else:
                self.execute(name, ex)
            result.executions[name] = ex
            for key, target in (("review", result.reviews), ("contract", result.contracts)):
                k = f"runs/{name}/{key}.json"
                try:
                    target[name] = json.loads(self.deps.s3.get_object(Bucket=self.deps.settings.runs_bucket,
                                                                       Key=k)["Body"].read())
                except Exception:   # noqa: BLE001 - the run failed before writing it
                    pass

    def execute(self, name: str, ex: dict) -> None:
        from .handlers import agent, aggregate, fetch, post, prepare, progress
        state: dict[str, Any] = dict(ex["input"])
        try:
            state = fetch.handler(state, None, self.deps)
            state = prepare.handler(state, None, self.deps)
            results = []
            for item in state["prepare"]["items"]:
                self.deps.settings.agent_name = item["agent"]
                try:
                    r = agent.handler(item, None, self.deps)
                except Exception as e:   # noqa: BLE001 - the Map's Catch
                    r = {"agent": item["agent"], "run_id": name, "status": "error", "out_key": item["out_key"],
                         "detail": f"{type(e).__name__}: {str(e)[:200]}", "shadow": item.get("shadow", False)}
                finally:
                    self.deps.settings.agent_name = ""
                progress.handler({"run_id": name, "result": r}, None, self.deps)
                results.append(r)
            state["results"] = results
            state = aggregate.handler(state, None, self.deps)
            state = post.handler(state, None, self.deps)
            ex["status"], ex["output"] = "SUCCEEDED", state
        except Exception as e:   # noqa: BLE001 - the execution fails; EventBridge → finalizer
            ex["status"], ex["error"] = "FAILED", f"{type(e).__name__}: {str(e)[:300]}"
            self._finalize(name, "FAILED", type(e).__name__, str(e)[:300])

    def _finalize(self, name: str, status: str, error: str, cause: str) -> None:
        from .handlers import finalizer
        finalizer.handler({"detail-type": "Step Functions Execution Status Change",
                           "detail": {"status": status, "name": name, "error": error, "cause": cause,
                                      "input": json.dumps(self.sfn.executions[name]["input"])}}, None, self.deps)


def _merge_flags(flags: dict | None) -> dict:
    from .flags import merge
    return merge(flags)


def run_local_pipeline(event_name: str, payload: dict, github, repo_path: str | Path, **kw) -> LocalResult:
    """One webhook through the whole pipeline. Keyword arguments go to `LocalAWS`."""
    with LocalAWS(github, repo_path, **kw) as env:
        return env.run(event_name, payload)


def comment_payload(repo: str, pr: int, body: str, user: str = "octocat", installation_id: int = 123,
                    repo_id: int = 456, comment_id: int = 1, pr_author: str = "octocat") -> dict:
    """A minimal `issue_comment.created` payload on a pull request."""
    return {"action": "created", "installation": {"id": installation_id},
            "repository": {"id": repo_id, "full_name": repo, "default_branch": "main"},
            "issue": {"number": pr, "pull_request": {"url": f"https://api.github.com/repos/{repo}/pulls/{pr}"},
                      "user": {"login": pr_author}, "state": "open"},
            "comment": {"id": comment_id, "node_id": f"IC_{comment_id}", "body": body,
                        "user": {"login": user, "type": "User"}},
            "sender": {"login": user, "type": "User"}}
