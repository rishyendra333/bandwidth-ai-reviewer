"""The shared code graph (`bwr.code`): globs, tree-sitter extraction, arity adapters, resolution and walks."""

import pytest

from bwr.code.globs import match
from bwr.code.graph.extract import extract
from bwr.code.graph.params import python_mismatch
from bwr.code.graph.resolve import resolve
from bwr.code.graph.store import Graph
from bwr.code.graph.walk import walk_callers


@pytest.fixture(scope="module", autouse=True)
def grammars():
    import tree_sitter_language_pack as pack
    pack.download(["python", "javascript", "typescript", "go"])


# ---------- globs ----------

def test_globs():
    assert match("tests/test_x.py", ["**/tests/**"])
    assert match("a/b/c.min.js", ["**/*.min.js"])
    assert not match("app/x.py", ["*.py"])
    assert match("x.py", ["*.py"])
    assert match(".github/workflows/a.yml", [".github/**"])


# ---------- extraction ----------

PY = b'''import math
from app.pricing import message_cost as mc

@route("POST", "/v1/x")
def handler(req):
    return mc(req.text, plan="a")

class Pricing:
    def count(self, text: str) -> int:
        # a comment
        return math.ceil(len(text) / 153)

    @property
    def x(self):
        return self.count("a")

if True:
    def dup(): pass
else:
    def dup(): pass
'''


def test_python_extraction():
    r = extract("app/m.py", PY, "python", "o/r")
    syms = {s.qualname: s for s in r.syms}
    assert {"handler", "Pricing", "Pricing.count", "Pricing.x"} <= set(syms)
    assert syms["Pricing.count"].kind == "method"
    assert syms["handler"].is_entry, "route decorator marks an entry point"
    assert "@route" in syms["handler"].header_text, "decorators belong to the header"
    assert syms["Pricing.count"].params["positional"] == ["text"], "self is dropped"
    dups = [s for s in r.syms if s.qualname == "dup"]
    assert len(dups) == 2 and len({s.id for s in dups}) == 2, "repeated qualnames get distinct ids"
    refs = {(x.name, x.src.split(":")[-1]) for x in r.refs}
    assert ("route", "<module>") in refs, "decorator calls run at module level"
    assert ("mc", "handler") in refs
    count_ref = next(x for x in r.refs if x.name == "count")
    assert count_ref.receiver == "self"


def test_class_body_excludes_methods_and_comments():
    a = extract("m.py", b"class A:\n    def f(self):\n        return 1\n", "python", "o/r")
    b = extract("m.py", b"class A:\n    def f(self):\n        return 2  # changed\n", "python", "o/r")
    ha = {s.qualname: s for s in a.syms}
    hb = {s.qualname: s for s in b.syms}
    assert ha["A"].body_hash == hb["A"].body_hash, "editing a method doesn't change its class"
    assert ha["A.f"].body_hash != hb["A.f"].body_hash
    c = extract("m.py", b"class A:\n    def f(self):\n        # note\n        return 1\n", "python", "o/r")
    assert {s.qualname: s for s in c.syms}["A.f"].body_hash == ha["A.f"].body_hash, "comments are ignored"


def test_typescript_and_go_extraction():
    ts = extract("web/a.ts", b'import { f } from "./b";\nexport function g(x: number) { return f(x); }\n'
                 b'export const h = (y: number) => g(y) * 2;\n', "typescript", "o/r")
    names = {s.qualname for s in ts.syms}
    assert "g" in names
    assert any(x.name == "f" and x.src.endswith(":g") for x in ts.refs)
    go = extract("gw/a.go", b"package gw\nfunc (l *L) Allow(k string) error { return nil }\n"
                 b"func H(l *L) { _ = l.Allow(\"k\") }\n", "go", "o/r")
    assert {"Allow", "H"} <= {s.qualname for s in go.syms}
    allow_ref = next(x for x in go.refs if x.name == "Allow")
    assert allow_ref.receiver == "l" and allow_ref.src.endswith(":H")


def test_syntax_error_is_reported_not_raised():
    r = extract("bad.py", b"def f(:\n  pass\n", "python", "o/r")
    assert r.error == "syntax error" and not r.parsed


# ---------- python arity adapter ----------

@pytest.mark.parametrize("params,args,broken", [
    ({"positional": ["a", "b"], "required_positional": ["a", "b"], "kwonly_required": [], "kwonly": [],
      "star": False, "kwsplat": False}, {"npos": 1, "kw": [], "splat": False}, True),
    ({"positional": ["a", "b"], "required_positional": ["a"], "kwonly_required": [], "kwonly": [],
      "star": False, "kwsplat": False}, {"npos": 1, "kw": [], "splat": False}, False),
    ({"positional": ["a"], "required_positional": ["a"], "kwonly_required": [], "kwonly": [],
      "star": False, "kwsplat": False}, {"npos": 2, "kw": [], "splat": False}, True),
    ({"positional": ["a"], "required_positional": ["a"], "kwonly_required": [], "kwonly": [],
      "star": True, "kwsplat": False}, {"npos": 3, "kw": [], "splat": False}, False),
    ({"positional": ["a"], "required_positional": ["a"], "kwonly_required": ["k"], "kwonly": ["k"],
      "star": False, "kwsplat": False}, {"npos": 1, "kw": [], "splat": False}, True),
    ({"positional": ["a", "b"], "required_positional": ["a", "b"], "kwonly_required": [], "kwonly": [],
      "star": False, "kwsplat": False}, {"npos": 1, "kw": ["b"], "splat": False}, False),
    ({"positional": ["a"], "required_positional": ["a"], "kwonly_required": [], "kwonly": [],
      "star": False, "kwsplat": False}, {"npos": 0, "kw": [], "splat": True}, False),
    ({"positional": ["a"], "required_positional": ["a"], "kwonly_required": [], "kwonly": [],
      "star": False, "kwsplat": False}, {"npos": 1, "kw": ["zzz"], "splat": False}, True),
])
def test_python_mismatch(params, args, broken):
    assert bool(python_mismatch(params, args)) is broken


# ---------- resolution and walks ----------

def _graph(files: dict[str, bytes]) -> Graph:
    g = Graph()
    for path, src in files.items():
        lang = "python" if path.endswith(".py") else "go"
        r = extract(path, src, lang, "o/r")
        g.add_file(path, lang, r.parsed, r.error, r.import_lines)
        g.add_symbols(r.syms)
        g.add_refs(r.refs)
    g.commit()
    resolve(g)
    return g


def test_resolution_prefers_imported_definition():
    g = _graph({
        "app/sms.py": b"def send(): pass\n",
        "app/email.py": b"def send(): pass\n",
        "app/notify.py": b"from app.sms import send\ndef n():\n    send()\n",
        "app/other.py": b"def o(client):\n    client.send()\n",
    })
    callers = {c["src"]: c["confidence"] for c in g.callers_of("o/r:app/sms.py:send")}
    assert callers["o/r:app/notify.py:n"] == 1.0
    # client.send() on an unknown object: same folder, two candidates → low confidence, never used by rules
    assert callers.get("o/r:app/other.py:o", 0) <= 0.3
    assert "o/r:app/notify.py:n" not in {c["src"] for c in g.callers_of("o/r:app/email.py:send")}


def test_too_many_candidates_are_left_unresolved():
    files = {f"pkg{i}/m.py": b"def get(): pass\n" for i in range(10)}
    files["main.py"] = b"def run():\n    get()\n"
    g = _graph(files)
    assert g.db.execute("SELECT resolved FROM refs WHERE name='get'").fetchone()[0] == 0


def test_walk_handles_cycles_hubs_and_entry_points():
    g = _graph({
        "a.py": b"def a():\n    b()\ndef b():\n    a()\n    c()\ndef c(): pass\n",
        "h.py": b"from a import c\n" + b"".join(f"def u{i}():\n    c()\n".encode() for i in range(8)),
    })
    w = walk_callers(g, "o/r:a.py:a", 3, hub_threshold=20)
    assert [n.qualname for n in w.nodes] == ["b"], "cycle a↔b terminates"
    hub = walk_callers(g, "o/r:a.py:c", 3, hub_threshold=5)
    assert hub.hub and len([n for n in hub.nodes if n.hop == 1]) == 3, "hub shows 3 sample callers"
