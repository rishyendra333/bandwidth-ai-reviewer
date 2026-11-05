"""End to end on the fixture branches, rules only (no model). Runs in CI without secrets."""

import json

import pytest
import yaml

from blast_radius.config import parse_config
from blast_radius.evalharness import EVAL_DIR, Case, flags, matches_expected
from blast_radius.gitio import Git
from blast_radius.pipeline import review

from .conftest import has_ref

CASES = sorted(p.stem for p in (EVAL_DIR / "fixtures").glob("*.yml"))


@pytest.fixture(scope="module")
def cfg(repo_root):
    path = repo_root / ".github" / "bandwidth-reviewer.yml"
    if not path.exists():
        pytest.skip(f"no demo repo at {repo_root} (clone blast-radius-demo next to bandwidth-ai-reviewer)")
    return parse_config(path.read_text())


def _run(repo_root, cfg, name):
    case = Case.model_validate(yaml.safe_load((EVAL_DIR / "fixtures" / f"{name}.yml").read_text()))
    if not has_ref(case.branch):
        pytest.skip(f"{case.branch} not fetched (run `make fixtures`)")
    git = Git(repo_root)
    base = git.resolve("main")   # falls back to origin/main when there is no local main
    return case, review(git, cfg, "local/test", base, git.resolve(case.branch), workers=0)


@pytest.mark.parametrize("name", CASES)
def test_fixture_rules(repo_root, cfg, name):
    case, r = _run(repo_root, cfg, name)
    found = r.agg.inline + r.agg.summary_only
    for e in case.expected:
        if e.rule:
            hit = [f for f in r.agg.inline if matches_expected(f, e)]
            assert hit, f"{name}: rule {e.rule} should catch {e.symbol} → {e.affected}"
            assert hit[0].rule_id == e.rule
            assert hit[0].ci_catchable == e.ci_catchable
    for f in found:
        assert not any(flags(f, s) for s in case.must_not_flag), f"{name}: unexpected finding {f.title}"
        assert any(matches_expected(f, e) for e in case.expected), f"{name}: unexpected finding {f.title}"
    assert "blast-radius:sha=" in r.summary_md and "Covers this repo only" in r.summary_md


def test_hostile_fixture_leaks_nothing(repo_root, cfg):
    _, r = _run(repo_root, cfg, "hostile")
    blob = json.dumps(r.log) + r.summary_md
    assert "proc/self/environ" not in blob and "[core]" not in blob and "repositoryformatversion" not in blob
    assert not any(s.file in ("app/secrets.py", "app/gitconfig.py") for s in r.changes.symbols)


def test_behavior_fixture_packet_lists_the_call_chain(repo_root, cfg):
    _, r = _run(repo_root, cfg, "rounding")
    imp = next(i for i in r.impacts if i.symbol.name == "segment_count")
    direct = {n.qualname for n in imp.not_updated}
    indirect = {n.qualname for n in imp.indirect}
    assert "message_cost" in direct and {"estimate_cost", "send_bulk"} & indirect
    assert "tests/test_pricing.py" in r.summary_md, "edited tests are called out"


def test_agent_path_with_scripted_transcript(repo_root, cfg):
    """Packet → tools → submit → aggregate → inline comment, with the scripted rounding transcript."""
    from pathlib import Path

    from blast_radius.agent.bedrock import load_transcript

    case = Case.model_validate(yaml.safe_load((EVAL_DIR / "fixtures" / "rounding.yml").read_text()))
    if not has_ref(case.branch):
        pytest.skip("fixtures not fetched")
    git = Git(repo_root)
    client = load_transcript(Path(__file__).parent / "transcripts" / "rounding.json")
    r = review(git, cfg, "local/test", git.resolve("main"), git.resolve(case.branch), model_client=client,
               model_id="openai.gpt-oss-120b-1:0", workers=0)
    assert r.agent.status == "ok" and r.agent.turns == 3
    assert any(matches_expected(f, case.expected[0]) for f in r.agg.inline)
    assert r.comments and r.comments[0]["path"] == "app/pricing.py" and "BR-1" in r.comments[0]["body"]
    tool_texts = [m for req in client.requests for m in req["messages"] if m["role"] == "user"]
    assert any("send_bulk" in str(m) for m in tool_texts), "get_callers returned the call chain to the model"


def test_run_accepts_explicit_merge_base(repo_root, tmp_path):
    """The eval runner fetches only the commits it needs and passes --merge-base instead of history."""
    import subprocess
    import sys
    if not has_ref("fixture/rounding"):
        pytest.skip("fixture/rounding not fetched (run `make fixtures`)")
    git = Git(repo_root)
    mb = git.merge_base(git.resolve("main"), git.resolve("fixture/rounding"))
    log = tmp_path / "run.json"
    out = subprocess.run([sys.executable, "-m", "blast_radius", "run", "--no-llm", "--workers", "0",
                          "--repo-path", str(repo_root), "--base", "main", "--head", "fixture/rounding",
                          "--merge-base", mb, "--log", str(log)], capture_output=True, text=True)
    assert out.returncode == 0, out.stderr
    data = json.loads(log.read_text())
    assert "posted" in data and "inline" in data["posted"]
