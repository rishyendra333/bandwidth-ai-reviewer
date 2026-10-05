"""Find candidate replay cases in a real repo's history, independently of the reviewer.

Start from follow-up commits whose message says they fix or revert something, take the function names in
their hunk headers, and use `git log -S<name>` (pickaxe) to find an earlier commit, within --days, that
changed the same name. Each pair is a candidate: the earlier commit may have broken a caller the later one
fixed. Every candidate must be confirmed by a person before it goes into eval/replay/.

    uv run python eval/mine.py --repo ~/src/some-oss-repo --limit 150 > eval/replay/candidates.yml
"""

from __future__ import annotations

import argparse
import re
import subprocess
from datetime import datetime, timedelta

import yaml

FIX_RE = r"fix|revert|broke|regression|missed|follow-?up"
HUNK_NAME = re.compile(r"^@@ [^@]+ @@ .*?\b(?:def|function|func|fn|class|public|private|static)\s+(?:\([^)]*\)\s*)?([A-Za-z_]\w*)")


def git(repo: str, *args: str) -> str:
    return subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True, errors="replace").stdout


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", required=True)
    ap.add_argument("--since", default="2.years")
    ap.add_argument("--days", type=int, default=14)
    ap.add_argument("--limit", type=int, default=150)
    ap.add_argument("--url", help="clone URL to record in the cases (default: origin's URL)")
    args = ap.parse_args()
    url = args.url or git(args.repo, "remote", "get-url", "origin").strip()

    fixes = git(args.repo, "log", "--no-merges", f"--since={args.since}", "-i", f"--grep={FIX_RE}", "-E",
                "--format=%H%x09%cI%x09%s").splitlines()
    out, seen = [], set()
    for line in fixes:
        if len(out) >= args.limit:
            break
        sha, when, subject = line.split("\t", 2)
        names = {m.group(1) for ln in git(args.repo, "show", "--format=", "-U0", sha).splitlines()
                 if (m := HUNK_NAME.match(ln))}
        fixed_at = datetime.fromisoformat(when)
        for name in sorted(names):
            if len(name) < 4:
                continue
            earlier = git(args.repo, "log", "--no-merges", f"-S{name}", "--format=%H%x09%cI%x09%s",
                          f"--until={when}", f"--since={(fixed_at - timedelta(days=args.days)).isoformat()}",
                          f"{sha}~1").splitlines()
            for e in earlier[:2]:
                esha, ewhen, esubj = e.split("\t", 2)
                if (esha, sha) in seen:
                    continue
                seen.add((esha, sha))
                out.append({
                    "repo": url, "base": f"{esha}~1", "head": esha, "held_out": False,
                    "notes": f"candidate: '{esubj}' ({ewhen[:10]}) later fixed by {sha[:10]} '{subject}' "
                             f"({when[:10]}), touching `{name}`. CONFIRM BY HAND.",
                    "expected": [{"symbol": f"?:{name}", "change": ["behavior"], "affected": ["?"]}],
                })
    print(yaml.safe_dump(out, sort_keys=False, width=120))


if __name__ == "__main__":
    main()
