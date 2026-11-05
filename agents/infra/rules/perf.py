"""Performance candidates (spec 7.5 short list) from added lines in changed functions.

Detection is deterministic, but every candidate is `deterministic=False`: whether it matters depends on data
sizes and traffic the bot can't see, so the model judges each one and they are posted as questions unless the
code proves the problem.

Rules:
- infra/n-plus-one-query          a DB / ORM / HTTP / AWS call inside a loop over a collection
- infra/missing-pagination        a paginated AWS list/scan/query/describe with no paginator or token loop;
                                  an unbounded ORM `.all()` / `findMany()` on a request path
- infra/missing-timeout           `requests` / `urlopen` / `fetch` / `axios` with no timeout; httpx with
                                  timeout=None; a boto3 client without a timeout Config on a request path
- infra/blocking-call-in-request-path   `time.sleep`, sync HTTP, file reads or subprocesses inside `async def`;
                                  `fs.*Sync` / `execSync` in a Node request handler
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from .code import (Func, call_text, enclosing, functions, is_request_handler, js_loop, python_comprehension_before,
                   python_loop, strip_code, top_level_args)

N1 = "infra/n-plus-one-query"
PAGINATION = "infra/missing-pagination"
TIMEOUT = "infra/missing-timeout"
BLOCKING = "infra/blocking-call-in-request-path"


@dataclass
class PerfLead:
    rule: str
    file: str
    line: int
    title: str
    detail: str
    symbol: str | None = None
    severity: str = "medium"
    confidence: float = 0.7
    evidence: list[str] = field(default_factory=list)
    possible_fix: str | None = None
    proof_hint: str = ""          # what would make it proven (for the judge)


# ---------- call tables ----------

PY_AWS_FILE = re.compile(r"\b(boto3|botocore|aioboto3|aiobotocore)\b")
PY_CALLS = [
    (re.compile(r"\b\w+\.objects(?:\.\w+\([^()]*\))*\.(get|filter|exclude|get_or_create|update_or_create|create|"
                r"count|exists|aggregate|first|last|values|values_list)\("), "a Django ORM query", "db"),
    (re.compile(r"\b\w*session\.(query|get|execute|scalar|scalars|scalar_one)\("), "a SQLAlchemy query", "db"),
    (re.compile(r"\b\w*(cursor|cur)\.(execute|executemany)\("), "a SQL query", "db"),
    (re.compile(r"\b(conn|connection|db|pool)\.(execute|fetch|fetchrow|fetchval|fetchone|fetchall|query)\("),
     "a SQL query", "db"),
    (re.compile(r"\b(requests|httpx)\.(get|post|put|patch|delete|head|options|request)\("), "an HTTP request", "http"),
    (re.compile(r"\b\w*(client|http|session)\.(get|post|put|patch|delete|request)\(\s*f?['\"]https?://"),
     "an HTTP request", "http"),
    (re.compile(r"\burlopen\("), "an HTTP request", "http"),
]
PY_AWS_CALL = re.compile(r"\b(\w+(?:\.\w+)*)\.(get_item|put_item|update_item|delete_item|query|scan|get_object|"
                         r"head_object|put_object|invoke|send_message|publish|describe_\w+|list_\w+|get_\w+|"
                         r"batch_get_item)\(")
NOT_AWS_RECEIVER = re.compile(r"(^|\.)(self|os|os\.path|dict|json|request|requests|httpx|re|session|db|cursor|"
                              r"cache|redis|settings|config|kwargs|params|headers|data|args|environ|"
                              r"\w+_dict|\w+_map)$")

JS_CALLS = [
    (re.compile(r"\bprisma\.\w+\.(findUnique|findUniqueOrThrow|findFirst|findFirstOrThrow|findMany|create|update|"
                r"upsert|delete|count|aggregate)\("), "a Prisma query", "db"),
    (re.compile(r"(?<![\w.])fetch\("), "an HTTP request", "http"),
    (re.compile(r"\baxios(?:\.(get|post|put|patch|delete|request))?\("), "an HTTP request", "http"),
    (re.compile(r"\b\w*(Repo|Repository|repo|repository|manager|Manager)\.(find|findOne|findOneBy|findBy|findByIds|"
                r"count|query|save|createQueryBuilder)\w*\("), "a TypeORM query", "db"),
    (re.compile(r"\b[A-Z]\w*\.(findOne|findByPk|findAll|findAndCountAll|count)\("), "a Sequelize query", "db"),
    (re.compile(r"\b(knex|db|pool|client|sql|pg)(\.\w+)?\.?(query|raw|select|where|first)?\(\s*['\"`]"),
     "a SQL query", "db"),
    (re.compile(r"\b(knex|db)\(\s*['\"`]\w+['\"`]\s*\)"), "a SQL query", "db"),
    (re.compile(r"\b\w*([Cc]lient|ddb|dynamo|s3|sqs|sns)\.send\(\s*new\s+\w+Command\("), "an AWS SDK call", "aws"),
]

PY_N1_FIX = {
    "db": "rows = Model.objects.filter(id__in=ids)   # one query\nby_id = {r.id: r for r in rows}",
    "http": "# one batched request if the API has one; otherwise bound the fan-out:\n"
            "with ThreadPoolExecutor(max_workers=8) as pool:\n    results = list(pool.map(fetch_one, ids))",
    "aws": "resp = dynamodb.batch_get_item(RequestItems={table: {\"Keys\": keys}})   # up to 100 keys per call",
}

# ---------- pagination ----------

PAGINATION_TOKENS = re.compile(r"get_paginator|\.paginate\(|NextToken|nextToken|LastEvaluatedKey|ExclusiveStartKey|"
                               r"ContinuationToken|NextContinuationToken|NextMarker|\bMarker\b|StartingToken|"
                               r"PaginationConfig|IsTruncated|NextPageToken|nextPageToken|paginate[A-Z]\w*\(")
SINGLE_ITEM = re.compile(r"\b(Limit|MaxKeys|MaxResults|MaxItems|maxResults|PageSize)\s*[=:]\s*1\b")
# Single-item describes that aren't paginated in any common service.
NOT_PAGINATED = {"describe_table", "describe_time_to_live", "describe_continuous_backups", "describe_key",
                 "describe_secret", "describe_execution", "describe_state_machine", "describe_stream_summary",
                 "describe_cluster", "describe_db_cluster_snapshot_attributes", "describe_limits",
                 "describe_endpoints", "describe_global_table", "describe_repository", "describe_alarm_history"}
_PAGINATED: set[str] | None = None


def paginated_ops() -> set[str]:
    """snake_case names of every operation with a paginator in the installed botocore data (local files only)."""
    global _PAGINATED
    if _PAGINATED is None:
        ops: set[str] = set()
        try:
            from botocore.loaders import Loader
            loader = Loader()
            for svc in loader.list_available_services("paginators-1"):
                try:
                    model = loader.load_service_model(svc, "paginators-1")
                except Exception:   # noqa: BLE001
                    continue
                for op in model.get("pagination", {}):
                    ops.add(re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", op).lower())
        except Exception:   # noqa: BLE001 - botocore missing: fall back to name patterns
            ops = set()
        _PAGINATED = ops
    return _PAGINATED


def _is_paginated(op: str) -> bool:
    if op in NOT_PAGINATED:
        return False
    ops = paginated_ops()
    if ops:
        return op in ops
    return op.startswith(("list_", "describe_")) or op in ("scan", "query")


PY_PAGED_CALL = re.compile(r"\b(\w+(?:\.\w+)*)\.(list_\w+|describe_\w+|scan|query)\(")
TABLE_RECEIVER = re.compile(r"(table|ddb|dynamo\w*|client|_tbl)$", re.I)
PY_ORM_ALL = re.compile(r"\.objects\.all\(\)|\.objects\.filter\([^()]*\)\.(all|order_by)\(|"
                        r"\.query\([^()]*\)(\.\w+\([^()]*\))*\.all\(\)|\.scalars\(\)\.all\(\)")
PY_BOUNDED = re.compile(r"\[\s*\w*\s*:\s*\w+\s*\]|\.limit\(|paginat|Paginator|\.first\(\)|\[:\d+\]|\.iterator\(")
JS_LIST_COMMAND = re.compile(r"\bnew\s+((List|Scan|Query|Describe)\w*Command)\(")
JS_PRISMA_MANY = re.compile(r"\bprisma\.\w+\.findMany\(")

# ---------- timeouts ----------

PY_REQUESTS = re.compile(r"\brequests\.(get|post|put|patch|delete|head|options|request)\(")
PY_HTTPX_NONE = re.compile(r"\bhttpx\.(get|post|put|patch|delete|head|options|request|Client|AsyncClient)\(")
PY_URLOPEN = re.compile(r"\b(?:urllib\.request\.)?urlopen\(")
PY_BOTO_CLIENT = re.compile(r"\bboto3\.(client|resource)\(")
JS_FETCH = re.compile(r"(?<![\w.])fetch\(")
JS_AXIOS = re.compile(r"\baxios(?:\.(get|post|put|patch|delete|head|request))?\(")
JS_AXIOS_DEFAULT_TIMEOUT = re.compile(r"axios\.create\([^)]*timeout|axios\.defaults\.timeout|timeout\s*:")

# ---------- blocking ----------

PY_BLOCKING = [
    (re.compile(r"\btime\.sleep\("), "`time.sleep` blocks the event loop", "await asyncio.sleep(seconds)", True),
    (re.compile(r"\brequests\.(get|post|put|patch|delete|head|request)\("), "a synchronous `requests` call blocks "
     "the event loop", "async with httpx.AsyncClient(timeout=10) as client:\n    resp = await client.get(url)", True),
    (re.compile(r"\burlopen\("), "a synchronous `urlopen` blocks the event loop",
     "resp = await asyncio.to_thread(urlopen, url, timeout=10)", True),
    (re.compile(r"\bsubprocess\.(run|call|check_call|check_output)\("), "a synchronous subprocess blocks the event "
     "loop", "proc = await asyncio.create_subprocess_exec(...)", True),
    (re.compile(r"(?<![\w.])open\([^)]*\)\.read\(\)|\bwith\s+open\("), "a synchronous file read blocks the event loop",
     "data = await asyncio.to_thread(path.read_bytes)", False),
]
JS_BLOCKING = re.compile(r"\b(?:fs\.)?(readFileSync|writeFileSync|readdirSync|appendFileSync|execSync|spawnSync|"
                         r"execFileSync|copyFileSync)\(")


def _await_before(text: str, col: int) -> bool:
    return bool(re.search(r"\bawait\s+(\w+\.)*$", text[:col]))


class Scanner:
    def __init__(self, path: str, lang: str, lines: list[str], added: set[int]):
        self.path, self.lang, self.lines, self.added = path, lang, lines, added
        self.text = "\n".join(lines)
        self.funcs = functions(lang, lines)
        self.aws_file = bool(PY_AWS_FILE.search(self.text)) if lang == "python" else "@aws-sdk/" in self.text
        self.leads: list[PerfLead] = []

    def ref(self, line: int) -> str:
        return f"{self.path}:{line}"

    def func_text(self, f: Func) -> str:
        return "\n".join(self.lines[f.start - 1: f.end])

    def add(self, lead: PerfLead) -> None:
        if any(x.rule == lead.rule and x.line == lead.line for x in self.leads):
            return
        lead.evidence = lead.evidence or [self.ref(lead.line)]
        self.leads.append(lead)

    def scan(self) -> list[PerfLead]:
        for ln in sorted(self.added):
            if ln < 1 or ln > len(self.lines):
                continue
            raw = self.lines[ln - 1]
            if not raw.strip():
                continue
            code = strip_code(raw, self.lang)
            if not code.strip():
                continue
            encl = enclosing(self.funcs, ln)
            if not encl:
                continue          # module-level code: not a changed function
            if self.lang == "python":
                self._py(ln, raw, code, encl)
            else:
                self._js(ln, raw, code, encl)
        return self.leads

    # ---------- Python ----------

    def _py_db_call(self, code: str):
        for rx, what, kind in PY_CALLS:
            m = rx.search(code)
            if m:
                return m, what, kind
        if self.aws_file:
            m = PY_AWS_CALL.search(code)
            if m and not NOT_AWS_RECEIVER.search(m.group(1)):
                return m, f"an AWS `{m.group(2)}` call", "aws"
        return None

    def _py(self, ln: int, raw: str, code: str, encl: list[Func]) -> None:
        f = encl[0]
        sym = f.name
        handler = is_request_handler("python", self.path, encl, self.text)
        ftext = self.func_text(f)

        # N+1
        hit = self._py_db_call(code)
        if hit:
            m, what, kind = hit
            loop = python_loop(self.lines, ln, f)
            comp = python_comprehension_before(raw, m.start())
            if loop or comp:
                loop_ln = loop or ln
                fix = {"db": "Load them in one query before the loop, e.g. `Model.objects.filter(id__in=ids)` or "
                              "`WHERE id = ANY(%s)`.",
                       "http": "Use a batch endpoint if there is one, or run the requests concurrently with a bound.",
                       "aws": "Use a batch call (`batch_get_item`, `SendMessageBatch`) or fetch once outside the "
                              "loop."}[kind]
                self.add(PerfLead(
                    N1, self.path, ln, f"{what[0].upper()}{what[1:]} runs once per loop iteration in `{sym}`",
                    f"`{sym}` makes {what} inside the loop at line {loop_ln} "
                    f"(`{self.lines[loop_ln - 1].strip()[:80]}`), so N items cost N round trips. "
                    f"How large can the collection get? {fix}",
                    sym, "medium", 0.7, [self.ref(ln), self.ref(loop_ln)], PY_N1_FIX[kind],
                    "proven if the loop runs over an unbounded collection (all rows, a request payload)"))

        # pagination
        m = PY_PAGED_CALL.search(code)
        if m and self.aws_file and not NOT_AWS_RECEIVER.search(m.group(1)):
            recv, op = m.group(1), m.group(2)
            ok_receiver = op not in ("scan", "query") or TABLE_RECEIVER.search(recv)
            call = call_text(self.lines, ln, m.start())
            if ok_receiver and _is_paginated(op) and not PAGINATION_TOKENS.search(ftext) \
                    and not SINGLE_ITEM.search(call):
                if op in ("scan", "query"):
                    fix = (f"resp = {recv}.{op}(...)\nitems = resp[\"Items\"]\n"
                           f"while \"LastEvaluatedKey\" in resp:\n"
                           f"    resp = {recv}.{op}(..., ExclusiveStartKey=resp[\"LastEvaluatedKey\"])\n"
                           f"    items += resp[\"Items\"]")
                else:
                    fix = (f"paginator = {recv}.get_paginator(\"{op}\")\n"
                           f"for page in paginator.paginate(...):\n    ...")
                self.add(PerfLead(
                    PAGINATION, self.path, ln, f"`{op}` reads only the first page of results in `{sym}`",
                    f"`{recv}.{op}` returns one page (often 1,000 items or 1 MB) and this code doesn't follow "
                    f"the continuation token, so larger result sets are silently cut off. "
                    f"Can the result exceed one page? Use a paginator.",
                    sym, "medium", 0.75, [self.ref(ln)], fix,
                    "proven when the code clearly needs every item (counts, totals, deletes all)"))
        if PY_ORM_ALL.search(code) and handler and not PY_BOUNDED.search(ftext):
            self.add(PerfLead(
                PAGINATION, self.path, ln, f"Unbounded query on a request path in `{sym}`",
                f"`{sym}` handles a request and loads every row with no limit or pagination. "
                f"How big can this table get? Each request will read and serialize all of it.",
                sym, "medium", 0.65, [self.ref(ln)], "qs = Model.objects.all().order_by(\"id\")[offset:offset + limit]",
                "proven when the table grows with usage (users, events, orders)"))

        # timeouts
        m = PY_REQUESTS.search(code)
        if m:
            call = call_text(self.lines, ln, m.start())
            if "timeout" not in call:
                self.add(PerfLead(
                    TIMEOUT, self.path, ln, f"`requests.{m.group(1)}` has no timeout in `{sym}`",
                    "`requests` waits forever by default. If the other side stalls, this call holds the worker "
                    "(or Lambda) until it's killed. Pass an explicit timeout.",
                    sym, "medium", 0.8, [self.ref(ln)],
                    f"requests.{m.group(1)}(url, ..., timeout=(3.05, 10))",
                    "proven: requests has no default timeout"))
        m = PY_HTTPX_NONE.search(code)
        if m:
            call = call_text(self.lines, ln, m.start())
            if re.search(r"timeout\s*=\s*None", call):
                self.add(PerfLead(
                    TIMEOUT, self.path, ln, f"`httpx.{m.group(1)}` disables its timeout in `{sym}`",
                    "`timeout=None` turns off httpx's 5-second default, so a stalled server holds this call "
                    "forever.", sym, "medium", 0.8, [self.ref(ln)], "timeout=httpx.Timeout(10.0, connect=3.0)",
                    "proven: timeout=None disables it"))
        m = PY_URLOPEN.search(code)
        if m:
            call = call_text(self.lines, ln, m.start())
            if "timeout" not in call and top_level_args(call[call.find("urlopen"):]) < 3:
                self.add(PerfLead(
                    TIMEOUT, self.path, ln, f"`urlopen` has no timeout in `{sym}`",
                    "`urlopen` uses the global socket timeout, which is none by default, so a stalled server "
                    "blocks this call indefinitely.", sym, "medium", 0.75, [self.ref(ln)],
                    "urlopen(url, timeout=10)", "proven unless socket.setdefaulttimeout is set"))
        m = PY_BOTO_CLIENT.search(code)
        if m and handler:
            call = call_text(self.lines, ln, m.start())
            if "config" not in call and not re.search(r"connect_timeout|read_timeout", self.text):
                self.add(PerfLead(
                    TIMEOUT, self.path, ln, f"boto3 {m.group(1)} on a request path uses the 60 s default timeouts",
                    f"`{sym}` serves requests, and this boto3 {m.group(1)} has no `Config`, so each call can wait "
                    "60 s to read (plus retries) before failing. Is that acceptable for this path?",
                    sym, "low", 0.5, [self.ref(ln)],
                    "from botocore.config import Config\n"
                    "client = boto3.client(\"s3\", config=Config(connect_timeout=2, read_timeout=5, "
                    "retries={\"max_attempts\": 3}))", "rarely proven: depends on the latency budget"))

        # blocking in async
        if any(x.is_async for x in encl[:1]):
            for rx, what, fix, strong in PY_BLOCKING:
                m = rx.search(code)
                if m and not _await_before(code, m.start()) and "to_thread" not in code \
                        and "run_in_executor" not in code:
                    self.add(PerfLead(
                        BLOCKING, self.path, ln, f"Blocking call in async `{sym}`: {what.split(' blocks')[0]}",
                        f"`{sym}` is `async def`, and {what}: every other request on this worker waits until it "
                        "returns.", sym, "medium", 0.8 if strong else 0.55, [self.ref(ln)], fix,
                        "proven for time.sleep and sync network calls inside async def"))
                    break

    # ---------- JS / TS ----------

    def _js(self, ln: int, raw: str, code: str, encl: list[Func]) -> None:
        f = encl[0]
        sym = f.name if not f.name.startswith("<") else (next((x.name for x in encl if not x.name.startswith("<")),
                                                              None) or f.name)
        handler = is_request_handler("js", self.path, encl, self.text)
        ftext = self.func_text(encl[-1])

        for rx, what, kind in JS_CALLS:
            m = rx.search(code)
            if not m:
                continue
            loop = js_loop(self.lines, ln, m.start(), encl[-1])
            if loop:
                fix = {"db": "prisma.item.findMany({ where: { id: { in: ids } } })",
                       "http": "// batch the ids into one request, or bound the concurrency (p-limit)",
                       "aws": "// use a batch command (BatchGetItemCommand, SendMessageBatchCommand)"}[kind]
                self.add(PerfLead(
                    N1, self.path, ln, f"{what[0].upper()}{what[1:]} runs once per loop iteration in `{sym}`",
                    f"`{sym}` makes {what} inside the loop at line {loop} "
                    f"(`{self.lines[loop - 1].strip()[:80]}`), so N items cost N round trips. How large can the "
                    "collection get? Fetch them in one batched call instead.",
                    sym, "medium", 0.7, [self.ref(ln), self.ref(loop)], fix,
                    "proven if the loop runs over an unbounded collection"))
            break

        m = JS_LIST_COMMAND.search(code)
        if m and not PAGINATION_TOKENS.search(ftext) and not SINGLE_ITEM.search(call_text(self.lines, ln, m.start())):
            cmd = m.group(1)
            self.add(PerfLead(
                PAGINATION, self.path, ln, f"`{cmd}` reads only the first page of results in `{sym}`",
                f"`{cmd}` returns one page and this code doesn't follow the continuation token, so larger "
                "result sets are silently cut off. Can the result exceed one page?",
                sym, "medium", 0.75, [self.ref(ln)],
                f"for await (const page of paginate{cmd[:-7]}({{ client }}, input)) {{ ... }}",
                "proven when every item is needed"))
        m = JS_PRISMA_MANY.search(code)
        if m and handler:
            call = call_text(self.lines, ln, m.start())
            if "take" not in call and "cursor" not in call:
                self.add(PerfLead(
                    PAGINATION, self.path, ln, f"Unbounded `findMany` on a request path in `{sym}`",
                    f"`{sym}` handles a request and loads every matching row with no `take`. How big can this "
                    "table get?", sym, "medium", 0.65, [self.ref(ln)],
                    "prisma.item.findMany({ take: limit, skip: offset, orderBy: { id: \"asc\" } })",
                    "proven when the table grows with usage"))

        m = JS_FETCH.search(code)
        if m:
            call = call_text(self.lines, ln, m.start())
            if "signal" not in call and "timeout" not in call.lower():
                self.add(PerfLead(
                    TIMEOUT, self.path, ln, f"`fetch` has no timeout in `{sym}`",
                    "`fetch` has no default timeout: if the server stalls, this request (and the handler waiting "
                    "on it) hangs until the platform kills it. Pass an abort signal.",
                    sym, "medium", 0.75, [self.ref(ln)],
                    "await fetch(url, { signal: AbortSignal.timeout(5000) })",
                    "proven: fetch has no default timeout"))
        m = JS_AXIOS.search(code)
        if m and not m.group(0).startswith("axios.create"):
            call = call_text(self.lines, ln, m.start())
            if "timeout" not in call and not JS_AXIOS_DEFAULT_TIMEOUT.search(self.text):
                self.add(PerfLead(
                    TIMEOUT, self.path, ln, f"axios call has no timeout in `{sym}`",
                    "axios defaults to no timeout (`timeout: 0`), so a stalled server hangs this call.",
                    sym, "medium", 0.75, [self.ref(ln)], "axios.get(url, { timeout: 5000 })",
                    "proven unless axios defaults are set elsewhere"))

        m = JS_BLOCKING.search(code)
        if m and (handler or any(x.is_async for x in encl)):
            fn = m.group(1)
            fix = ("const data = await fs.promises.readFile(path)" if "read" in fn.lower()
                   else "const { stdout } = await promisify(execFile)(cmd, args)" if "exec" in fn.lower()
                   or "spawn" in fn.lower() else "await fs.promises.writeFile(path, data)")
            self.add(PerfLead(
                BLOCKING, self.path, ln, f"`{fn}` blocks the event loop in `{sym}`",
                f"`{sym}` runs on a request path, and `{fn}` stops the Node event loop until it finishes, so "
                "every other request waits. Use the async API.",
                sym, "medium", 0.75 if handler else 0.6, [self.ref(ln)], fix,
                "proven for exec/spawn and large or network file reads in a request handler"))


def scan(path: str, lang: str, lines: list[str], added: set[int]) -> list[PerfLead]:
    return Scanner(path, lang, lines, added).scan()
