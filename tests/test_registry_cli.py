"""Registry and router (spec 5.2), config parsing (spec 9), and `bwr review` end to end on a local repo."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from bwr.cli import main
from bwr.config import parse_config
from bwr.models import RepoConfig
from bwr.registry import RegistryError, load_registry, route
from bwr.testing import make_repo

AGENT_PY = """
from bwr.agent import BaseAgent
from bwr.models import AgentResult, Candidate

class Agent(BaseAgent):
    def candidates(self, ctx, bundle):
        out = []
        for path in self.changed_source_files(ctx):
            for line in ctx.diff[path].added:
                if "FIXME" in (bundle.line(path, line) or ""):
                    out.append(Candidate(rule="{name}/fixme", file=path, line=line, title="FIXME left in code",
                                         detail="A FIXME was added.", severity="medium", confidence=0.95))
        return out

    def run(self, ctx, bundle, cands, sdk):
        return self.result(sdk, [sdk.from_candidate(c) for c in cands])
"""


def write_agent(root: Path, name: str, prefix: str, aliases=()):
    d = root / name
    d.mkdir(parents=True)
    (d / "manifest.yaml").write_text(
        f"name: {name}\nversion: 1.0.0\nowner: '@o'\nsummary: test agent\nprefix: {prefix}\n"
        f"aliases: {list(aliases)}\nthresholds: {{min_confidence: 0.5}}\n")
    (d / "agent.py").write_text(AGENT_PY.replace("{name}", name))
    for f in ("prompt.md", "README.md", "eval.yaml"):
        (d / f).write_text("x\n")
    (d / "tests").mkdir()


@pytest.fixture
def agents_dir(tmp_path, monkeypatch):
    root = tmp_path / "agents"
    write_agent(root, "security", "SEC")
    write_agent(root, "tests", "TST", aliases=["test-gaps"])
    write_agent(root, "infra", "INF", aliases=["perf", "cost"])
    monkeypatch.setenv("BWR_AGENTS_DIR", str(root))
    import bwr.registry as r
    monkeypatch.setattr(r, "AGENTS_DIR", root)
    return root


def test_registry_loads_and_resolves_aliases(agents_dir):
    reg = load_registry(agents_dir)
    assert reg.names == ["infra", "security", "tests"]   # alphabetical: no agent ranks first
    assert reg.resolve("perf") == "infra" and reg.resolve("test-gaps") == "tests"
    assert reg.suggest("secuirty") == "security"


def test_router_order_and_reasons(agents_dir):
    reg = load_registry(agents_dir)
    cfg = RepoConfig(agents={"tests": {"enabled": False}})
    rt = route(reg, ["perf", "tests", "secuirty"], cfg, paused={"x"})
    assert rt.selected == ["infra"] and rt.not_run == {"tests": "disabled in this repo's config"}
    assert rt.unknown == {"secuirty": "security"}
    rt2 = route(reg, None, RepoConfig(), default_set=["security", "infra"], paused={"infra"})
    assert rt2.selected == ["security"] and rt2.not_run["infra"] == "paused by the platform team"
    rt3 = route(reg, None, RepoConfig(), run_all=True)
    assert rt3.selected == ["infra", "security", "tests"]
    default = route(reg, None, RepoConfig())            # the default set is every enabled agent
    assert default.selected == ["infra", "security", "tests"]
    assert route(reg, None, RepoConfig(), default_set="all").selected == default.selected
    narrowed = route(reg, None, RepoConfig(default_agents=["infra"]), default_set=["security", "infra"])
    assert narrowed.selected == ["infra"]


def test_bad_manifest_is_a_clear_error(tmp_path):
    d = tmp_path / "agents" / "bad"
    d.mkdir(parents=True)
    (d / "manifest.yaml").write_text("name: Bad Name\nversion: one\n")
    (d / "agent.py").write_text("")
    with pytest.raises(RegistryError):
        load_registry(tmp_path / "agents")


def test_config_fallbacks_and_closest_key():
    cfg = parse_config("version: 1\nmax_coments: 5\nmin_severity: urgent\nagents:\n  securty: {}\n"
                       "  security: {min_confidence: 2}\nignore_paths: [docs/**]\n", {"security", "tests"})
    assert cfg.ignore_paths == ["docs/**"] and cfg.max_comments == 10 and cfg.min_severity == "medium"
    text = " ".join(cfg.problems)
    assert "did you mean `max_comments`" in text and "did you mean `security`" in text
    assert "min_confidence" in text and "line 2" in text
    assert parse_config("::: not yaml [").problems


def test_bwr_review_writes_the_contract(agents_dir, tmp_path, capsys):
    repo, base, head = make_repo(tmp_path / "r", {"app.py": "x = 1\n"}, {"app.py": "x = 1\n# FIXME later\n"})
    out = tmp_path / "out.json"
    code = main(["review", "--repo-path", str(repo), "--base", base, "--head", head, "--agents", "security,perf",
                 "--out", str(out), "--repo", "org/r"])
    assert code == 0
    data = json.loads(out.read_text())
    assert data["schema"] == "bwr.review/v1" and data["status"] == "ok"
    assert [a["name"] for a in data["agents"]] == ["infra", "security"]
    # both test agents flag app.py:2; they share one comment, and neither agent outranks the other
    [f] = [f for f in data["findings"] if f["file"] == "app.py" and f["line"] == 2]
    assert f["placement"] == "inline" and f["agent"] in {"infra", "security"}


def test_bwr_review_prints_markdown_without_out(agents_dir, tmp_path, capsys):
    repo, base, head = make_repo(tmp_path / "r", {"app.py": "x = 1\n"}, {"app.py": "x = 2\n"})
    assert main(["review", "--repo-path", str(repo), "--base", base, "--head", head, "--agents", "security"]) == 0
    assert "No issues found by security" in capsys.readouterr().out


def test_unknown_ref_is_a_one_line_error(agents_dir, tmp_path, capsys):
    repo, base, head = make_repo(tmp_path / "r", {"a.py": "1\n"}, {"a.py": "2\n"})
    assert main(["review", "--repo-path", str(repo), "--base", "nope", "--head", head]) == 2
    assert capsys.readouterr().err.startswith("error:")


def test_validate_and_new_agent(agents_dir, capsys):
    assert main(["validate"]) == 0
    assert main(["new-agent", "secrets-plus"]) == 0
    assert (agents_dir / "secrets-plus" / "manifest.yaml").exists()
    assert main(["validate"]) == 0
    reg = load_registry(agents_dir)
    assert "secrets-plus" in reg.names


def test_bwr_review_posts_the_agents_named_in_a_comment(agents_dir, tmp_path, monkeypatch):
    from bwr.github import client as gh_client
    from bwr.github.fake import FakeGitHub
    fake = FakeGitHub()
    monkeypatch.setattr(gh_client, "GitHub", lambda token: fake)
    monkeypatch.setenv("GITHUB_TOKEN", "test-token")
    repo, base, head = make_repo(tmp_path / "r", {"app.py": "x = 1\n"}, {"app.py": "x = 1\n# FIXME later\n"})
    code = main(["review", "--repo-path", str(repo), "--base", base, "--head", head, "--repo", "org/r", "--pr", "7",
                 "--comment-body", "@bandwidth-reviewer review perf", "--post", "--out", str(tmp_path / "o.json")])
    assert code == 0
    [review] = fake.reviews
    assert review["repo"] == "org/r" and review["number"] == 7 and review["commit_id"] == head
    assert [a["name"] for a in json.loads((tmp_path / "o.json").read_text())["agents"]] == ["infra"]


def test_post_needs_a_pr_and_token(agents_dir, tmp_path, monkeypatch):
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    repo, base, head = make_repo(tmp_path / "r", {"app.py": "x = 1\n"}, {"app.py": "x = 2\n"})
    with pytest.raises(SystemExit, match="--post needs"):
        main(["review", "--repo-path", str(repo), "--base", base, "--head", head, "--post"])
