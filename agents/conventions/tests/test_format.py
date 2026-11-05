"""conventions.md parsing and rendering."""


def test_parse_heading_format(cmd, conv):
    parsed = cmd.parse_conventions(conv)
    assert [r.id for r in parsed.rules] == ["C-01", "C-02"]
    c1, c2 = parsed.rules
    assert c1.title == "Use the shared HTTP client"
    assert c1.applies_to == ["src/**/*.py"]
    assert c1.pattern == r"\brequests\.get\("
    assert c1.severity == "medium"
    assert c1.good == "http.get(url)"
    assert "retries and timeouts" in c1.description
    assert "Applies to" not in c1.description
    assert c2.severity == "medium"                       # "high" is clamped: conventions are never high
    assert any("never high" in p for p in parsed.problems)


def test_parse_lenient_variants(cmd):
    text = """Intro text that isn't a rule.

## API rules

- **C-3: No raw SQL in handlers**
  Use the query builder.
  **Applies to:** `app/handlers/**`, `app/views/*.py`
  Pattern: /cursor\\.execute\\(/
  Severity: Low
1. C-10 Prefer dataclasses
   Bad: `class P: pass`
   Good: `@dataclass class P: ...`
* [C-11] - Name tests after behavior
"""
    rules = cmd.parse_conventions(text).by_id()
    assert set(rules) == {"C-03", "C-10", "C-11"}
    assert rules["C-03"].title == "No raw SQL in handlers"
    assert rules["C-03"].applies_to == ["app/handlers/**", "app/views/*.py"]
    assert rules["C-03"].pattern == r"cursor\.execute\("
    assert rules["C-03"].severity == "low"
    assert rules["C-03"].description == "Use the query builder."
    assert rules["C-10"].bad == "class P: pass"
    assert rules["C-10"].good.startswith("@dataclass")
    assert rules["C-11"].title == "Name tests after behavior"


def test_parse_rule_ends_at_heading_and_duplicates(cmd):
    text = "### C-01: First\nbody one\n\n## Another section\nnot part of C-01\n\n### C-01: Again\n\n### C-02: Two\n"
    parsed = cmd.parse_conventions(text)
    assert [r.id for r in parsed.rules] == ["C-01", "C-02"]
    assert parsed.rules[0].description == "body one"
    assert any("listed twice" in p for p in parsed.problems)
    assert cmd.parse_conventions("").rules == []
    assert cmd.parse_conventions("# Conventions\n\nNothing yet.\n").rules == []
    # a code fence outside any rule isn't parsed as rules
    assert cmd.parse_conventions("```\n### C-09: example\n```\n").rules == []


def test_globs(cmd):
    assert cmd.glob_match("src/a.py", "src/**/*.py")
    assert cmd.glob_match("src/x/y/a.py", "src/**/*.py")
    assert not cmd.glob_match("lib/a.py", "src/**/*.py")
    assert cmd.glob_match("deep/dir/a.ts", "*.ts")
    assert cmd.glob_match("app/handlers/x/y.py", "app/handlers/")
    assert cmd.glob_match("web/a.tsx", "web/*.{ts,tsx}")
    assert not cmd.glob_match("web/sub/a.tsx", "web/*.{ts,tsx}")


def test_render_parse_round_trip(cmd):
    R = cmd.ConventionRule
    rules = [
        R(id="C-01", title="Use the shared HTTP client", description="Call `http.get`.\nIt retries.",
          applies_to=["src/**/*.py", "lib/*.py"], pattern=r"\brequests\.get\(", severity="medium",
          bad="requests.get(url)", good="http.get(url)", examples=[("#12", "https://github.com/o/r/pull/12#d1")],
          seen=4, reviewers=3),
        R(id="C-02", title="Avoid `any`", description="Use `unknown`.", pattern=r"x`y", severity="low",
          good="code with ``` fence"),
        R(id="C-03", title="Bare rule"),
    ]
    md = cmd.render(rules)
    assert "Proposed by @bandwidth-reviewer learn" in md
    back = cmd.parse_conventions(md).rules
    assert len(back) == 3
    for a, b in zip(rules, back, strict=True):
        for attr in ("id", "title", "description", "applies_to", "pattern", "severity", "bad", "good", "examples",
                     "seen", "reviewers"):
            assert getattr(a, attr) == getattr(b, attr), attr


def test_norm_id(cmd):
    assert cmd.norm_id("C-7") == "C-07"
    assert cmd.norm_id("conventions/C-07") == "C-07"
    assert cmd.norm_id("c07") == "C-07"
    assert cmd.norm_id("security/sql") is None
