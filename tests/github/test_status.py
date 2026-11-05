import re

from bwr.github import status as st

RUN = "r-1a2b3c4d"
HEAD = "abc1234def5678900000000000000000000000000"


def _has_marker(body):
    return body.rstrip().endswith(f"<!-- bwr:run={RUN} -->")


def test_started():
    body = st.started(RUN, HEAD, ["security", "blast-radius"], unknown={"secuirty": "security"},
                      not_run={"infra": "no infrastructure changes"})
    assert body.startswith("Reviewing `abc1234` with security, blast-radius. Usually about 3 min.")
    assert "I don't know `secuirty`. Did you mean `security`?" in body
    assert "Not run: infra (no infrastructure changes)" in body
    assert _has_marker(body)


def test_progress():
    body = st.in_progress(RUN, HEAD, ["security", "blast-radius"], {"security": "ok", "blast-radius": "running"})
    assert "security ✓ · blast-radius running" in body
    assert _has_marker(body)


def test_done_with_counts_and_clean():
    body = st.done(RUN, HEAD, ["security", "blast-radius"], {"high": 1, "medium": 2}, "https://x/review", False)
    assert body.startswith("Review posted: 1 high, 2 medium → [review](https://x/review)")
    assert _has_marker(body)
    clean = st.done(RUN, HEAD, ["security", "blast-radius"], {}, "https://x/review", True)
    assert clean.startswith("No issues found by security, blast-radius on `abc1234`.")


def test_failed_partway_and_didnt_finish():
    body = st.failed_partway(RUN, HEAD, ["security", "blast-radius"], {"security": "ok", "blast-radius": "timeout"},
                             "https://x/review", {"high": 1})
    assert body.startswith("Review didn't finish: blast-radius timed out (run `r-1a2b3c4d`). Agents that finished "
                           "were posted → [review](https://x/review). Re-run from the check, or comment again.")
    assert _has_marker(body)
    fin = st.didnt_finish(RUN, "it timed out")
    assert fin.startswith("Review didn't finish: it timed out (run `r-1a2b3c4d`).") and _has_marker(fin)


def test_couldnt_start_catalog():
    assert st.couldnt_start("no_access") == "Only people with write access to this repo can request reviews."
    q = st.couldnt_start("quota_repo", RUN)
    assert q.startswith("Review didn't run: this repo's daily review quota is used; resets 00:00 UTC.")
    assert _has_marker(q)
    assert st.message("already_running", head=HEAD, ago="1 min ago") == (
        "Already reviewing `abc1234` (started 1 min ago). `@bandwidth-reviewer cancel` stops it.")
    assert st.message("force_pushed", head=HEAD) == (
        "`abc1234` was force-pushed away; comment again to review the new head.")
    assert st.message("internal", run_id=RUN).endswith("Share the run ID in #bandwidth-reviewer.")
    assert "review --full" in st.message("already_reviewed", head=HEAD, agents="security", url="https://x")
    for key in st.ERRORS:   # every message renders with the usual keywords
        st.message(key, head=HEAD, agents="a", url="u", ago="now", run_id=RUN, why="w")


def test_render_run_moments_and_check():
    run = {"run_id": RUN, "head": HEAD, "agents": ["security", "blast-radius", "infra"],
           "states": {"security": "ok", "blast-radius": "running", "infra": "skipped"},
           "not_run": {"infra": "no infrastructure changes"}, "phase": "running"}
    body, check = st.render_run(run)
    assert "security ✓ · blast-radius running" in body and _has_marker(body)
    assert check["status"] == "in_progress" and "bwr:run" not in check["output"]["summary"]
    run.update(phase="done", states={"security": "ok", "blast-radius": "ok"}, counts={"high": 1},
               review_url="https://x/r")
    body, check = st.render_run(run)
    assert body.startswith("Review posted: 1 high") and check["conclusion"] == "success"
    assert check["output"]["title"] == "Review posted: 1 high"
    assert [a["identifier"] for a in check["actions"]] == ["run_all"]
    run["states"]["blast-radius"] = "error"
    body, check = st.render_run(run)
    assert check["conclusion"] == "neutral" and body.startswith("Review didn't finish")
    assert [a["identifier"] for a in check["actions"]] == ["retry_failed", "run_all"]
    assert all(len(a["label"]) <= 20 and len(a["description"]) <= 40 for a in check["actions"])
    run.update(phase="failed", reason="it was cancelled")
    body, check = st.render_run(run)
    assert check["conclusion"] == "neutral" and "it was cancelled" in body


def test_help_lists_commands_agents_legend_config():
    class M:
        def __init__(self, n, a):
            self.version, self.aliases, self.summary = "1.0.0", a, f"{n} things"

    class R:
        names = ["security", "blast-radius"]

        def manifest(self, n):
            return M(n, ["impact"] if n == "blast-radius" else [])
    text = st.help_text(R())
    for cmd in ("review", "review all", "review --full", "cancel", "status", "learn", "dismiss wrong",
                "dismiss wontfix", "help"):
        assert f"`@bandwidth-reviewer {cmd}" in text
    assert "| `blast-radius` | `impact` |" in text
    assert "**Critical**" in text and "bandwidth-reviewer.yml" in text


def test_no_reactions_or_bare_mentions_in_any_status_text():
    texts = [st.started(RUN, HEAD, ["security"]), st.done(RUN, HEAD, ["security"], {}, None, True),
             st.didnt_finish(RUN), st.help_text()] + [st.message(k, head=HEAD, agents="a", url="u", ago="now",
                                                                 run_id=RUN, why="w") for k in st.ERRORS]
    for t in texts:
        assert "👀" not in t and "🚀" not in t
        # every @handle is inside backticks (no notifications)
        for m in re.finditer(r"@[a-z]", t):
            assert t[:m.start()].count("`") % 2 == 1, t


def test_markers_parse():
    assert st.parse_run_marker("x\n<!-- bwr:run=r-deadbeef -->") == "r-deadbeef"
    assert st.parse_fingerprint("b\n<!-- bwr:fp=abc123 -->") == ("abc123", None)
    assert st.parse_fingerprint("<!-- bwr:fp=abc agent=security -->") == ("abc", "security")
    assert st.parse_fingerprint("nothing") == (None, None)
