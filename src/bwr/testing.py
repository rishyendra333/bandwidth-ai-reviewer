"""Test helpers: throwaway git repos and bundles, so agent tests need no network, AWS or GitHub."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

GIT_ENV = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com", "GIT_COMMITTER_NAME": "t",
           "GIT_COMMITTER_EMAIL": "t@example.com", "GIT_AUTHOR_DATE": "2026-01-01T00:00:00Z",
           "GIT_COMMITTER_DATE": "2026-01-01T00:00:00Z", "GIT_CONFIG_GLOBAL": os.devnull,
           "GIT_CONFIG_SYSTEM": os.devnull}


def git(repo: Path, *args: str) -> str:
    env = {**os.environ, **GIT_ENV}
    return subprocess.run(["git", "-c", "init.defaultBranch=main", "-c", "commit.gpgsign=false", *args], cwd=repo,
                          env=env, check=True, capture_output=True, text=True).stdout.strip()


def _write(repo: Path, files: dict[str, str | None]) -> None:
    for path, text in files.items():
        p = repo / path
        if text is None:
            if p.exists():
                p.unlink()
            continue
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)


def make_repo(root: Path, base: dict[str, str], head: dict[str, str | None]) -> tuple[Path, str, str]:
    """A repo with `main` = base files and branch `pr` = base plus `head` changes (None deletes a file).

    Returns (repo path, base sha, head sha)."""
    repo = Path(root) / "repo"
    repo.mkdir(parents=True, exist_ok=True)
    git(repo, "init", "-q")
    _write(repo, base)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "base", "--allow-empty")
    base_sha = git(repo, "rev-parse", "HEAD")
    git(repo, "checkout", "-q", "-b", "pr")
    _write(repo, head)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "change", "--allow-empty")
    head_sha = git(repo, "rev-parse", "HEAD")
    git(repo, "checkout", "-q", "main")
    return repo, base_sha, head_sha


def make_bundle(root: Path, base: dict[str, str], head: dict[str, str | None], agents: set[str] | None = None,
                title: str = "Test PR", body: str = "", repo_name: str = "org/repo", config_path: str | None = None):
    """make_repo + bwr.prepare.prepare: a Bundle ready for an agent's candidates() and run()."""
    from .prepare import prepare
    repo, base_sha, head_sha = make_repo(root, base, head)
    return prepare(repo, base_sha, head_sha, repo=repo_name, title=title, body=body, known_agents=agents or set(),
                   config_path=config_path, run_id="r-test0001")


def load_agent(name: str):
    """The registered agent object for `name` (agents/<folder>/manifest.yaml)."""
    from .registry import load_registry
    return load_registry(only=[name]).agents[name]
