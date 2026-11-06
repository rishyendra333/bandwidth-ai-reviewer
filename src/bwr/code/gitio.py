"""Git access. PR content is only ever read from git's object database.

Nothing here checks out a PR commit, so checkout filters, LFS smudge, hooks and
.gitattributes rules from the PR never run. Symlinks (mode 120000) and submodules
(mode 160000) are skipped, so a PR can't point a file at secrets on the runner.
"""

from __future__ import annotations

import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

REGULAR_MODES = {"100644", "100755"}
MAX_FILE_BYTES = 1_000_000


class GitError(Exception):
    pass


@dataclass(frozen=True)
class Entry:
    mode: str
    blob: str
    path: str


@dataclass
class FileChange:
    status: str            # A, M, D, R
    path: str              # head path (base path when deleted)
    old_path: str | None   # base path for renames and modifications


class Git:
    def __init__(self, repo: str | Path):
        self.repo = Path(repo).resolve()
        self._reader: subprocess.Popen | None = None
        self._trees: dict[str, dict[str, Entry]] = {}

    def run(self, *args: str, check: bool = True) -> str:
        proc = subprocess.run(
            ["git", "-c", "core.hooksPath=/dev/null", *args], cwd=self.repo, capture_output=True,
        )
        if check and proc.returncode != 0:
            shown = " ".join("[auth header]" if "extraheader" in a.lower() else a for a in args)
            raise GitError(f"git {shown} failed: {proc.stderr.decode('utf-8', 'replace').strip()}")
        return proc.stdout.decode("utf-8", "replace")

    # ---------- refs ----------

    def resolve(self, ref: str) -> str:
        """Resolve a branch, origin/<branch> or SHA to a commit SHA."""
        for candidate in (ref, f"origin/{ref}", f"refs/remotes/origin/{ref}"):
            out = self.run("rev-parse", "--verify", "--quiet", f"{candidate}^{{commit}}", check=False).strip()
            if out:
                return out
        raise GitError(f"ref `{ref}` not found")

    def merge_base(self, a: str, b: str) -> str:
        out = self.run("merge-base", a, b, check=False).strip()
        if not out:
            raise GitError(f"no merge base between {a[:7]} and {b[:7]} (is the clone too shallow?)")
        return out

    def fetch(self, *refspecs: str) -> None:
        """Fetch from origin. With GITHUB_TOKEN set, the token goes only into this command's
        http.extraHeader (as actions/checkout does), never into .git/config."""
        import base64
        import os
        auth: list[str] = []
        token = os.environ.get("GITHUB_TOKEN")
        if token and "github.com" in self.run("remote", "get-url", "origin", check=False):
            basic = base64.b64encode(f"x-access-token:{token}".encode()).decode()
            auth = ["-c", f"http.https://github.com/.extraheader=AUTHORIZATION: basic {basic}"]
        self.run(*auth, "fetch", "--no-tags", "--quiet", "origin", *refspecs)

    # ---------- trees and blobs ----------

    def tree(self, sha: str) -> dict[str, Entry]:
        """Regular files at `sha`, keyed by path. Symlinks and submodules are left out."""
        if sha not in self._trees:
            out = subprocess.run(
                ["git", "ls-tree", "-r", "-z", "--full-tree", sha],
                cwd=self.repo, capture_output=True, check=True,
            ).stdout.decode("utf-8", "replace")
            entries = {}
            for rec in out.split("\0"):
                if not rec:
                    continue
                meta, path = rec.split("\t", 1)
                mode, kind, blob = meta.split()
                if kind == "blob" and mode in REGULAR_MODES:
                    entries[path] = Entry(mode, blob, path)
            self._trees[sha] = entries
        return self._trees[sha]

    def _ensure_reader(self) -> subprocess.Popen:
        if self._reader is None or self._reader.poll() is not None:
            self._reader = subprocess.Popen(
                ["git", "cat-file", "--batch"], cwd=self.repo,
                stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            )
        return self._reader

    def blob(self, blob_sha: str) -> bytes:
        proc = self._ensure_reader()
        assert proc.stdin and proc.stdout
        proc.stdin.write(blob_sha.encode() + b"\n")
        proc.stdin.flush()
        header = proc.stdout.readline().decode().split()
        if len(header) < 3 or header[1] == "missing":
            raise GitError(f"blob {blob_sha} missing")
        size = int(header[2])
        data = proc.stdout.read(size)
        proc.stdout.read(1)  # trailing newline
        return data

    def read(self, sha: str, path: str) -> bytes | None:
        entry = self.tree(sha).get(path)
        return self.blob(entry.blob) if entry else None

    def materialize(self, sha: str, dest: Path, paths: list[str] | None = None) -> Path:
        """Write regular files at `sha` into `dest` so the read-only tools can search them."""
        if dest.exists():
            shutil.rmtree(dest)
        dest.mkdir(parents=True)
        root = dest.resolve()
        for path, entry in self.tree(sha).items():
            if paths is not None and path not in paths:
                continue
            target = (root / path).resolve()
            if root not in target.parents:
                continue  # defensive: never write outside dest
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(self.blob(entry.blob))
        return root

    # ---------- diff ----------

    def diff(self, base: str, head: str) -> str:
        return self.run("diff", "-M", "--no-color", "--no-ext-diff", "--no-textconv", "-U3", base, head)

    def changes(self, base: str, head: str) -> list[FileChange]:
        out = self.run("diff", "-M", "--name-status", "--no-color", "-z", base, head)
        parts = [p for p in out.split("\0") if p]
        changes, i = [], 0
        while i < len(parts):
            status = parts[i]
            if status.startswith(("R", "C")):
                changes.append(FileChange("R", parts[i + 2], parts[i + 1]))
                i += 3
            else:
                code = status[0]
                path = parts[i + 1]
                changes.append(FileChange(code, path, path if code in "MD" else None))
                i += 2
        return changes

    def close(self) -> None:
        if self._reader and self._reader.poll() is None:
            self._reader.stdin.close()  # type: ignore[union-attr]
            self._reader.wait(timeout=5)


def is_binary(data: bytes) -> bool:
    return b"\0" in data[:8192]


def decode(data: bytes) -> str:
    """UTF-8 with replacement, CRLF normalized."""
    return data.decode("utf-8", "replace").replace("\r\n", "\n")
