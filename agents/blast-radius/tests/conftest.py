import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]


def has_ref(ref: str) -> bool:
    for candidate in (ref, f"origin/{ref}"):
        r = subprocess.run(["git", "rev-parse", "--verify", "--quiet", candidate], cwd=REPO_ROOT, capture_output=True)
        if r.returncode == 0:
            return True
    return False


@pytest.fixture(scope="session")
def repo_root() -> Path:
    return REPO_ROOT


@pytest.fixture(scope="session", autouse=True)
def grammars():
    import tree_sitter_language_pack as pack
    pack.download(["python", "javascript", "typescript", "go"])
