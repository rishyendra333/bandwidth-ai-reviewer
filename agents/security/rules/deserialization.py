"""security/unsafe-deserialization: loaders and evaluators that run code from their input.

Python: `pickle`/`cPickle`/`dill` `.load(s)`, `pandas.read_pickle`, `yaml.load`/`load_all` without a safe Loader,
`yaml.unsafe_load`, `marshal.load(s)`, `shelve.open`, `jsonpickle.decode`, `eval`/`exec` on a non-literal.
JS/TS: `node-serialize` `unserialize`, `vm.runInNewContext`/`runInThisContext`/`runInContext`/`new vm.Script`,
`eval` and `new Function` on a non-literal.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from bwr.models import Candidate

from .common import REQUEST_ISH, Source, call_args, is_plain_literal

RULE = "security/unsafe-deserialization"

PICKLE_EX = ("A pickle whose `__reduce__` returns `(os.system, ('id',))` runs `id` on the server the moment it is "
             "loaded.")
YAML_EX = 'The document `!!python/object/apply:os.system ["id"]` runs `id` when loaded.'
EVAL_PY_EX = "The input `__import__('os').system('id')` runs a shell command."
NODE_SER_EX = ('The JSON `{"x":"_$$ND_FUNC$$_function(){require(\'child_process\').exec(\'id\')}()"}` runs `id` '
               "when unserialized.")
VM_EX = ("The input `this.constructor.constructor('return process')().mainModule.require('child_process')"
         ".execSync('id')` escapes the vm context.")
EVAL_JS_EX = "The input `require('child_process').execSync('id')` runs a shell command."


@dataclass
class Pattern:
    name: str
    lang: str
    regex: re.Pattern
    confidence: float
    example: str
    fix: str | None
    needs_input: bool = False          # only when the argument isn't a plain literal


PATTERNS = [
    Pattern("pickle", "python", re.compile(r"(?<![\w.])(?:c?[pP]ickle|_pickle|dill|cloudpickle)\.(?:loads?|Unpickler)\s*\("),
            0.86, PICKLE_EX, "data = json.loads(raw)  # or verify an HMAC signature before unpickling"),
    Pattern("pandas.read_pickle", "python", re.compile(r"(?<![\w])(?:pd|pandas)\.read_pickle\s*\("), 0.8, PICKLE_EX,
            "df = pd.read_parquet(path)  # a format that can't carry code"),
    Pattern("yaml.load", "python", re.compile(r"(?<![\w.])yaml\.(?:load|load_all)\s*\("), 0.88, YAML_EX,
            "data = yaml.safe_load(stream)"),
    Pattern("yaml.unsafe_load", "python", re.compile(r"(?<![\w.])yaml\.(?:unsafe_load|unsafe_load_all)\s*\("), 0.9,
            YAML_EX, "data = yaml.safe_load(stream)"),
    Pattern("marshal", "python", re.compile(r"(?<![\w.])marshal\.loads?\s*\("), 0.85, PICKLE_EX.replace("pickle", "marshal blob"),
            "data = json.loads(raw)"),
    Pattern("shelve", "python", re.compile(r"(?<![\w.])shelve\.open\s*\("), 0.75, PICKLE_EX.replace("A pickle", "A shelf entry"),
            "store data as JSON or in a database instead of a shelf an attacker can write", needs_input=True),
    Pattern("jsonpickle", "python", re.compile(r"(?<![\w.])jsonpickle\.(?:decode|loads)\s*\("), 0.88,
            'The JSON `{"py/reduce": [{"py/function": "os.system"}, {"py/tuple": ["id"]}]}` runs `id`.',
            "data = json.loads(raw)"),
    Pattern("eval", "python", re.compile(r"(?<![\w.$])(?:eval|exec)\s*\("), 0.8, EVAL_PY_EX,
            "value = ast.literal_eval(text)  # literals only", needs_input=True),
    Pattern("node-serialize", "js", re.compile(r"(?<![\w$])(?:[\w$]+\.)?unserialize\s*\("), 0.9, NODE_SER_EX,
            "const data = JSON.parse(raw);"),
    Pattern("vm", "js", re.compile(r"(?<![\w$])vm\.(?:runInNewContext|runInThisContext|runInContext|compileFunction)\s*\(|"
                                   r"new\s+vm\.Script\s*\("), 0.82, VM_EX,
            "parse the input as data (JSON.parse) instead of running it; vm is not a security boundary",
            needs_input=True),
    Pattern("eval", "js", re.compile(r"(?<![\w$.])eval\s*\(|\bnew\s+Function\s*\("), 0.8, EVAL_JS_EX,
            "const value = JSON.parse(text);", needs_input=True),
]

SAFE_LOADER = re.compile(r"(?:Loader\s*=\s*)?(?:yaml\.)?(?:C?SafeLoader|BaseLoader|FullLoader)\b")


def scan(src: Source) -> list[Candidate]:
    out: list[Candidate] = []
    text_all = "\n".join(src.lines)
    node_serialize = src.lang == "js" and "node-serialize" in text_all
    for n in sorted(src.added):
        if n > len(src.lines) or src.is_comment(n):
            continue
        code = src.code(n)
        for p in PATTERNS:
            if p.lang != src.lang:
                continue
            if p.name == "node-serialize" and not node_serialize:
                continue
            m = p.regex.search(code)
            if not m:
                continue
            window, _end = src.window(n)
            off = window.find(code[m.start():m.end()])
            args = call_args(window, off + (m.end() - m.start()) - 1) if off >= 0 else None
            args = args or []
            if p.name == "yaml.load" and any(SAFE_LOADER.search(a) for a in args[1:]):
                continue
            if p.needs_input and (not args or is_plain_literal(args[0], src.lang)):
                continue
            if p.name == "pickle" and args and is_plain_literal(args[0], src.lang):
                continue
            arg = (args[0] if args else "").strip()
            tainted = bool(REQUEST_ISH.search(arg))
            confidence = min(0.95, p.confidence + (0.07 if tainted else 0.0)) - (0.2 if src.is_test else 0.0)
            severity = "critical" if tainted and p.name not in ("shelve",) else "high"
            call = code[m.start():m.end()].strip().rstrip("(").strip()
            shown = arg[:50] or "its input"
            title = f"`{call}` on {('request data' if tainted else f'`{shown}`')} can run attacker code"
            body = (f"Line {n} passes `{shown}` to `{call}`, which can execute code embedded in its input. If an "
                    "attacker controls or can tamper with that data, they get code execution on the server. "
                    + (f"Fix: `{p.fix}`." if "(" in p.fix else f"Fix: {p.fix}."))
            suggestion = None
            if p.name == "yaml.load" and len(args) == 1 and code.count("yaml.load(") == 1 and _end == n:
                suggestion = src.line(n).replace("yaml.load(", "yaml.safe_load(", 1)
            detail = (f"`{call}` at {src.path}:{n} with argument `{shown}`"
                      + (" (looks like request data)" if tainted else "")
                      + ". Confirm if the data can come from outside the trust boundary; demote if it's a trusted "
                      "local file the app itself wrote, or a constant.")
            quote = src.quote(n)
            out.append(Candidate(
                rule=RULE, file=src.path, line=n, title=title, detail=detail, deterministic=True, severity=severity,
                confidence=round(confidence, 2), evidence=[f"{src.path}:{n}"],
                data={"body": body, "possible_fix": p.fix if "(" in p.fix else None, "example": p.example,
                      "suggestion": suggestion, "quotes": [quote] if quote else [], "kind": p.name}))
            break
    return out
