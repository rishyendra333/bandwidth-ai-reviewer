"""Fixtures for the AWS handler tests: moto, a one-agent registry, a small repo, and the local pipeline."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

REPO = "org/repo"
PR = 7
BASE = {"app/pricing.py": "def cost(n, rate):\n    return n * rate\n",
        "app/api.py": "from app.pricing import cost\n\n\ndef handler(n):\n    return cost(n, 2)\n"}
HEAD = {"app/pricing.py": "def cost(n):\n    return n * 3\n"}
ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(autouse=True)
def _clean_caches():
    from bwr.aws import flags, tokens
    flags.clear_cache()
    tokens.clear_cache()
    yield
    from bwr.aws.deps import set_deps
    set_deps(None)


@pytest.fixture
def agents_dir(tmp_path) -> Path:
    """Only blast-radius: other agent folders are being written in parallel and may be incomplete."""
    d = tmp_path / "agents"
    d.mkdir()
    (d / "blast-radius").symlink_to(ROOT / "agents" / "blast-radius")
    return d


@pytest.fixture
def small_repo(tmp_path):
    from bwr.testing import make_repo
    return make_repo(tmp_path / "src", BASE, HEAD)


@pytest.fixture
def gh(small_repo):
    from bwr.github.fake import FakeGitHub
    _, base, head = small_repo
    g = FakeGitHub()
    g.add_pr(REPO, PR, head, base)
    return g


@pytest.fixture
def env(gh, small_repo, agents_dir, tmp_path):
    from bwr.aws.local import LocalAWS
    repo_path, _, _ = small_repo
    with LocalAWS(gh, repo_path, agents_dir=agents_dir, flags={"default_agents": ["blast-radius"]},
                  tmp_dir=tmp_path / "lambda-tmp") as e:
        yield e


def fake_aggregate(ctx, bundle, results, registry=None, suppressed=None, linter_rules=None, **_):
    """A stand-in for bwr.findings.aggregate: every inline finding becomes one comment with its fp marker."""
    from bwr.findings import InlineComment, Review
    suppressed = suppressed or set()
    found, inline, fps = [], [], []
    for r in results:
        for f in r.findings:
            fp = f.fingerprint or hashlib.sha1(f"{f.agent}|{f.rule}|{f.symbol}|{f.file}".encode()).hexdigest()[:16]
            f.fingerprint = fp
            fps.append(fp)
            if fp in suppressed:
                continue
            found.append(f)
            if f.placement == "inline":
                inline.append(InlineComment(path=f.file, line=f.line, fingerprint=fp,
                                            body=f"**{f.severity.title()} · Blast radius** — {f.title}\n\n"
                                                 f"<!-- bwr:fp={fp} -->"))
    counts: dict[str, int] = {}
    for f in found:
        counts[f.severity] = counts.get(f.severity, 0) + 1
    review = Review(run_id=ctx.run_id, head=ctx.head, summary_md=f"## Bandwidth Reviewer · {len(found)} findings",
                    inline=inline, findings=found, agents=list(results), counts=counts, clean=not found,
                    status_line="Review posted" if found else "No issues found")
    if hasattr(review, "fingerprints"):
        review.fingerprints = fps
    return review


@pytest.fixture
def fake_agg(monkeypatch):
    import bwr.findings
    monkeypatch.setattr(bwr.findings, "aggregate", fake_aggregate)
    return fake_aggregate


@pytest.fixture
def comment():
    """comment(body, user=..., comment_id=...) → an issue_comment.created payload on org/repo#7."""
    from bwr.aws.local import comment_payload

    def make(body: str, user: str = "octocat", comment_id: int = 1, pr_author: str = "octocat") -> dict:
        return comment_payload(REPO, PR, body, user=user, comment_id=comment_id, pr_author=pr_author)
    return make
