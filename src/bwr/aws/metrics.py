"""Custom CloudWatch metrics the alarms and dashboard watch (infra/modules/observability), namespace `BWR`.

Published with PutMetricData by the functions outside the VPC (Dispatcher, Post, Finalizer); functions inside the VPC
have no route to CloudWatch's API. Publishing never fails a review: an error is logged and dropped.

    ReviewsRequested, ReviewsPosted, ReviewsFailed      dimension Env
    AgentCostUsd                                        dimension Env (the daily cost alarm), and Env + Agent
    AgentFindings, AgentDropped                         dimensions Env + Agent
"""

from __future__ import annotations

import logging
import os
from collections.abc import Callable
from typing import Any

log = logging.getLogger("bwr")

NAMESPACE = os.environ.get("POWERTOOLS_METRICS_NAMESPACE", "BWR")

Datum = dict[str, Any]


def _datum(name: str, value: float, unit: str, env: str, agent: str | None = None) -> Datum:
    dims = [{"Name": "Env", "Value": env}]
    if agent:
        dims.append({"Name": "Agent", "Value": agent})
    return {"MetricName": name, "Value": float(value), "Unit": unit, "Dimensions": dims}


def count(name: str, env: str, value: float = 1) -> list[Datum]:
    return [_datum(name, value, "Count", env)]


def review_posted(review, env: str) -> list[Datum]:
    """ReviewsPosted, plus each agent's cost, findings and dropped findings, from the aggregated review."""
    data = count("ReviewsPosted", env)
    total = 0.0
    for r in review.agents:
        cost = float(getattr(r.telemetry, "cost_usd", 0.0) or 0.0)
        total += cost
        data.append(_datum("AgentCostUsd", cost, "None", env, r.agent))
        data.append(_datum("AgentFindings", sum(1 for f in review.findings if f.agent == r.agent), "Count", env,
                           r.agent))
        data.append(_datum("AgentDropped", sum(1 for d in review.dropped if d.agent == r.agent), "Count", env,
                           r.agent))
    data.append(_datum("AgentCostUsd", total, "None", env))
    return data


def cloudwatch_publisher(client_fn: Callable[[], Any]) -> Callable[[list[Datum]], None]:
    def publish(data: list[Datum]) -> None:
        if not data:
            return
        try:
            cw = client_fn()
            for i in range(0, len(data), 1000):   # the API's limit per call
                cw.put_metric_data(Namespace=NAMESPACE, MetricData=data[i:i + 1000])
        except Exception as e:   # noqa: BLE001 - metrics must never fail a review
            log.warning("metrics not published (%s: %s)", type(e).__name__, str(e)[:200])
    return publish


def null_publisher(data: list[Datum]) -> None:
    return None
