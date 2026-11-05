"""The whole product on one PR, offline: no AWS, no GitHub, no model key.

    uv run python scripts/demo.py            # rules only (no model)
    uv run python scripts/demo.py --live     # with Bedrock (AWS_BEARER_TOKEN_BEDROCK set in your terminal)

It builds a small repo whose PR has one problem for each agent, sends `@bandwidth-reviewer review all` through
the real pipeline (ingress → dispatcher → Step Functions, simulated → fetch → prepare → the five agents →
aggregate → post) against moto (S3, DynamoDB, SQS) and a fake GitHub, and prints what GitHub would show:
the status comment, the check run, the review summary and each inline comment.
"""

from __future__ import annotations

import argparse
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

BASE = {
    "app/__init__.py": "",
    "app/pricing.py": "def segment_count(text, region):\n    return max(1, -(-len(text) // 153))\n",
    "app/bulk_send.py": ("from app.pricing import segment_count\n\n\n"
                         "def estimate(messages):\n    return sum(segment_count(m, 'us') for m in messages)\n"),
    "app/db.py": "def find_user(cursor, user_id):\n    cursor.execute('SELECT * FROM users WHERE id = ?', (user_id,))\n"
                 "    return cursor.fetchone()\n",
    "infra/main.tf": 'resource "aws_instance" "api" {\n  ami           = "ami-123"\n  instance_type = "t3.small"\n}\n',
    "tests/test_pricing.py": ("from app.pricing import segment_count\n\n\n"
                              "def test_short():\n    assert segment_count('hi', 'us') == 1\n"),
    ".github/bandwidth-reviewer/conventions.md": (
        "# Conventions\n\n### C-01: Use the shared HTTP client\nCall `app.http.get`, never `requests.get` directly.\n"
        "Applies to: `app/**/*.py`\nPattern: `\\brequests\\.get\\(`\nSeverity: medium\n"),
}
HEAD = {
    # blast radius: the signature changed; bulk_send.py still passes two arguments
    "app/pricing.py": "def segment_count(text):\n    return max(1, -(-len(text) // 153))\n",
    # security: SQL built from an f-string; and a hard-coded key
    "app/db.py": ("def find_user(cursor, user_id):\n    cursor.execute(f\"SELECT * FROM users WHERE id = {user_id}\")\n"
                  "    return cursor.fetchone()\n\n\nAWS_KEY = \"AKIA" + "Z7Q2" * 4 + "\"\n"),
    # tests + conventions + infra: a new untested function that calls requests.get without a timeout
    "app/webhooks.py": ("import requests\n\n\ndef notify(url, payload):\n    if not url:\n        return None\n"
                        "    return requests.get(url, params=payload)\n"),
    # infra: an instance size jump and a NAT gateway
    "infra/main.tf": ('resource "aws_instance" "api" {\n  ami           = "ami-123"\n  instance_type = "m5.2xlarge"\n}\n\n'
                      'resource "aws_nat_gateway" "egress" {\n  subnet_id     = "subnet-1"\n  allocation_id = "eip-1"\n}\n'),
}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--live", action="store_true", help="call Bedrock (needs AWS credentials in your shell)")
    args = ap.parse_args()

    from bwr.aws.local import LocalAWS, comment_payload
    from bwr.github.fake import FakeGitHub
    from bwr.testing import make_repo

    with tempfile.TemporaryDirectory() as tmp:
        repo_path, base, head = make_repo(Path(tmp) / "src", BASE, HEAD)
        gh = FakeGitHub()
        gh.add_pr("acme/messaging", 42, head, base, title="Simplify segment counting and add webhooks",
                  body="Drops the unused region argument.")
        with LocalAWS(gh, repo_path, agents_dir=ROOT / "agents", clients_mode="auto" if args.live else "none",
                      tmp_dir=Path(tmp) / "lambda") as env:
            res = env.run("issue_comment", comment_payload("acme/messaging", 42, "@bandwidth-reviewer review all"))
        run_id = res.run_ids[0] if res.run_ids else None
        status = gh.status_comments()
        print("=" * 100)
        print("STATUS COMMENT (edited in place)")
        for i, e in enumerate(status[0]["edits"] if status else []):
            print(f"  [{i}] {e.splitlines()[0]}")
        print(f"  [final] {status[0]['body'].splitlines()[0] if status else '(none)'}")
        print("=" * 100)
        for check in gh.check_runs.values():
            print(f"CHECK RUN: {check['name']} · {check['status']} · {check.get('conclusion')}")
        print("=" * 100)
        reviews = gh.posted_reviews()
        if not reviews:
            print("No review was posted. Execution:", res.executions.get(run_id))
            return 1
        review = reviews[0]
        print("REVIEW SUMMARY\n")
        print(review["body"])
        for c in review["comments"]:
            where = f"{c['path']}:{c.get('start_line', '')}{'-' if c.get('start_line') else ''}{c['line']}"
            print("\n" + "-" * 100 + f"\nINLINE COMMENT on {where}\n")
            print(c["body"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
