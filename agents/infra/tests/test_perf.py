"""Performance candidates: N+1, missing pagination, missing timeout, blocking calls on request paths."""

from __future__ import annotations

N1 = "infra/n-plus-one-query"
PAGE = "infra/missing-pagination"
TIMEOUT = "infra/missing-timeout"
BLOCK = "infra/blocking-call-in-request-path"


def cands(agent, b, rule=None):
    cs = [c for c in agent.candidates(b.ctx, b) if c.data.get("kind") == "perf"]
    return [c for c in cs if rule is None or c.rule == rule]


PY_BASE = {"app/orders.py": "def load(ids):\n    return []\n"}


def test_n_plus_one_python_django(agent, bundle):
    head = {"app/orders.py": ("from app.models import Order\n\n\ndef load(ids):\n    out = []\n    for oid in ids:\n"
                              "        out.append(Order.objects.get(id=oid))\n    return out\n")}
    b = bundle(PY_BASE, head)
    [c] = cands(agent, b, N1)
    assert c.line == 7 and c.symbol == "load"
    assert "app/orders.py:6" in c.evidence          # the loop line
    assert c.deterministic is False


def test_n_plus_one_ignores_small_retry_loop(agent, bundle):
    head = {"app/orders.py": ("import requests\n\n\ndef load(url):\n    for attempt in range(3):\n"
                              "        r = requests.get(url, timeout=5)\n        if r.ok:\n            return r\n")}
    assert cands(agent, bundle(PY_BASE, head), N1) == []


def test_n_plus_one_typescript(agent, bundle):
    base = {"src/users.ts": "export async function load(ids: string[]) {\n  return [];\n}\n"}
    head = {"src/users.ts": ("import { prisma } from './db';\n\nexport async function load(ids: string[]) {\n"
                             "  const out = [];\n  for (const id of ids) {\n"
                             "    out.push(await prisma.user.findUnique({ where: { id } }));\n  }\n  return out;\n}\n")}
    b = bundle(base, head)
    [c] = cands(agent, b, N1)
    assert c.line == 6 and "Prisma" in c.title
    assert "in: ids" in c.data["possible_fix"]


def test_n_plus_one_typescript_map_fetch(agent, bundle):
    base = {"src/a.ts": "export async function all(ids: string[]) {\n  return [];\n}\n"}
    head = {"src/a.ts": ("export async function all(ids: string[]) {\n"
                         "  return Promise.all(ids.map(async (id) => {\n"
                         "    const r = await fetch(`/items/${id}`, { signal: AbortSignal.timeout(3000) });\n"
                         "    return r.json();\n  }));\n}\n")}
    b = bundle(base, head)
    [c] = cands(agent, b, N1)
    assert c.line == 3
    assert cands(agent, b, TIMEOUT) == []     # has a signal


def test_missing_pagination_boto3(agent, bundle):
    head = {"app/orders.py": ("import boto3\n\ns3 = boto3.client('s3')\n\n\ndef load(bucket):\n"
                              "    resp = s3.list_objects_v2(Bucket=bucket)\n"
                              "    return [o['Key'] for o in resp.get('Contents', [])]\n")}
    b = bundle(PY_BASE, head)
    [c] = cands(agent, b, PAGE)
    assert c.line == 7 and "list_objects_v2" in c.title
    assert 'paginator = s3.get_paginator("list_objects_v2")' in c.data["possible_fix"]


def test_paginated_boto3_is_not_flagged(agent, bundle):
    head = {"app/orders.py": ("import boto3\n\ns3 = boto3.client('s3')\n\n\ndef load(bucket):\n"
                              "    pages = s3.get_paginator('list_objects_v2').paginate(Bucket=bucket)\n"
                              "    return [o['Key'] for p in pages for o in p.get('Contents', [])]\n")}
    assert cands(agent, bundle(PY_BASE, head), PAGE) == []


def test_dynamodb_scan_without_last_evaluated_key(agent, bundle):
    head = {"app/orders.py": ("import boto3\n\ntable = boto3.resource('dynamodb').Table('t')\n\n\ndef load(ids):\n"
                              "    return table.scan()['Items']\n")}
    [c] = cands(agent, bundle(PY_BASE, head), PAGE)
    assert "LastEvaluatedKey" in c.data["possible_fix"]


def test_missing_timeout_requests(agent, bundle):
    head = {"app/orders.py": ("import requests\n\n\ndef load(ids):\n"
                              "    r = requests.post('https://api.example.com/orders',\n"
                              "                      json={'ids': ids})\n    return r.json()\n")}
    b = bundle(PY_BASE, head)
    [c] = cands(agent, b, TIMEOUT)
    assert c.line == 5 and "requests.post" in c.title
    assert "timeout=" in c.data["possible_fix"]


def test_requests_with_timeout_is_fine(agent, bundle):
    head = {"app/orders.py": ("import requests\n\n\ndef load(ids):\n"
                              "    r = requests.post('https://api.example.com/orders',\n"
                              "                      json={'ids': ids}, timeout=5)\n    return r.json()\n")}
    assert cands(agent, bundle(PY_BASE, head), TIMEOUT) == []


def test_missing_timeout_fetch(agent, bundle):
    base = {"src/a.ts": "export async function get(u: string) {\n  return 1;\n}\n"}
    head = {"src/a.ts": "export async function get(u: string) {\n  const r = await fetch(u);\n  return r.json();\n}\n"}
    [c] = cands(agent, bundle(base, head), TIMEOUT)
    assert "AbortSignal.timeout" in c.data["possible_fix"]


def test_blocking_sleep_in_async_handler(agent, bundle):
    head = {"app/orders.py": ("import time\nfrom fastapi import APIRouter\n\nrouter = APIRouter()\n\n\n"
                              "@router.get('/orders')\nasync def load(ids):\n    time.sleep(2)\n    return []\n")}
    b = bundle(PY_BASE, head)
    [c] = cands(agent, b, BLOCK)
    assert c.line == 9 and c.symbol == "load"
    assert "asyncio.sleep" in c.data["possible_fix"]


def test_sleep_in_sync_function_is_not_blocking_candidate(agent, bundle):
    head = {"app/orders.py": "import time\n\n\ndef load(ids):\n    time.sleep(2)\n    return []\n"}
    assert cands(agent, bundle(PY_BASE, head), BLOCK) == []


def test_node_sync_fs_in_express_handler(agent, bundle):
    base = {"src/server.js": "const app = require('express')();\n"}
    head = {"src/server.js": ("const fs = require('fs');\nconst app = require('express')();\n\n"
                              "app.get('/report', (req, res) => {\n  const data = fs.readFileSync('/data/report.csv');\n"
                              "  res.send(data);\n});\n")}
    [c] = cands(agent, bundle(base, head), BLOCK)
    assert c.line == 5 and "readFileSync" in c.title


def test_unchanged_code_is_not_scanned(agent, bundle):
    code = "import requests\n\n\ndef load(ids):\n    return requests.get('https://x')\n"
    b = bundle({"app/orders.py": code, "README.md": "a"}, {"README.md": "b"})
    assert cands(agent, b) == []
