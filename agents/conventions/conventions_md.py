"""The conventions.md format: parsing (reviewer) and rendering (learner). See README.md for the format.

A rule starts at a heading or list item that names its ID:

    ### C-07: Use the shared HTTP client
    Call `http_client.get`, never `requests` directly: it adds retries, timeouts and tracing.

    Applies to: `src/**/*.py`
    Severity: medium
    Pattern: `\\brequests\\.(get|post|put|delete)\\(`
    Bad:
    ```python
    requests.get(url)
    ```
    Good:
    ```python
    http_client.get(url)
    ```
    Examples: [#12](https://github.com/org/repo/pull/12#discussion_r1) (seen 4 times from 3 reviewers)

Everything but the ID line is optional. Parsing is lenient: `C-7`, `**C-07: Title**`, `- C-07 Title`, `1. C-07: Title`
and bold field names (`**Applies to:**`) all work. The rule ends at the next rule or at a non-rule heading.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

SEVERITIES = ("low", "medium")
SEVERITY_ALIASES = {"low": "low", "info": "low", "minor": "low", "nit": "low", "medium": "medium",
                    "moderate": "medium", "high": "medium", "major": "medium", "critical": "medium"}

RULE_START = re.compile(
    r"^\s{0,3}(?:#{1,6}\s+|[-*+]\s+|\d+[.)]\s+)?(?:\*\*|__)?\[?\s*C\s?-?\s?(\d{1,3})\s*\]?(?:\*\*|__)?"
    r"(?:\s*[:.)\-–—]\s*|\s+)(.*\S)\s*$", re.I)
HEADING = re.compile(r"^\s{0,3}#{1,6}\s")
FENCE = re.compile(r"^\s*(`{3,}|~{3,})")
FIELD = re.compile(
    r"^\s*(?:[-*+]\s+)?[*_]{0,2}(applies[ -]to|paths?|files?|globs?|pattern|regex|severity|bad|good|don'?t|"
    r"do not|avoid|do|prefer|instead|examples?|seen in|seen|why)[*_]{0,2}\s*:\s*[*_]{0,2}\s*(.*?)\s*$", re.I)
LINK = re.compile(r"\[([^\]]+)\]\(([^)\s]+)\)")
FIELD_KIND = {"applies to": "applies_to", "applies-to": "applies_to", "path": "applies_to", "paths": "applies_to",
              "file": "applies_to", "files": "applies_to", "glob": "applies_to", "globs": "applies_to",
              "pattern": "pattern", "regex": "pattern", "severity": "severity", "bad": "bad", "dont": "bad",
              "don't": "bad", "do not": "bad", "avoid": "bad", "good": "good", "do": "good", "prefer": "good",
              "instead": "good", "example": "examples", "examples": "examples", "seen in": "examples",
              "seen": "examples", "why": "why"}
ANY_FILE = {"all", "any", "all files", "any file", "*", "**", "everything"}


@dataclass
class ConventionRule:
    id: str                                   # "C-07"
    title: str
    description: str = ""
    applies_to: list[str] = field(default_factory=list)   # globs; empty = any source file
    pattern: str | None = None                # regex for a deterministic check on added lines
    severity: str | None = None               # low | medium (None = medium)
    bad: str | None = None
    good: str | None = None
    examples: list[tuple[str, str]] = field(default_factory=list)   # (label, url)
    seen: int = 0                             # learner: comments that asked for it
    reviewers: int = 0                        # learner: distinct reviewers

    @property
    def rule(self) -> str:
        return f"conventions/{self.id}"

    @property
    def effective_severity(self) -> str:
        return self.severity if self.severity in SEVERITIES else "medium"


@dataclass
class ParsedConventions:
    rules: list[ConventionRule] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)

    def by_id(self) -> dict[str, ConventionRule]:
        return {r.id: r for r in self.rules}


def norm_id(raw: str) -> str | None:
    """'C-7', 'c07', 'conventions/C-07' → 'C-07'; anything else → None."""
    m = re.fullmatch(r"\s*(?:conventions/)?C\s?-?\s?(\d{1,3})\s*", str(raw or ""), re.I)
    return f"C-{int(m.group(1)):02d}" if m else None


def _strip_code(s: str) -> str:
    s = s.strip()
    m = re.fullmatch(r"(`+)\s?(.*?)\s?\1", s, re.S)
    return m.group(2) if m else s


def _clean_title(s: str) -> str:
    s = s.strip().strip("*_").strip()
    return re.sub(r"\s+", " ", s)


def _globs(value: str) -> list[str]:
    out = []
    for part in re.split(r"[,\s]+", value):
        g = _strip_code(part).strip("'\"").strip()
        if g and g.lower() not in ANY_FILE and g.lower() not in ("and", "or"):
            out.append(g)
    if value.strip().lower().strip("`") in ANY_FILE:
        return []
    return out


def _pattern(value: str) -> str | None:
    p = _strip_code(value)
    if len(p) >= 2 and p.startswith("/") and p.rfind("/") > 0:
        p = p[1:p.rfind("/")]
    return p or None


def parse_conventions(text: str | None) -> ParsedConventions:
    out = ParsedConventions()
    if not text or not text.strip():
        return out
    lines = text.splitlines()
    seen_ids: set[str] = set()
    cur: ConventionRule | None = None
    desc: list[str] = []
    i = 0

    def finish():
        nonlocal cur, desc
        if cur is not None:
            cur.description = "\n".join(desc).strip()
            if cur.id in seen_ids:
                out.problems.append(f"{cur.id} is listed twice; the first one is used")
            else:
                seen_ids.add(cur.id)
                out.rules.append(cur)
        cur, desc = None, []

    def read_fence(start: int) -> tuple[str, int]:
        """Code in the fence opening at `start`; returns (code, index after the closing fence)."""
        opener = FENCE.match(lines[start]).group(1)
        body, j = [], start + 1
        while j < len(lines):
            m = FENCE.match(lines[j])
            if m and m.group(1)[0] == opener[0] and len(m.group(1)) >= len(opener) and not lines[j].strip()[
                    len(m.group(1)):].strip():
                return "\n".join(body), j + 1
            body.append(lines[j])
            j += 1
        return "\n".join(body), j

    while i < len(lines):
        line = lines[i]
        start = RULE_START.match(line) if not FENCE.match(line) else None
        if start:
            finish()
            cur = ConventionRule(id=f"C-{int(start.group(1)):02d}", title=_clean_title(start.group(2)))
            i += 1
            continue
        if cur is None:
            if FENCE.match(line):            # skip fenced code outside rules (e.g. a format example)
                _, i = read_fence(i)
                continue
            i += 1
            continue
        if HEADING.match(line):
            finish()
            i += 1
            continue
        if FENCE.match(line):
            code, i = read_fence(i)
            fence = "```"
            desc.append(f"{fence}\n{code}\n{fence}")
            continue
        fm = FIELD.match(line)
        if fm:
            kind = FIELD_KIND.get(fm.group(1).lower().replace("’", "'"), "")
            value = fm.group(2)
            i += 1
            if kind == "applies_to":
                cur.applies_to = _globs(value)
            elif kind == "pattern":
                if cur.pattern is None:
                    cur.pattern = _pattern(value)
            elif kind == "severity":
                sev = SEVERITY_ALIASES.get(value.strip().strip("`*_").lower())
                if sev is None:
                    out.problems.append(f"{cur.id}: unknown severity `{value.strip()}`; using medium")
                elif value.strip().strip("`*_").lower() in ("high", "critical", "major"):
                    out.problems.append(f"{cur.id}: conventions are never high severity; using medium")
                cur.severity = sev
            elif kind in ("bad", "good"):
                code = _strip_code(value) if value else ""
                j = i
                while j < len(lines) and not lines[j].strip():
                    j += 1
                if not code and j < len(lines) and FENCE.match(lines[j]):
                    code, i = read_fence(j)
                if code:
                    prev = getattr(cur, kind)
                    setattr(cur, kind, f"{prev}\n{code}" if prev else code)
            elif kind == "examples":
                cur.examples.extend(LINK.findall(value))
                m = re.search(r"seen (\d+) times? from (\d+) reviewers?", value, re.I)
                if m:
                    cur.seen, cur.reviewers = int(m.group(1)), int(m.group(2))
            elif kind == "why":
                desc.append(value)
            continue
        desc.append(line.rstrip())
        i += 1
    finish()
    out.rules.sort(key=lambda r: int(r.id[2:]))
    return out


# ---------- rendering ----------

HEADER = """# Conventions

> Proposed by @bandwidth-reviewer learn. Edit and commit this file to `{path}`.
>
> Each rule is learned from review comments: it was asked for at least {min_count} times by at least
> {min_reviewers} reviewers with write access. Delete rules you don't want, reword them, and add
> `Applies to:` globs or a `Pattern:` regex to make a rule precise. The conventions agent flags only
> violations of the rules listed here, citing the rule ("Per C-07: …").
"""


def _code(s: str) -> str:
    tick = "``" if "`" in s else "`"
    pad = " " if tick == "``" else ""
    return f"{tick}{pad}{s}{pad}{tick}"


def _fence(code: str) -> str:
    fence = "~~~~" if "```" in code else "```"
    return f"{fence}\n{code}\n{fence}"


def render_rule(r: ConventionRule) -> str:
    parts = [f"### {r.id}: {r.title}"]
    if r.description:
        parts.append(r.description.strip())
    meta = []
    if r.applies_to:
        meta.append("Applies to: " + ", ".join(_code(g) for g in r.applies_to))
    if r.severity in SEVERITIES:
        meta.append(f"Severity: {r.severity}")
    if r.pattern:
        meta.append(f"Pattern: {_code(r.pattern)}")
    if r.bad:
        meta.append("Bad:\n" + _fence(r.bad))
    if r.good:
        meta.append("Good:\n" + _fence(r.good))
    if r.examples or r.seen:
        links = ", ".join(f"[{label}]({url})" for label, url in r.examples)
        seen = f"(seen {r.seen} times from {r.reviewers} reviewers)" if r.seen else ""
        meta.append(f"Examples: {links} {seen}".rstrip())
    if meta:
        parts.append("\n".join(meta))
    return "\n\n".join(parts)


def render(rules: list[ConventionRule], path: str = ".github/bandwidth-reviewer/conventions.md",
           min_count: int = 3, min_reviewers: int = 2, empty_note: str = "") -> str:
    out = [HEADER.format(path=path, min_count=min_count, min_reviewers=min_reviewers).rstrip()]
    if not rules:
        out.append(empty_note or "No conventions were asked for often enough yet.")
    out += [render_rule(r) for r in rules]
    return "\n\n".join(out) + "\n"


# ---------- globs ----------

_GLOB_CACHE: dict[str, re.Pattern] = {}


def glob_regex(glob: str) -> re.Pattern:
    """gitignore-style: `**/` any folders, `*` within a folder; a glob without `/` matches the file name anywhere."""
    if glob in _GLOB_CACHE:
        return _GLOB_CACHE[glob]
    g = glob.strip().removeprefix("./").lstrip("/")
    if "/" not in g.rstrip("/"):
        g = "**/" + g
    if g.endswith("/"):
        g += "**"
    rx, i = "", 0
    while i < len(g):
        if g.startswith("**/", i):
            rx += "(?:.*/)?"
            i += 3
        elif g.startswith("**", i):
            rx += ".*"
            i += 2
        elif g[i] == "*":
            rx += "[^/]*"
            i += 1
        elif g[i] == "?":
            rx += "[^/]"
            i += 1
        elif g[i] == "{" and "}" in g[i:]:
            j = g.index("}", i)
            rx += "(?:" + "|".join(re.escape(x) for x in g[i + 1:j].split(",")) + ")"
            i = j + 1
        else:
            rx += re.escape(g[i])
            i += 1
    pat = re.compile(rx + r"\Z")
    _GLOB_CACHE[glob] = pat
    return pat


def glob_match(path: str, glob: str) -> bool:
    return bool(glob_regex(glob).match(path))
