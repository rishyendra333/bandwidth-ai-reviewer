"""DynamoDB single-table helpers (docs/pipeline-contract.md, "DynamoDB items"). Conditional writes give
idempotency: a delivery is handled once, a (repo, PR, head, agent set) is claimed once, and progress updates carry
a sequence number so an older render never overwrites a newer one.
"""

from __future__ import annotations

import time
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

DAY = 86400
CLAIM_STATES = ("dispatching", "running", "done", "failed")
SUPPRESS_STATES = ("posted", "resolved", "dismissed_wrong", "dismissed_wontfix")


def _plain(v: Any) -> Any:
    if isinstance(v, Decimal):
        return int(v) if v == v.to_integral_value() else float(v)
    if isinstance(v, dict):
        return {k: _plain(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_plain(x) for x in v]
    if isinstance(v, set):
        return sorted(_plain(x) for x in v)
    return v


def _dyn(v: Any) -> Any:
    if isinstance(v, float):
        return Decimal(str(v))
    if isinstance(v, dict):
        return {k: _dyn(x) for k, x in v.items() if x is not None}
    if isinstance(v, (list, tuple)):
        return [_dyn(x) for x in v]
    return v


def claim_key(repo: str, pr: int, head: str, agents: list[str]) -> str:
    return f"CLAIM#{repo}#{int(pr)}#{head}#{','.join(sorted(agents))}"


def agentset(agents: list[str]) -> str:
    return ",".join(sorted(agents))


class ConditionFailed(Exception):
    pass


class Store:
    def __init__(self, table_name: str, resource=None, clock=time.time):
        if resource is None:
            import boto3
            resource = boto3.resource("dynamodb")
        self.table = resource.Table(table_name)
        self.clock = clock

    def _now(self) -> int:
        return int(self.clock())

    def _cond_put(self, item: dict, condition: str, values: dict | None = None, names: dict | None = None) -> bool:
        from botocore.exceptions import ClientError
        kw: dict[str, Any] = {"Item": _dyn(item), "ConditionExpression": condition}
        if values:
            kw["ExpressionAttributeValues"] = _dyn(values)
        if names:
            kw["ExpressionAttributeNames"] = names
        try:
            self.table.put_item(**kw)
            return True
        except ClientError as e:
            if e.response["Error"]["Code"] == "ConditionalCheckFailedException":
                return False
            raise

    def get(self, pk: str, sk: str) -> dict | None:
        r = self.table.get_item(Key={"pk": pk, "sk": sk}, ConsistentRead=True)
        return _plain(r["Item"]) if "Item" in r else None

    def put(self, item: dict) -> None:
        self.table.put_item(Item=_dyn(item))

    def delete(self, pk: str, sk: str) -> None:
        self.table.delete_item(Key={"pk": pk, "sk": sk})

    def query(self, pk: str, prefix: str | None = None) -> list[dict]:
        from boto3.dynamodb.conditions import Key
        cond = Key("pk").eq(pk) & Key("sk").begins_with(prefix) if prefix else Key("pk").eq(pk)
        out, kw = [], {"KeyConditionExpression": cond, "ConsistentRead": True}
        while True:
            r = self.table.query(**kw)
            out.extend(_plain(i) for i in r.get("Items", []))
            if "LastEvaluatedKey" not in r:
                return out
            kw["ExclusiveStartKey"] = r["LastEvaluatedKey"]

    def scan_prefix(self, pk_prefix: str) -> list[dict]:
        from boto3.dynamodb.conditions import Attr
        out, kw = [], {"FilterExpression": Attr("pk").begins_with(pk_prefix)}
        while True:
            r = self.table.scan(**kw)
            out.extend(_plain(i) for i in r.get("Items", []))
            if "LastEvaluatedKey" not in r:
                return out
            kw["ExclusiveStartKey"] = r["LastEvaluatedKey"]

    # ---------- deliveries ----------

    def seen_delivery(self, delivery_id: str) -> bool:
        return self.get(f"DELIVERY#{delivery_id}", "DELIVERY") is not None

    def record_delivery(self, delivery_id: str) -> bool:
        """False if it was already recorded."""
        now = self._now()
        return self._cond_put({"pk": f"DELIVERY#{delivery_id}", "sk": "DELIVERY", "received": now,
                               "ttl": now + 7 * DAY}, "attribute_not_exists(pk)")

    # ---------- claims ----------

    def get_claim(self, key: str) -> dict | None:
        return self.get(key, "CLAIM")

    def claim(self, key: str, run_id: str, overwrite_done: bool = False, **attrs) -> tuple[bool, dict | None]:
        """Claim `key` for `run_id` (state `dispatching`). Returns (claimed, existing claim).

        A claim is taken when there is none, when the previous one `failed`, or (with `--full`) when it's `done`.
        The same run_id re-claiming (a retried delivery) counts as claimed."""
        now = self._now()
        item = {"pk": key, "sk": "CLAIM", "state": "dispatching", "run_id": run_id, "started": now,
                "ttl": now + DAY, **attrs}
        cond = "attribute_not_exists(pk) OR #s = :failed OR run_id = :rid"
        values = {":failed": "failed", ":rid": run_id}
        if overwrite_done:
            cond += " OR #s = :done"
            values[":done"] = "done"
        if self._cond_put(item, cond, values, {"#s": "state"}):
            return True, None
        existing = self.get_claim(key)
        return False, existing

    def set_claim(self, key: str, state: str | None = None, expect_run: str | None = None, **attrs) -> bool:
        from botocore.exceptions import ClientError
        sets, names, values = [], {}, {}
        if state:
            attrs["state"] = state
        for i, (k, v) in enumerate(attrs.items()):
            names[f"#a{i}"] = k
            values[f":v{i}"] = v
            sets.append(f"#a{i} = :v{i}")
        kw: dict[str, Any] = {"Key": {"pk": key, "sk": "CLAIM"}, "UpdateExpression": "SET " + ", ".join(sets),
                              "ExpressionAttributeNames": names, "ExpressionAttributeValues": _dyn(values)}
        if expect_run:
            kw["ConditionExpression"] = "run_id = :expect"
            kw["ExpressionAttributeValues"][":expect"] = expect_run
        try:
            self.table.update_item(**kw)
            return True
        except ClientError as e:
            if e.response["Error"]["Code"] == "ConditionalCheckFailedException":
                return False
            raise

    def free_claim(self, key: str, run_id: str) -> bool:
        """Mark the claim failed, so a new request may claim it (only if it's still this run's)."""
        return self.set_claim(key, state="failed", expect_run=run_id)

    # ---------- runs ----------

    def put_run(self, run_id: str, **attrs) -> dict:
        now = self._now()
        item = {"pk": f"RUN#{run_id}", "sk": "RUN", "run_id": run_id, "seq": 0, "shown_seq": 0, "started": now,
                "terminal": False, "phase": "running", "states": {}, "ttl": now + 30 * DAY, **attrs}
        self.put(item)
        return _plain(_dyn(item))

    def get_run(self, run_id: str) -> dict | None:
        return self.get(f"RUN#{run_id}", "RUN")

    def update_run(self, run_id: str, **attrs) -> dict:
        sets, names, values = [], {}, {}
        for i, (k, v) in enumerate(attrs.items()):
            names[f"#a{i}"] = k
            values[f":v{i}"] = v
            sets.append(f"#a{i} = :v{i}")
        r = self.table.update_item(Key={"pk": f"RUN#{run_id}", "sk": "RUN"}, UpdateExpression="SET " + ", ".join(sets),
                                   ExpressionAttributeNames=names, ExpressionAttributeValues=_dyn(values),
                                   ReturnValues="ALL_NEW")
        return _plain(r["Attributes"])

    def bump_seq(self, run_id: str, agent: str | None = None, state: str | None = None,
                 terminal: bool = False, **attrs) -> dict:
        """`ADD seq 1` (with the agent's new state) and return the whole run item (ALL_NEW)."""
        names, values = {"#seq": "seq"}, {":one": 1}
        sets = []
        if agent and state:
            names["#st"], names["#ag"] = "states", agent
            values[":state"] = state
            sets.append("#st.#ag = :state")
        if terminal:
            names["#t"] = "terminal"
            values[":true"] = True
            sets.append("#t = :true")
        for i, (k, v) in enumerate(attrs.items()):
            names[f"#x{i}"] = k
            values[f":x{i}"] = v
            sets.append(f"#x{i} = :x{i}")
        expr = "ADD #seq :one" + (" SET " + ", ".join(sets) if sets else "")
        r = self.table.update_item(Key={"pk": f"RUN#{run_id}", "sk": "RUN"}, UpdateExpression=expr,
                                   ExpressionAttributeNames=names, ExpressionAttributeValues=_dyn(values),
                                   ConditionExpression="attribute_exists(pk)", ReturnValues="ALL_NEW")
        return _plain(r["Attributes"])

    def mark_shown(self, run_id: str, seq: int, allow_terminal: bool = False) -> bool:
        """Claim the right to render `seq`: False when a newer one (or the terminal render) was already shown."""
        from botocore.exceptions import ClientError
        cond = "(attribute_not_exists(#sh) OR #sh < :seq)"
        values: dict[str, Any] = {":seq": int(seq)}
        names = {"#sh": "shown_seq"}
        if not allow_terminal:
            cond += " AND #t = :false"
            values[":false"] = False
            names["#t"] = "terminal"
        try:
            self.table.update_item(Key={"pk": f"RUN#{run_id}", "sk": "RUN"}, UpdateExpression="SET #sh = :seq",
                                   ConditionExpression=cond, ExpressionAttributeValues=values,
                                   ExpressionAttributeNames=names)
            return True
        except ClientError as e:
            if e.response["Error"]["Code"] == "ConditionalCheckFailedException":
                return False
            raise

    # ---------- PR-level records (under REPO#<repo>) ----------

    def pr_record(self, repo: str, pr: int, kind: str) -> dict | None:
        return self.get(f"REPO#{repo}", f"PR#{int(pr)}#{kind}")

    def put_pr_record(self, repo: str, pr: int, kind: str, ttl_days: int | None = None, **attrs) -> None:
        item = {"pk": f"REPO#{repo}", "sk": f"PR#{int(pr)}#{kind}", "at": self._now(), **attrs}
        if ttl_days:
            item["ttl"] = self._now() + ttl_days * DAY
        self.put(item)

    def notice_once(self, repo: str, pr: int, kind: str) -> bool:
        """True the first time `kind` is noticed on this PR (e.g. "no write access" is said once per PR)."""
        now = self._now()
        return self._cond_put({"pk": f"REPO#{repo}", "sk": f"PR#{int(pr)}#NOTICE#{kind}", "at": now,
                               "ttl": now + 90 * DAY}, "attribute_not_exists(pk)")

    def reviewed_agents(self, repo: str, pr: int, head: str) -> set[str]:
        rec = self.pr_record(repo, pr, f"HEAD#{head}")
        return set((rec or {}).get("agents") or [])

    def add_reviewed_agents(self, repo: str, pr: int, head: str, agents: list[str], review_url: str | None) -> None:
        names = {"#ag": "agents", "#u": "review_url", "#at": "at", "#ttl": "ttl"}
        values: dict[str, Any] = {":a": set(agents) or {"none"}, ":u": review_url or "", ":at": self._now(),
                                  ":ttl": self._now() + 2 * DAY}
        self.table.update_item(Key={"pk": f"REPO#{repo}", "sk": f"PR#{int(pr)}#HEAD#{head}"},
                               UpdateExpression="ADD #ag :a SET #u = :u, #at = :at, #ttl = :ttl",
                               ExpressionAttributeNames=names, ExpressionAttributeValues=values)

    def active_runs(self, repo: str, pr: int) -> list[dict]:
        return [r for r in self.query(f"REPO#{repo}", f"PR#{int(pr)}#RUN#") if r.get("state") == "running"]

    # ---------- fingerprints and dismissals ----------

    def put_fingerprint(self, repo: str, fp: str, state: str, **attrs) -> None:
        self.put({"pk": f"REPO#{repo}", "sk": f"FP#{fp}", "state": state, "at": self._now(), **attrs})

    def fingerprints(self, repo: str) -> dict[str, dict]:
        return {i["sk"][3:]: i for i in self.query(f"REPO#{repo}", "FP#")}

    def suppressed(self, repo: str, pr: int | None = None) -> set[str]:
        """Fingerprints not to post again on `pr`. Dismissals count across the repo (the team said no); a finding
        that's posted or resolved counts only on the PR it was posted on, so the same issue in another PR shows."""
        out = set()
        for fp, i in self.fingerprints(repo).items():
            state = i.get("state")
            if state not in SUPPRESS_STATES:
                continue
            if state in ("posted", "resolved") and pr is not None and i.get("pr") is not None \
                    and int(i["pr"]) != int(pr):
                continue
            out.add(fp)
        return out

    # ---------- quotas ----------

    def take_quota(self, scope: str, ident: str, limit: int, day: str | None = None) -> bool:
        """Count one review against `scope` (user | repo | org). False when the daily limit is reached."""
        from botocore.exceptions import ClientError
        day = day or datetime.fromtimestamp(self.clock(), tz=timezone.utc).strftime("%Y-%m-%d")
        try:
            self.table.update_item(
                Key={"pk": f"QUOTA#{scope}#{ident}#{day}", "sk": "QUOTA"},
                UpdateExpression="ADD #c :one SET #ttl = :ttl",
                ConditionExpression="attribute_not_exists(#c) OR #c < :limit",
                ExpressionAttributeNames={"#c": "count", "#ttl": "ttl"},
                ExpressionAttributeValues={":one": 1, ":limit": int(limit), ":ttl": self._now() + 2 * DAY})
            return True
        except ClientError as e:
            if e.response["Error"]["Code"] == "ConditionalCheckFailedException":
                return False
            raise

    # ---------- feedback ----------

    def put_feedback(self, repo: str, fp: str, signal: str, agent: str | None = None, version: str | None = None,
                     **attrs) -> None:
        now = self._now()
        by = str(attrs.get("by") or "")
        self.put({"pk": f"FEEDBACK#{repo}", "sk": f"{fp}#{now}#{signal}#{by}", "signal": signal, "agent": agent,
                  "version": version, "at": now, "ttl": now + 400 * DAY, **attrs})

    def feedback(self, repo: str) -> list[dict]:
        return self.query(f"FEEDBACK#{repo}")

    # ---------- installs, index, setup ----------

    def put_install(self, installation_id: int, account: str, repos: list[str], allowed: bool, **attrs) -> None:
        self.put({"pk": f"INSTALL#{int(installation_id)}", "sk": "INSTALL", "account": account,
                  "repos": sorted(set(repos)), "allowed": allowed, "at": self._now(), **attrs})

    def get_install(self, installation_id: int) -> dict | None:
        return self.get(f"INSTALL#{int(installation_id)}", "INSTALL")

    def set_index(self, repo: str, sha: str, key: str) -> None:
        self.put({"pk": f"REPO#{repo}", "sk": "INDEX", "sha": sha, "key": key, "at": self._now()})

    def get_index(self, repo: str) -> dict | None:
        return self.get(f"REPO#{repo}", "INDEX")

    def get_setup(self, repo: str) -> dict | None:
        return self.get(f"REPO#{repo}", "SETUP")

    def put_setup(self, repo: str, **attrs) -> None:
        cur = self.get_setup(repo) or {"pk": f"REPO#{repo}", "sk": "SETUP"}
        cur.update(attrs)
        cur["at"] = self._now()
        self.put(cur)

    # ---------- purge ----------

    def purge_repo(self, repo: str) -> int:
        """Delete every item about `repo`. Returns how many were deleted."""
        items = self.query(f"REPO#{repo}") + self.query(f"FEEDBACK#{repo}")
        items += self.scan_prefix(f"CLAIM#{repo}#")
        items += [i for i in self.scan_prefix("RUN#") if i.get("repo") == repo]
        items += self.scan_prefix(f"QUOTA#repo#{repo}#")
        with self.table.batch_writer() as bw:
            for i in items:
                bw.delete_item(Key={"pk": i["pk"], "sk": i["sk"]})
        return len(items)

    def runs_of_repo(self, repo: str) -> list[str]:
        return [i["run_id"] for i in self.scan_prefix("RUN#") if i.get("repo") == repo]


def create_table(resource, name: str):
    """The table as Terraform creates it (tests and the local pipeline)."""
    t = resource.create_table(TableName=name, KeySchema=[{"AttributeName": "pk", "KeyType": "HASH"},
                                                         {"AttributeName": "sk", "KeyType": "RANGE"}],
                              AttributeDefinitions=[{"AttributeName": "pk", "AttributeType": "S"},
                                                    {"AttributeName": "sk", "AttributeType": "S"}],
                              BillingMode="PAY_PER_REQUEST")
    t.wait_until_exists()
    return t
