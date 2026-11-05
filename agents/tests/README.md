# tests agent (test gaps)

Flags new or changed logic that no test exercises (spec 7.2). It is opt-in until it passes the gate *and* the
pilot's thumbs-up rate. "This is untested" is nearly always true, even when nobody wants the comment.

## What it catches

| Rule | When | Deterministic | Placement |
| --- | --- | --- | --- |
| `tests/untested-function` | A changed or added non-test function that no test reaches within 3 calls in the code graph. With CI coverage, a function none of whose lines ran | yes (graph or coverage fact) | at most 1 inline per review, rest summary |
| `tests/untested-branch` | A new `if`/`elif`/`else`/`match`/`case`/`try`/`except`/`catch`/`switch`/ternary/early return in a function that *is* tested, when its tests don't appear to exercise it. With coverage, new lines that never ran | heuristic: no. Coverage: yes | heuristic: summary only. Coverage: may go inline |
| `tests/tests-edited-to-match` | A test whose assertion changed only in its expected values, in the same PR as a change to the function it calls | no | summary only, as a question |

**Severity:** `medium` for an untested function on a request path (a route handler, `main`, or something they
call) or with 3 or more direct callers. Otherwise `low`. Branches are `low`.

## How it works

1. **applies_to:** a non-test source file changed (`is_source_path` and not `is_test_path`).
2. **candidates (no model):** every added line is assigned to the innermost graph function that contains it.
   For each function:
   - Skip it when it's trivial: only comments, blank lines, logging or docstrings changed; a one-line getter;
     `__repr__`/`__str__`/`toString`; or generated code (`_pb2.py`, `.pb.go`, `generated/`, "DO NOT EDIT").
   - Walk callers up to 3 hops. A caller in a test file, or a symbol with `is_test`, counts as a reaching test.
     The agent uses its own walk rather than `walk_callers`, so a hub's test callers are never sampled away.
   - If `ctx.knowledge["tests"]["coverage"]` is a `{path: [covered lines]}` dict and lists the file, coverage
     decides: no new line ran means `untested-function`; some new lines didn't run means `untested-branch`;
     everything ran means no finding, even when the graph found no test.
3. **run:** `sdk.judge` decides which gaps matter, using the `## Judge` section of `prompt.md`:
   - For deterministic candidates it can only confirm or demote (to a summary question), never drop. It may
     lower severity but not raise it.
   - It may reject heuristic branch candidates and edited-test questions. Those are recorded as
     `rejected_by_judge`.
4. **placement:** the most important eligible gap goes inline. Ranking is severity, then request path, then
   fan-in, then rule. Without coverage data, only `untested-function` from the graph is eligible. Everything
   else goes to the summary.
5. **generated test:** for that one gap, `sdk.structured` (`write_test`) writes a test from the `## Test writer`
   prompt. It's given the detected framework (pytest, unittest, vitest, jest or go test), the import line and
   1–2 nearby tests as style examples. Before it's shown, the test must pass `rules/lint.py`:
   - at most 80 lines
   - no URLs, encoded blobs (80+ base64 characters), secrets (`find_secrets`) or code fences
   - no eval/exec/compile, dynamic imports, subprocess, `os.system`, sockets, HTTP clients, pickle or child_process
   - imports only from the repo's own modules, the test framework and stdlib basics
   - it must name the function under test

   A test that passes goes in `Finding.details` as a fenced block, never as a `suggestion`. One that fails is
   withheld, but the finding is kept. A `payload_rejected` entry is recorded, and `details` says why.
6. **No model:** the deterministic and heuristic candidates come back as findings with no generated test, and
   the SDK adds its "model step didn't run" note.

## Known gaps and false positives

- **The graph misses dynamic calls.** Examples: fixtures, `getattr`, dependency injection, tests that drive
  code over HTTP through a test client, and parametrized test tables that pass functions around. To limit the
  damage, a function that the graph says is unreached but whose name (4+ characters) appears as a whole word
  in a test file isn't reported as untested. Its branches are still checked.
- **The branch heuristic is shallow.** A branch counts as exercised when this PR also changed one of the
  function's reaching test files, or when the tests use a distinctive literal from the branch line (a string, an
  exception name, or a number other than 0/1/2). Otherwise it's reported, so tests that reach the branch only
  through computed values get a false positive. That's why it's summary-only without coverage.
- Only functions and methods are analyzed. Module-level code, class bodies and config aren't.
- Coverage data with a different path root is matched by suffix (`/abs/path/app/x.py` matches `app/x.py`).
  Lines that coverage tools don't track (`else:`, `try:`, braces, decorators) are ignored.
- Test generation, framework detection and import linting support Python, TypeScript/JavaScript and Go. Other
  languages get findings without a generated test.
- `tests-edited-to-match` only spots one-for-one assertion edits that differ in literals, such as
  `== 4` → `== 6`. Rewritten tests aren't detected.

## Run it

```bash
uv run pytest agents/tests/tests -q
uv run bwr review --repo-path ../some-repo --base origin/main --head my-branch --agents tests
```
