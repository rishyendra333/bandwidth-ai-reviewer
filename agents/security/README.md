# security agent

Narrow by design (spec 7.1): exactly four rules, Python and TypeScript/JavaScript for v1. Deterministic rules
run on every changed file, whatever the size caps; the model only confirms or demotes their candidates.

| Rule | Kind | Placement |
| --- | --- | --- |
| `security/hardcoded-secret` | deterministic; verified formats skip the judge | inline |
| `security/sql-interpolation` | deterministic; judge may demote | inline |
| `security/unsafe-deserialization` | deterministic; judge may demote | inline |
| `security/endpoint-missing-auth` | model-reviewed (judge, then verify) | summary only until its precision reaches 0.90 |

## What it catches

- **hardcoded-secret:** secrets on *added* lines in any changed text file, using `bwr.sdk.masking.find_secrets`.
  Verified formats (AWS key IDs, GitHub tokens, private key blocks, Slack, Stripe live, Google, Twilio,
  Bedrock) become critical findings directly. Lookalikes (`generic-secret`, JWTs, AWS secret keys) go to the
  judge, which can demote fixtures and placeholders to a question. Files that look like tests or fixtures, and
  values that look like placeholders, are kept at lower confidence rather than dropped. Findings name only the
  type and the first 4 characters, and say "rotate it, don't just delete it". They never quote the line.
- **sql-interpolation:** Python f-strings, `%`, `.format()` and `+` passed to `execute`, `executemany`,
  `executescript`, `raw`, `text()`, `read_sql`. JS/TS template literals with `${}` and `+` passed to `query`,
  `execute`, `raw`, `whereRaw`, `$queryRawUnsafe`, `$executeRawUnsafe`. The string can be built inline or in
  a variable earlier in the file. Each finding cites the sink, where the string was built, and the source of the
  spliced value (request data, function argument, or variable). It includes a concrete injection input.
- **unsafe-deserialization:** `pickle`/`cPickle`/`dill`/`cloudpickle` loads, `pandas.read_pickle`, `yaml.load`
  without a safe Loader, `yaml.unsafe_load`, `marshal.load(s)`, `shelve.open`, `jsonpickle.decode`, and
  `eval`/`exec` on a non-literal. In JS/TS: `node-serialize` `unserialize`, `vm.runInNewContext`/
  `runInThisContext`/`runInContext`/`new vm.Script`, and `eval`/`new Function` on a non-literal. A single-arg
  `yaml.load(x)` gets an exact `yaml.safe_load(x)` suggestion.
- **endpoint-missing-auth:** new routes, or routes whose auth was removed in this PR. Covers Flask, FastAPI,
  Django function and class views, Express-style routers and NestJS controllers. The comparison is against the
  repo's own pattern. That pattern is learned from the other routes of the same framework (at least 2 routes,
  at least 60% of them authenticated) or taken from `repo_profile.auth_pattern` in knowledge.

## Configuration

```yaml
agents:
  security:
    public_routes: ["GET /health", "POST /hooks/*", "/public/*"]   # METHOD PATH, or PATH for any method; globs ok
```

Health, readiness, ping, login, logout, signup, register and static routes are treated as public by default.

## Known gaps and false positives

- Rules use regexes and bracket-balancing, not a parser. They can be fooled by unusual formatting: SQL strings
  split across helper functions or files, string building through `"".join(...)`, and sinks called through
  aliases.
- SQL that interpolates only UPPER_CASE constants, numbers, `int(...)` casts or `?`/`%s` placeholder lists is
  skipped, never reported. An allowlist check done in another function isn't seen, so the judge has to demote
  it.
- `eval`/`exec`/`vm` with a non-literal argument is reported even when the value is trusted. The judge is
  expected to demote those cases.
- The route finder doesn't see auth applied outside the code: API gateways, reverse proxies, or auth added in
  another repo. It also misses Express `router.route('/x').get(...)` chains, Django `urls.py` includes with auth
  wrappers on the include, and Flask `MethodView`s. An Express router mounted with auth is matched by the import
  path's base name only.
- "Auth-looking" names come from a pattern (`login`, `auth`, `jwt`, `token`, `permission`, `guard`, `admin`,
  `current_user`, ...). A body check such as `verify_token(...)` counts as auth, which can hide a missing check.
- Without a model, endpoint-missing-auth candidates are dropped and the summary says so. The other three rules
  still report.
- There's no `sdk.loop` pass that hunts for missed instances in v1.
