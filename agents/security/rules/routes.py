"""security/endpoint-missing-auth: a route finder plus the repo's learned auth pattern.

Routes found:
  Python: Flask / FastAPI decorators (`@app.route`, `@bp.get`, `@router.post`, `api_route`), Django function views
          and class-based views in `views.py` / `views/`.
  JS/TS:  Express-style `app.get('/x', ...)` / `router.post(...)` on an `express()` / `Router()` object, NestJS
          `@Get()` / `@Post()` methods in a `@Controller`.
A route counts as authenticated if it carries an auth-looking decorator, guard, dependency or middleware, if its
router/blueprint/app applies one (`APIRouter(dependencies=...)`, `bp.before_request`, `router.use(requireAuth)`,
`app.use('/api', requireAuth, apiRouter)`, `APP_GUARD`, `LoginRequiredMiddleware`), or if its first lines check
the user (`if not current_user.is_authenticated`, `if (!req.user)`).

The repo's pattern is learned from the other routes of the same framework (at least 2, and at least 60% of them
authenticated) or taken from `repo_profile.auth_pattern`. Only new routes, or routes whose auth was removed in this
PR, become candidates. They are model-reviewed (not deterministic) and posted to the summary only.
"""

from __future__ import annotations

import fnmatch
import posixpath
import re
from collections import Counter
from dataclasses import dataclass, field

from .common import Source, call_args, lang_of, skipped_dir

RULE = "security/endpoint-missing-auth"

AUTH_ISH = re.compile(
    r"(?i)(login|logged_?in|auth|jwt|token|permission|perms?_required|requires?_(?:user|role|perm|scope|admin)|"
    r"protect|admin|current_?user|verify|guard|roles?\b|roles?_required|scopes|secur|signed_?in|authenticated|"
    r"is_?staff|superuser|ensure_?user|api_?key)")
PUBLIC_ISH = re.compile(r"(?i)\b(public|allow_?any|AllowAny|anonymous|no_?auth|skip_?auth|unauthenticated|"
                        r"login_not_required|IsPublic|SkipAuth)\b")
NOT_AUTH = re.compile(r"(?i)^(?:Throttler\w*|Rate\w*|Cache\w*|Logging\w*|cors|csrf_\w*|json\w*|bodyParser\w*|"
                      r"validate\w*|ValidationPipe|UsePipes|UseInterceptors|HttpCode|Header|Render|ApiTags|"
                      r"ApiOperation|ApiResponse|require_(?:http_methods|GET|POST|safe)|cache_page|vary_on_\w+)$")
DEFAULT_PUBLIC = re.compile(
    r"(?i)^/?(?:health\w*|ready\w*|readiness|live\w*|liveness|ping|status|version|login|logout|signin|signout|"
    r"sign-in|sign-up|signup|register|robots\.txt|favicon\.ico|\.well-known/.*|static/.*|public/.*|"
    r"(?:api/)?(?:v\d+/)?(?:auth|oauth)/(?:login|callback|token|signup|register|refresh)\w*)/?$")

HTTP = ("GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD")
MUTATING = {"POST", "PUT", "PATCH", "DELETE", "ANY"}


@dataclass
class Route:
    file: str
    framework: str                 # py | django | express | nest
    methods: list[str]
    path: str
    handler: str
    decl_line: int                 # the route decorator / call
    def_line: int                  # the handler definition (same as decl_line for Express)
    end_line: int
    auth: list[str] = field(default_factory=list)
    public: bool = False
    obj: str = ""                  # app / router / blueprint variable

    @property
    def keys(self) -> list[str]:
        if self.framework == "django" and not self.path.startswith("/"):
            return [f"view {self.handler}"]
        return [f"{m} {self.path}" for m in self.methods]

    @property
    def family(self) -> str:
        return self.framework

    @property
    def authed(self) -> bool:
        return bool(self.auth)


def _names(text: str) -> list[str]:
    return re.findall(r"[A-Za-z_$][\w$]*", text)


def _auth_names(text: str, extra: set[str]) -> list[str]:
    out = []
    for name in _names(text):
        if NOT_AUTH.match(name) or PUBLIC_ISH.search(name):
            continue
        if AUTH_ISH.search(name) or name in extra:
            out.append(name)
    return out


def _join(prefix: str, path: str) -> str:
    p = "/" + "/".join(x.strip("/") for x in (prefix, path) if x and x.strip("/"))
    return p if p != "" else "/"


# ---------------------------------------------------------------- Python


PY_ROUTE = re.compile(r"^@\s*(?P<obj>[\w.]+)\.(?P<m>route|api_route|get|post|put|patch|delete|options|head|websocket)"
                      r"\s*\(\s*(?:(?:path|rule)\s*=\s*)?[rf]?(?P<q>['\"])(?P<path>[^'\"]*)(?P=q)")
PY_DEF = re.compile(r"^(?P<ind>\s*)(?:async\s+)?def\s+(?P<name>\w+)\s*\(")
PY_CLASS = re.compile(r"^class\s+(?P<name>\w+)\s*(?:\((?P<bases>[^)]*)\))?\s*:")
DJANGO_VIEW_BASE = re.compile(r"(?:View|ViewSet|APIView|Mixin)\b")


def _decorator_index(src: Source) -> dict[int, tuple[int, str]]:
    """end line → (start line, text) for every decorator, each possibly spanning lines."""
    out: dict[int, tuple[int, str]] = {}
    for n in range(1, len(src.lines) + 1):
        if src.line(n).lstrip().startswith("@"):
            text, end = src.window(n, 12)
            out[end] = (n, text.strip())
    return out


def _decorators_above(src: Source, def_line: int, index: dict[int, tuple[int, str]]) -> list[tuple[int, str]]:
    """(line, text) of the decorators directly above a def/class, top first."""
    out: list[tuple[int, str]] = []
    k = def_line - 1
    while k >= 1:
        if src.line(k).lstrip().startswith("#"):
            k -= 1
            continue
        hit = index.get(k)
        if not hit:
            break
        out.append(hit)
        k = hit[0] - 1
    return list(reversed(out))


def _py_block_end(src: Source, def_line: int, indent: int) -> int:
    end = def_line
    for k in range(def_line + 1, len(src.lines) + 1):
        s = src.line(k)
        if not s.strip():
            continue
        ind = len(s) - len(s.lstrip())
        if ind <= indent and not s.lstrip().startswith((")", "]")):
            break
        end = k
    return end


BODY_CHECK_PY = re.compile(r"(?i)(?:current_user\.is_authenticated|request\.user\.is_authenticated|abort\(\s*40[13]|"
                           r"status_code\s*=\s*40[13]|HTTP_40[13]|\b(?:require|check|verify|ensure)_\w*"
                           r"(?:auth|login|token|user|session|admin|perm)\w*\s*\()")


def parse_python(src: Source, extra: set[str], text: str) -> list[Route]:
    routes: list[Route] = []
    is_django_views = posixpath.basename(src.path) == "views.py" or "/views/" in "/" + src.path
    # router-level auth: APIRouter(dependencies=[Depends(auth)]), FastAPI(dependencies=...), bp.before_request
    router_auth: dict[str, list[str]] = {}
    for m in re.finditer(r"(?m)^(\w+)\s*=\s*(?:fastapi\.)?(?:APIRouter|FastAPI)\s*\(", text):
        n = text.count("\n", 0, m.start()) + 1
        win, _ = src.window(n, 20)
        dm = re.search(r"dependencies\s*=\s*\[(.*?)\]", win, re.S)
        if dm and _auth_names(dm.group(1), extra):
            router_auth[m.group(1)] = [f"dependencies={_auth_names(dm.group(1), extra)[0]}"]
    for m in re.finditer(r"(?m)^@\s*(\w+)\.before_(?:app_)?request\b", text):
        n = text.count("\n", 0, m.start()) + 1
        body = "\n".join(src.line(k) for k in range(n, min(len(src.lines), n + 20) + 1))
        if BODY_CHECK_PY.search(body) or (re.search(r"\babort\(|\bredirect\(", body) and _auth_names(body, extra)):
            router_auth.setdefault(m.group(1), ["before_request"])
    for m in re.finditer(r"(?m)^(\w+)\.before_(?:app_)?request\s*\(\s*(\w+)\s*\)", text):
        if AUTH_ISH.search(m.group(2)) or m.group(2) in extra:
            router_auth.setdefault(m.group(1), [f"before_request({m.group(2)})"])

    index = _decorator_index(src)
    for n in range(1, len(src.lines) + 1):
        line = src.line(n)
        dm = PY_DEF.match(line)
        cm = PY_CLASS.match(line)
        if not dm and not cm:
            continue
        decos = _decorators_above(src, n, index)
        route_decos = [(k, d) for k, d in decos if PY_ROUTE.match(d)]
        if dm:
            indent = len(dm.group("ind"))
            end = _py_block_end(src, n, indent)
            name = dm.group("name")
        else:
            indent, end, name = 0, _py_block_end(src, n, 0), cm.group("name")
        if route_decos:
            k0, d0 = route_decos[0]
            rm = PY_ROUTE.match(d0)
            obj, verb, path = rm.group("obj"), rm.group("m"), rm.group("path")
            if verb in ("route", "api_route"):
                mm = re.search(r"methods\s*=\s*[\[(]([^\])]*)", d0)
                methods = [x.upper() for x in re.findall(r"['\"](\w+)['\"]", mm.group(1))] if mm else ["GET"]
            elif verb == "websocket":
                methods = ["GET"]
            else:
                methods = [verb.upper()]
            auth: list[str] = []
            public = False
            for k, d in decos:
                if (k, d) in route_decos:
                    dep = re.search(r"dependencies\s*=\s*\[(.*?)\]", d, re.S)
                    if dep:
                        auth += [f"Depends({x})" for x in _auth_names(dep.group(1), extra) if x != "Depends"]
                    continue
                dname = re.match(r"@\s*([\w.]+)", d).group(1)
                last = dname.split(".")[-1]
                if PUBLIC_ISH.search(dname):
                    public = True
                elif not NOT_AUTH.match(last) and (AUTH_ISH.search(dname) or last in extra or dname in extra):
                    auth.append("@" + dname)
            sig, _ = src.window(n, 15)
            for dm2 in re.finditer(r"\b(?:Depends|Security)\s*\(\s*([\w.]+)", sig):
                nm = dm2.group(1)
                if AUTH_ISH.search(nm) or nm.split(".")[-1] in extra:
                    auth.append(f"Depends({nm})")
            auth += router_auth.get(obj, [])
            body = "\n".join(src.line(k) for k in range(n + 1, min(end, n + 10) + 1))
            if not auth and BODY_CHECK_PY.search(body):
                auth.append("body check")
            routes.append(Route(src.path, "py", methods, _join("", path), name, k0, n, end, auth, public, obj))
        elif is_django_views and indent == 0:
            if dm and not re.match(r"\s*(?:async\s+)?def\s+\w+\s*\(\s*request\b", line):
                continue
            if cm and not DJANGO_VIEW_BASE.search(cm.group("bases") or ""):
                continue
            auth, public = [], False
            for _k, d in decos:
                if PUBLIC_ISH.search(d):
                    public = True
                elif not NOT_AUTH.match(re.match(r"@\s*([\w.]+)", d).group(1).split(".")[-1]) and \
                        _auth_names(d.split("(", 1)[0] if "method_decorator" not in d else d, extra):
                    auth.append(d.split("(", 1)[0] if "method_decorator" not in d else d[:60])
            if cm:
                bases = cm.group("bases") or ""
                auth += [b for b in _auth_names(bases, extra)]
                body = "\n".join(src.line(k) for k in range(n + 1, end + 1))
                pc = re.search(r"permission_classes\s*=\s*[\[(]([^\])]*)", body)
                if pc:
                    if PUBLIC_ISH.search(pc.group(1)):
                        public = True
                    auth += [f"permission_classes={x}" for x in _auth_names(pc.group(1), extra)]
            else:
                body = "\n".join(src.line(k) for k in range(n + 1, min(end, n + 10) + 1))
                if not auth and BODY_CHECK_PY.search(body):
                    auth.append("body check")
            routes.append(Route(src.path, "django", ["ANY"], name, name, decos[0][0] if decos else n, n, end,
                                auth, public, ""))
    return routes


# ---------------------------------------------------------------- JS / TS


JS_ROUTE = re.compile(r"(?<![\w$.])(?P<obj>[A-Za-z_$][\w$]*)\.(?P<m>get|post|put|patch|delete|all|options|head)\s*\(\s*"
                      r"(?P<q>['\"`])(?P<path>[^'\"`]*)(?P=q)")
NEST_ROUTE = re.compile(r"^\s*@(?P<m>Get|Post|Put|Patch|Delete|All|Options|Head)\s*\(\s*(?:(?P<q>['\"`])(?P<path>[^'\"`]*)"
                        r"(?P=q))?")
NEST_CONTROLLER = re.compile(r"^\s*@Controller\s*\(\s*(?:\{[^}]*path\s*:\s*)?(?:(?P<q>['\"`])(?P<path>[^'\"`]*)(?P=q))?")
HANDLER_START = re.compile(r"^\s*(?:async\s+)?(?:function\b|\(|[A-Za-z_$][\w$]*\s*=>)")
BODY_CHECK_JS = re.compile(r"req\.(?:user|isAuthenticated|auth|session\.user)\b|\b(?:verify|check|require|ensure)\w*"
                           r"(?:Auth|Token|Jwt|Session|User|Login)\w*\s*\(|status\(\s*40[13]\s*\)|sendStatus\(\s*40[13]")


def _router_objects(text: str) -> set[str]:
    objs = set(re.findall(r"(?:const|let|var)?\s*([A-Za-z_$][\w$]*)\s*(?::\s*[\w.<>]+)?\s*=\s*(?:await\s+)?"
                          r"(?:express\s*\(|express\.Router\s*\(|Router\s*\(|new\s+Router\s*\(|new\s+Hono\b|"
                          r"fastify\s*\(|Fastify\s*\(|new\s+Koa\b|createRouter\s*\()", text))
    if re.search(r"\(\s*req\s*,\s*res\b", text) or "express" in text:
        objs |= {"app", "router", "api", "server", "routes"} & set(re.findall(r"\b(\w+)\.(?:get|post|put|patch|delete)\(",
                                                                               text))
    return objs


def parse_js(src: Source, extra: set[str], text: str) -> list[Route]:
    routes: list[Route] = []
    objs = _router_objects(text)
    # router.use(requireAuth) before a route covers that router's later routes
    uses: list[tuple[int, str, list[str]]] = []
    for m in re.finditer(r"(?<![\w$.])([A-Za-z_$][\w$]*)\.use\s*\(", text):
        n = text.count("\n", 0, m.start()) + 1
        win, _ = src.window(n, 10)
        off = win.find(m.group(0))
        args = call_args(win, off + len(m.group(0)) - 1) or []
        mids = [a for a in args if not re.match(r"['\"`]", a)]
        names = [x for a in mids for x in _auth_names(a.split("(")[0], extra)]
        if names and (not args or not re.match(r"['\"`]", args[0]) or len(args) >= 2):
            if not re.match(r"['\"`]", args[0] if args else ""):
                uses.append((n, m.group(1), names))
    for n in range(1, len(src.lines) + 1):
        if src.is_comment(n):
            continue
        code = src.code(n)
        m = JS_ROUTE.search(code)
        if m and m.group("obj") in objs:
            win, end = src.window(n, 40)
            off = win.find(m.group(0))
            args = call_args(win, off + win[off:].find("(")) if off >= 0 else None
            if not args or len(args) < 2:
                continue
            handler = args[-1]
            if not (HANDLER_START.match(handler) or re.fullmatch(r"[\w$.]+", handler)):
                continue
            auth: list[str] = []
            for a in args[1:-1]:
                head = a.strip().lstrip("[").split("(")[0]
                for nm in _auth_names(a if a.strip().startswith("[") else head, extra):
                    auth.append(nm)
            auth += [nm for (k, o, names) in uses if o == m.group("obj") and k < n for nm in names]
            body = "\n".join(src.line(k) for k in range(n, min(end, n + 10) + 1))
            if not auth and BODY_CHECK_JS.search(body):
                auth.append("body check")
            name = re.fullmatch(r"[\w$.]+", handler.strip()) and handler.strip() or f"handler@{n}"
            routes.append(Route(src.path, "express", [m.group("m").upper().replace("ALL", "ANY")], _join("", m.group("path")),
                                name, n, n, end, auth, False, m.group("obj")))
    # NestJS
    if "@Controller" in text:
        prefix, class_auth, class_public, class_line = "", [], False, 0
        pending: list[tuple[int, str]] = []
        for n in range(1, len(src.lines) + 1):
            line = src.line(n)
            s = line.strip()
            cm = NEST_CONTROLLER.match(line)
            if cm:
                prefix = cm.group("path") or ""
                class_auth, class_public, class_line = [], False, n
                pending = []
                continue
            if s.startswith("@"):
                pending.append((n, s))
                continue
            if re.match(r"(?:export\s+)?(?:default\s+)?class\s+\w+", s):
                for _k, d in pending:
                    if PUBLIC_ISH.search(d):
                        class_public = True
                    elif d.startswith("@UseGuards") or not NOT_AUTH.match(d[1:].split("(")[0]):
                        names = _auth_names(d[1:] if not d.startswith("@UseGuards") else d[len("@UseGuards"):], extra)
                        names = [x for x in names if x not in ("UseGuards",)]
                        if d.startswith("@UseGuards") or AUTH_ISH.search(d[1:].split("(")[0]):
                            class_auth += names or ([d.split("(")[0]] if not d.startswith("@UseGuards") else [])
                pending = []
                continue
            if pending and re.match(r"(?:public\s+|private\s+|protected\s+)?(?:async\s+)?[A-Za-z_$][\w$]*\s*\(", s):
                route_d = next(((k, d) for k, d in pending if NEST_ROUTE.match(d)), None)
                if route_d and class_line:
                    rm = NEST_ROUTE.match(route_d[1])
                    auth, public = list(class_auth), class_public
                    for _k, d in pending:
                        if PUBLIC_ISH.search(d):
                            public = True
                        elif d.startswith("@UseGuards"):
                            auth += [x for x in _auth_names(d[len("@UseGuards"):], extra)] or []
                        elif not NEST_ROUTE.match(d) and not NOT_AUTH.match(d[1:].split("(")[0]) and \
                                AUTH_ISH.search(d[1:].split("(")[0]):
                            auth.append(d.split("(")[0])
                    name = re.match(r"(?:public\s+|private\s+|protected\s+)?(?:async\s+)?([A-Za-z_$][\w$]*)", s).group(1)
                    end = n
                    for k in range(n + 1, min(len(src.lines), n + 200) + 1):
                        if NEST_ROUTE.match(src.line(k)) or src.line(k).strip().startswith("@"):
                            break
                        end = k
                    routes.append(Route(src.path, "nest", [rm.group("m").upper().replace("ALL", "ANY")],
                                        _join(prefix, rm.group("path") or ""), name, route_d[0], n, end, auth, public,
                                        "controller"))
                pending = []
            elif s and not s.startswith(("//", "*", "/*")):
                pending = [] if not s.startswith(")") else pending
    return routes


# ---------------------------------------------------------------- repo level


@dataclass
class Globals:
    express_global: list[str] = field(default_factory=list)   # app.use(requireAuth) with no path
    mounted: dict[str, list[str]] = field(default_factory=dict)  # import-spec basename → auth middleware
    nest_global: bool = False
    django_global: bool = False
    drf_default_auth: bool = False


def repo_globals(texts: dict[str, str], extra: set[str]) -> Globals:
    g = Globals()
    for path, text in texts.items():
        lang = lang_of(path)
        if lang == "js":
            if re.search(r"APP_GUARD|useGlobalGuards\s*\(", text) and _auth_names(
                    " ".join(re.findall(r"(?:useClass\s*:\s*|useGlobalGuards\s*\()\s*(?:new\s+)?([\w$]+)", text)),
                    extra):
                g.nest_global = True
            if re.search(r"express\s*\(", text):
                for m in re.finditer(r"(?<![\w$.])\w+\.use\s*\(\s*([A-Za-z_$][\w$.]*)\s*(?:\(\s*\))?\s*\)", text):
                    names = _auth_names(m.group(1), extra)
                    if names:
                        g.express_global += names
            imports = dict(re.findall(r"(?:const|let|var|import)\s+([A-Za-z_$][\w$]*)\s*(?:=\s*require\s*\(|from)\s*"
                                      r"['\"]([^'\"]+)['\"]", text))
            for m in re.finditer(r"\.use\s*\(\s*['\"`][^'\"`]*['\"`]\s*,([^;]*?)\)\s*;?\s*$", text, re.M):
                parts = [p.strip() for p in m.group(1).split(",") if p.strip()]
                if len(parts) < 2:
                    continue
                names = [x for p in parts[:-1] for x in _auth_names(p.split("(")[0], extra)]
                target = parts[-1].split(".")[0]
                if names and target in imports:
                    base = posixpath.basename(imports[target]).split(".")[0]
                    g.mounted.setdefault(base, []).extend(names)
        elif lang == "python" and posixpath.basename(path).startswith("settings"):
            if "LoginRequiredMiddleware" in text:
                g.django_global = True
            dp = re.search(r"DEFAULT_PERMISSION_CLASSES['\"]\s*:\s*[\[(]([^\])]*)", text)
            if dp and "IsAuthenticated" in dp.group(1) or (dp and _auth_names(dp.group(1), extra)):
                g.drf_default_auth = True
    return g


def apply_globals(routes: list[Route], g: Globals) -> None:
    for r in routes:
        if r.auth or r.public:
            continue
        if r.framework == "express":
            stem = posixpath.basename(r.file).split(".")[0]
            parent = posixpath.basename(posixpath.dirname(r.file))
            if g.express_global:
                r.auth.append(g.express_global[0] + " (app-wide)")
            elif stem in g.mounted or (stem == "index" and parent in g.mounted):
                r.auth.append(g.mounted.get(stem, g.mounted.get(parent, ["mounted"]))[0] + " (mounted)")
        elif r.framework == "nest" and g.nest_global:
            r.auth.append("APP_GUARD (global)")
        elif r.framework == "django" and (g.django_global or (g.drf_default_auth and r.handler[:1].isupper())):
            r.auth.append("global middleware" if g.django_global else "DEFAULT_PERMISSION_CLASSES")


def parse(src: Source, extra: set[str]) -> list[Route]:
    text = "\n".join(src.lines)
    if src.lang == "python":
        return parse_python(src, extra, text)
    return parse_js(src, extra, text)


def interesting(path: str, text: str) -> bool:
    if skipped_dir(path):
        return False
    if lang_of(path) == "python":
        return "@" in text or "views" in path or "settings" in path or "urls" in path
    return any(t in text for t in (".get(", ".post(", ".put(", ".patch(", ".delete(", ".all(", "@Controller",
                                   ".use(", "APP_GUARD"))


def django_paths(texts: dict[str, str]) -> dict[str, tuple[str, list[str]]]:
    """view name → (url path, auth wrappers) from urls.py files."""
    out: dict[str, tuple[str, list[str]]] = {}
    for path, text in texts.items():
        if posixpath.basename(path) != "urls.py":
            continue
        for m in re.finditer(r"(?:re_)?path\s*\(\s*r?['\"]([^'\"]*)['\"]\s*,\s*([^\n]*)", text):
            rest = m.group(2)
            wrap = re.findall(r"(\w+)\s*\(", rest)
            view = re.search(r"(?:views\.)?(\w+)(?:\.as_view\s*\(\s*\))?\s*[,)]", rest.replace("login_required(", ""))
            if not view:
                continue
            auth = [w for w in wrap if AUTH_ISH.search(w) and w != "as_view"]
            out[view.group(1)] = ("/" + m.group(1).lstrip("^").rstrip("$"), auth)
    return out


def auth_markers_from_profile(pattern) -> set[str]:
    """Identifiers from `repo_profile.auth_pattern` (a string, list or dict), e.g. `@login_required`."""
    texts: list[str] = []

    def walk(v):
        if isinstance(v, str):
            texts.append(v)
        elif isinstance(v, dict):
            for k, x in v.items():
                if str(k).lower() in ("public", "public_routes", "exempt", "examples"):
                    continue
                walk(x)
        elif isinstance(v, (list, tuple)):
            for x in v:
                walk(x)
    walk(pattern)
    stop = {"Depends", "Security", "app", "router", "use", "the", "and", "with", "route", "routes", "decorator",
            "middleware", "on", "all", "every", "UseGuards", "self", "def", "async", "function", "used", "uses"}
    out: set[str] = set()
    for t in texts:
        for name in re.findall(r"[A-Za-z_$][\w$]*", t):
            if name in stop or len(name) < 4:
                continue
            if AUTH_ISH.search(name) or not re.search(r"\s", t.strip()):
                out.add(name)
    return out


def profile_public(pattern) -> list[str]:
    if isinstance(pattern, dict):
        for k in ("public", "public_routes", "exempt"):
            v = pattern.get(k)
            if isinstance(v, list):
                return [str(x) for x in v]
    return []


def is_public_route(route: Route, public: list[str]) -> bool:
    for entry in public:
        e = str(entry).strip()
        if not e:
            continue
        parts = e.split(None, 1)
        if len(parts) == 2 and parts[0].upper() in HTTP + ("ANY", "*"):
            method, pat = parts[0].upper(), parts[1]
        else:
            method, pat = "*", e
        pat = "/" + pat.strip("/") if pat not in ("*", "/") else pat
        path = route.path if route.path.startswith("/") else "/" + route.path
        if fnmatch.fnmatch(path.rstrip("/") or "/", pat.rstrip("/") or "/") or fnmatch.fnmatch(route.handler, e):
            if method in ("*", "ANY") or "ANY" in route.methods or method in route.methods:
                return True
    return False


def default_public(route: Route) -> bool:
    p = route.path.strip("/")
    if route.framework == "django":
        p = p or route.handler
        return bool(DEFAULT_PUBLIC.match(p) or DEFAULT_PUBLIC.match(route.handler))
    return bool(DEFAULT_PUBLIC.match(p))


def pattern_summary(others: list[Route]) -> tuple[float, str | None, Route | None]:
    """(share authenticated, most common marker, an example authenticated route)."""
    if not others:
        return 0.0, None, None
    authed = [r for r in others if r.auth]
    c = Counter(a.split(" (")[0] for r in authed for a in r.auth[:1])
    marker = c.most_common(1)[0][0] if c else None
    example = next((r for r in authed if r.auth and r.auth[0].split(" (")[0] == marker), authed[0] if authed else None)
    return len(authed) / len(others), marker, example
