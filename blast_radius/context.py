"""Everything about the change under review: pinned SHAs, merge base, diff and commentable lines."""

from __future__ import annotations

from dataclasses import dataclass, field

from unidiff import PatchSet

from .gitio import FileChange, Git


@dataclass
class Hunk:
    source_start: int
    source_len: int
    target_start: int
    target_len: int
    target_lines: list[int]        # RIGHT-side line numbers in this hunk (added + context)


@dataclass
class FileDiff:
    path: str
    old_path: str | None
    status: str
    patch: str = ""
    hunks: list[Hunk] = field(default_factory=list)
    valid: set[int] = field(default_factory=set)       # commentable RIGHT-side lines
    added: set[int] = field(default_factory=set)       # lines added or changed by the PR
    removed_base: set[int] = field(default_factory=set)  # base-side line numbers removed


@dataclass
class ReviewContext:
    repo: str                      # "owner/name"
    base: str
    head: str
    merge_base: str
    files: dict[str, FileDiff]     # keyed by head path (base path for deleted files)
    title: str = ""
    body: str = ""
    pr_number: int | None = None

    def is_added_line(self, path: str, line: int) -> bool:
        fd = self.files.get(path)
        return bool(fd and line in fd.added)

    def anchor_in_range(self, path: str, start: int, end: int) -> int | None:
        """A commentable line for a symbol at [start, end]: first added line, else first valid line."""
        fd = self.files.get(path)
        if not fd:
            return None
        added = sorted(x for x in fd.added if start <= x <= end)
        if added:
            return added[0]
        valid = sorted(x for x in fd.valid if start <= x <= end)
        return valid[0] if valid else None

    def anchor_for_base_line(self, path: str, base_line: int) -> int | None:
        """A commentable RIGHT-side line near where a base line was removed."""
        fd = self.files.get(path)
        if not fd:
            return None
        for h in fd.hunks:
            if h.source_start <= base_line < h.source_start + max(h.source_len, 1) and h.target_lines:
                offset = base_line - h.source_start
                target = h.target_start + offset
                return min(h.target_lines, key=lambda t: abs(t - target))
        return None


def parse_diff(diff_text: str, changes: list[FileChange]) -> dict[str, FileDiff]:
    status = {c.path: c for c in changes}
    files: dict[str, FileDiff] = {}
    if not diff_text.strip():
        return files
    for pf in PatchSet(diff_text):
        path = pf.path if not pf.is_removed_file else pf.source_file.removeprefix("a/")
        if pf.is_rename:
            path = pf.target_file.removeprefix("b/")
        ch = status.get(path)
        fd = FileDiff(path=path, old_path=ch.old_path if ch else None, status=ch.status if ch else "M",
                      patch=str(pf))
        for h in pf:
            tl = []
            for line in h:
                if line.is_added:
                    fd.added.add(line.target_line_no)
                    fd.valid.add(line.target_line_no)
                    tl.append(line.target_line_no)
                elif line.is_context:
                    fd.valid.add(line.target_line_no)
                    tl.append(line.target_line_no)
                elif line.is_removed:
                    fd.removed_base.add(line.source_line_no)
            fd.hunks.append(Hunk(h.source_start, h.source_length, h.target_start, h.target_length, tl))
        files[path] = fd
    for ch in changes:   # binary files and pure renames have no hunks
        files.setdefault(ch.path, FileDiff(path=ch.path, old_path=ch.old_path, status=ch.status))
    return files


def build_context(git: Git, repo: str, base: str, head: str, merge_base: str | None = None,
                  title: str = "", body: str = "", pr_number: int | None = None) -> ReviewContext:
    mb = merge_base or git.merge_base(base, head)
    changes = git.changes(mb, head)
    files = parse_diff(git.diff(mb, head), changes)
    return ReviewContext(repo=repo, base=base, head=head, merge_base=mb, files=files,
                         title=title, body=body, pr_number=pr_number)
