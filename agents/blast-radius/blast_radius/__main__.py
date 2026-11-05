"""Command line: python -m blast_radius <command> --help"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

from .config import ConfigError, load_config, parse_config
from .gitio import Git, GitError
from .messages import CATALOG

CONFIG_PATH = ".github/bandwidth-reviewer.yml"
FAILURE_FILE = "failure.json"


def repo_root() -> Path:
    """The repo to review: $BWR_REPO if set, else the git repo you're in."""
    if os.environ.get("BWR_REPO"):
        return Path(os.environ["BWR_REPO"]).resolve()
    out = subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True)
    if out.returncode != 0:
        fail("unexpected", error="not inside a git repository")
    return Path(out.stdout.strip())


def fail(key: str, code: int = 1, **kw) -> None:
    msg = CATALOG[key]
    Path(FAILURE_FILE).write_text(json.dumps({
        "problem": msg.problem.format(**kw), "cause": msg.cause.format(**kw), "fix": msg.fix.format(**kw)}))
    print(msg.line(**kw), file=sys.stderr)
    sys.exit(code)


def get_config(git: Git, path: str | None, default_branch: str):
    try:
        if path:
            return load_config(path=path)
        try:
            data = git.read(git.resolve(default_branch), CONFIG_PATH)
        except GitError:
            data = None
        if data is None and (git.repo / CONFIG_PATH).exists():
            data = (git.repo / CONFIG_PATH).read_bytes()
        return parse_config(data.decode() if data else "", CONFIG_PATH)
    except ConfigError as e:
        fail("config_error", detail=str(e))


def model_client(args):
    if args.fake_bedrock:
        from .agent.bedrock import load_transcript
        path = Path(args.fake_bedrock)
        if not path.exists():
            path = Path(__file__).parents[1] / "tests" / "transcripts" / f"{args.fake_bedrock}.json"
        if not path.exists():
            have = sorted(p.stem for p in (Path(__file__).parents[1] / "tests" / "transcripts").glob("*.json"))
            print(f"No recorded transcript `{args.fake_bedrock}`. Recorded: {', '.join(have) or 'none'}. "
                  f"Record one with `make run FIXTURE=<name> RECORD=1`.", file=sys.stderr)
            sys.exit(2)
        return load_transcript(path)
    from .agent.bedrock import BedrockClient, RecordingClient
    client = BedrockClient()
    if args.record:
        client = RecordingClient(client, args.record)
    return client


# ---------- commands ----------

def cmd_run(args) -> None:
    from .commands import parse
    if args.comment_body is not None:
        cmd = parse(args.comment_body)
        if cmd.action == "none":
            print("Comment isn't a @bandwidth-reviewer command; nothing to do.")
            return
        if cmd.action == "help":
            text = ("**@bandwidth-reviewer commands**\n\n"
                    "- `@bandwidth-reviewer review` reviews this PR's blast radius (code outside the diff it can break)\n"
                    "- `@bandwidth-reviewer review --rerun` reviews again even if this commit was already reviewed\n"
                    "- `@bandwidth-reviewer help` shows this message\n\n"
                    "Config: `.github/bandwidth-reviewer.yml` on the default branch.")
            _maybe_comment(args, text)
            print(text)
            return
        args.rerun = args.rerun or cmd.rerun
        if cmd.unknown:
            body = CATALOG["unknown_reviewer"].render(name=cmd.unknown[0])
            _maybe_comment(args, body)
            print(body)
            return
    root = Path(args.repo_path).resolve() if args.repo_path else repo_root()
    git = Git(root)
    cfg = get_config(git, args.config, args.default_branch)
    model_id = args.model or os.environ.get("MODEL_ID") or cfg.model
    if args.no_llm:
        model_id = "none"

    title = body = ""
    number = args.pr
    repo = args.repo or os.environ.get("GITHUB_REPOSITORY") or f"local/{root.name}"
    merge_base = None
    gh = None
    suppress: set[str] = set()
    if number:
        token = os.environ.get("GITHUB_TOKEN")
        if not token:
            fail("missing_token")
        from .github import GitHub, suppressed_fingerprints
        gh = GitHub(token, repo)
        pr = gh.pr(number)
        title, body = pr.get("title") or "", pr.get("body") or ""
        base_sha = pr["base"]["sha"]
        try:
            git.fetch(base_sha, f"+refs/pull/{number}/head:refs/remotes/blast-radius/pr-{number}")
            head = git.resolve(f"refs/remotes/blast-radius/pr-{number}")
            compare = gh._req("GET", f"/repos/{repo}/compare/{base_sha}...{head}")
            merge_base = compare["merge_base_commit"]["sha"]
            git.fetch(merge_base)
        except GitError as e:
            fail("fetch_failed", error=str(e))
        base = base_sha
        if not args.rerun:
            done = gh.reviewed_shas(number)
            if head in done or head[:7] in done:
                url = done.get(head) or done.get(head[:7])
                msg = (f"Already reviewed `{head[:7]}`: {url}\n\n"
                       "Comment `@bandwidth-reviewer review --rerun` to review it again.")
                _maybe_comment(args, msg, gh, number)
                print(msg)
                return
        suppress = suppressed_fingerprints(gh.feedback(number))
    else:
        try:
            base = git.resolve(args.base)
            head = git.resolve(args.head)
        except GitError as e:
            ref = args.head if "`" + args.head + "`" in str(e) else args.base
            fail("ref_not_found", ref=ref)
        if args.merge_base:
            # Given explicitly (e.g. by the eval runner, which fetches only the commits it needs).
            try:
                merge_base = git.resolve(args.merge_base)
            except GitError:
                fail("ref_not_found", ref=args.merge_base)
        else:
            try:
                merge_base = git.merge_base(base, head)
            except GitError:
                fail("no_merge_base", base=args.base)

    client = None if model_id.lower() == "none" else model_client(args)
    from .pipeline import review
    from .agent.bedrock import ConverseRuleError
    try:
        result = review(git, cfg, repo, base, head, model_client=client, model_id=model_id, title=title, body=body,
                        pr_number=number, merge_base=merge_base, suppress=suppress, run_url=args.run_url,
                        use_graph=not args.no_graph, workers=args.workers)
    except ConverseRuleError as e:
        print(f"Recorded transcript doesn't match this run: {e}", file=sys.stderr)
        sys.exit(2)

    Path(args.log).write_text(json.dumps(result.log, indent=2, default=str))
    _write_step_summary(result)
    if args.post and number and gh:
        from .github import GitHubError, post_review
        current = gh.pr(number)["head"]["sha"]
        body_md = result.summary_md
        comments = result.comments
        if current != head:
            body_md = (f"> ⚠️ New commits were pushed while this ran. This review covers `{head[:7]}`; "
                       f"comment `@bandwidth-reviewer review` again for `{current[:7]}`.\n\n" + body_md)
            comments = []   # line numbers may not match the new head
        try:
            posted = post_review(gh, number, head, body_md, comments)
        except GitHubError as e:
            if e.status == 403:
                fail("post_forbidden")
            raise
        print(f"Posted review with {len(comments)} inline comment(s): {posted.get('html_url')}")
    else:
        print(result.summary_md)
        for c in result.comments:
            print(f"\n--- inline at {c['path']}:{c['line']}\n{c['body']}")
        print(f"\n(run log: {args.log}; not posted{'' if number else ' — local run'})", file=sys.stderr)


def _maybe_comment(args, body, gh=None, number=None) -> None:
    if not (args.post and (number or args.pr)):
        return
    if gh is None:
        from .github import GitHub
        gh = GitHub(os.environ["GITHUB_TOKEN"], args.repo or os.environ["GITHUB_REPOSITORY"])
    gh.comment(number or args.pr, body)


def _write_step_summary(result) -> None:
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if not path:
        return
    a = result.agent
    lines = ["## Blast radius run", "",
             f"- Changed symbols: {len(result.changes.symbols)}",
             f"- Findings: {len(result.agg.inline)} inline, {len(result.agg.summary_only)} summary-only",
             f"- Model: {result.stats.model}, status {a.status if a else 'skipped'}"
             + (f" ({a.error_class}: {a.detail})" if a and a.error_class else ""),
             f"- Turns {a.turns if a else 0}, tokens {result.stats.input_tokens} in / {result.stats.output_tokens} out, "
             f"estimated cost ${result.stats.cost:.4f}",
             f"- Duration {result.stats.seconds:.0f} s"]
    with open(path, "a") as f:
        f.write("\n".join(lines) + "\n")


def cmd_index(args) -> None:
    from .graph.build import build_graph
    root = repo_root()
    git = Git(root)
    cfg = get_config(git, args.config, args.default_branch)
    t = time.monotonic()
    graph, idx = build_graph(git, git.resolve(args.rev), f"local/{root.name}", cfg.all_ignores, cfg.test_globs,
                             cfg.br.entry_points, out=args.out, workers=args.workers)
    print(json.dumps({**graph.counts(), "text_only_files": len(idx.text_only), "skipped": len(idx.skipped),
                      "seconds": round(time.monotonic() - t, 2), "out": args.out}, indent=2))


def cmd_query(args) -> None:
    from .graph.build import build_graph
    from .graph.store import Graph
    from .graph.walk import walk_callers
    root = repo_root()
    git = Git(root)
    cfg = get_config(git, args.config, args.default_branch)
    if args.graph and Path(args.graph).exists():
        graph = Graph(args.graph, create=False)
    else:
        graph, _ = build_graph(git, git.resolve(args.rev), f"local/{root.name}", cfg.all_ignores, cfg.test_globs,
                               cfg.br.entry_points, workers=args.workers)
    rows = graph.find(args.name)
    if not rows:
        print(f"No symbol named `{args.name}`.")
        return
    for r in rows:
        if args.what == "callers":
            w = walk_callers(graph, r["id"], args.depth, cfg.br.hub_threshold)
            print(f"{r['id']}  ({r['in_degree']} direct callers{', hub' if w.hub else ''})")
            for n in w.nodes:
                tag = " [test]" if n.is_test else " [entry point]" if n.is_entry else ""
                print(f"  {'  ' * (n.hop - 1)}← {n.qualname}  {n.file}:{n.line}  conf {n.confidence:.2f}{tag}")
        else:
            print(r["id"])
            for c in graph.callees_of(r["id"]):
                print(f"  → {c['qualname']}  ({c['dst_file']}) line {c['line']}  conf {c['confidence']:.2f}")


def cmd_changes(args) -> None:
    from .changes import detect_changes
    from .context import build_context
    root = repo_root()
    git = Git(root)
    cfg = get_config(git, args.config, args.default_branch)
    ctx = build_context(git, f"local/{root.name}", git.resolve(args.base), git.resolve(args.head))
    cs = detect_changes(git, ctx, ctx.repo, cfg.all_ignores, cfg.test_globs, cfg.br.contract_globs)
    for s in cs.symbols:
        old = f"  (was `{s.old_name}`{' in ' + s.old_file if s.old_file and s.old_file != s.file else ''})" \
            if s.old_name and s.old_name != s.name or (s.old_file and s.old_file != s.file) else ""
        print(f"{', '.join(sorted(s.classes)):22} {s.qualname}  {s.file}{old}  comment line {s.anchor_line}")
    for s in cs.added:
        print(f"{'added':22} {s.qualname}  {s.file}")
    for p in cs.contract_files:
        print(f"{'contract':22} {p}")
    for p in cs.unparsed:
        print(f"{'unparsed':22} {p}")


def cmd_grammars(args) -> None:
    import tree_sitter_language_pack as pack
    from .graph.languages import PREFETCH
    langs = args.languages or PREFETCH
    try:
        pack.download(langs)
    except Exception as e:  # network or checksum errors from the language pack
        print(f"Grammar download failed: {e}\nRetry with: python -m blast_radius grammars", file=sys.stderr)
        sys.exit(1)
    print(f"Grammars ready in {pack.cache_dir()}: {', '.join(sorted(pack.downloaded_languages()))}")


def cmd_doctor(args) -> None:
    ok = True

    def check(label, passed, fix=""):
        nonlocal ok
        ok &= passed
        print(f"{'✅' if passed else '❌'} {label}" + ("" if passed else f"\n   → {fix}"))

    check("git installed", shutil.which("git") is not None, "install git")
    import tree_sitter_language_pack as pack
    have = set(pack.downloaded_languages())
    missing = [lang for lang in ("python", "javascript", "typescript", "go") if lang not in have]
    check(f"grammars installed ({', '.join(sorted(have)) or 'none'})", not missing,
          f"missing {', '.join(missing)}: run `make setup` or `python -m blast_radius grammars`")
    if not os.environ.get("GITHUB_TOKEN"):
        print("ℹ️  GITHUB_TOKEN not set: fine for local runs; needed only for --pr "
              "(export GITHUB_TOKEN=$(gh auth token))")
    root = repo_root()
    git = Git(root)
    cfg = get_config(git, args.config, args.default_branch)
    model_id = args.model or os.environ.get("MODEL_ID") or cfg.model
    if model_id.lower() == "none":
        print("ℹ️  model is `none`: skipping AWS checks")
    else:
        have_creds = True
        if os.environ.get("AWS_BEARER_TOKEN_BEDROCK"):
            # A Bedrock API key only works for Bedrock, so STS can't confirm it; the model check below does.
            print("ℹ️  using AWS_BEARER_TOKEN_BEDROCK (Bedrock API key)")
        else:
            try:
                import boto3
                ident = boto3.client("sts").get_caller_identity()
                check(f"AWS credentials ({ident['Arn']})", True)
            except Exception as e:  # botocore NoCredentialsError, ClientError
                have_creds = type(e).__name__ != "NoCredentialsError"
                check("AWS credentials", False, f"{type(e).__name__}: set AWS_PROFILE, or AWS_BEARER_TOKEN_BEDROCK, "
                      "or AWS_ACCESS_KEY_ID/AWS_SECRET_ACCESS_KEY")
        if not have_creds:
            # Without any credentials the model check can only fail, and its "access denied" text would mislead.
            print(f"⏭️  Bedrock model {model_id}: skipped: no AWS credentials")
            sys.exit(0 if ok else 1)
        try:
            from .agent.bedrock import BedrockClient
            resp = BedrockClient().converse(
                modelId=model_id, messages=[{"role": "user", "content": [{"text": "Call the ping tool."}]}],
                toolConfig={"tools": [{"toolSpec": {"name": "ping", "description": "Reply ping.",
                                                    "inputSchema": {"json": {"type": "object", "properties": {}}}}}]},
                inferenceConfig={"maxTokens": 200})
            check(f"Bedrock model {model_id} answers with tool use (stopReason {resp['stopReason']})",
                  resp["stopReason"] == "tool_use", "the model answered but didn't call the tool; try another model")
        except Exception as e:  # botocore ClientError and friends
            code = getattr(e, "response", {}).get("Error", {}).get("Code", type(e).__name__)
            check(f"Bedrock model {model_id}", False, CATALOG["model_access"].line(model=model_id, error=code))
    sys.exit(0 if ok else 1)


def cmd_feedback(args) -> None:
    from .github import GitHub
    token = os.environ.get("GITHUB_TOKEN") or fail("missing_token")
    gh = GitHub(token, args.repo or os.environ.get("GITHUB_REPOSITORY", ""))
    rows = gh.feedback(args.pr)
    out = Path(args.out)
    existing = json.loads(out.read_text()) if out.exists() else []
    existing = [r for r in existing if not (r.get("pr") == args.pr)] + [{**r, "pr": args.pr} for r in rows]
    out.write_text(json.dumps(existing, indent=2))
    for r in rows:
        print(f"{r['id']}: 👍 {r['up']} 👎 {r['down']}{' resolved' if r['resolved'] else ''}  {r['url']}")
    print(f"Saved {len(rows)} finding(s) to {out}")


def cmd_report_failure(args) -> None:
    from .github import GitHub
    info = json.loads(Path(FAILURE_FILE).read_text()) if Path(FAILURE_FILE).exists() else {
        "problem": "The blast radius review failed", "cause": "an unexpected error",
        "fix": "open the Actions run log below"}
    body = (f"😕 **{info['problem']}**\n\nLikely cause: {info['cause']}\n\nWhat to do: {info['fix']}"
            + (f"\n\n[Actions run]({args.run_url})" if args.run_url else ""))
    GitHub(os.environ["GITHUB_TOKEN"], args.repo or os.environ["GITHUB_REPOSITORY"]).comment(args.pr, body)


def cmd_eval(args) -> None:
    from .evalharness import main as eval_main
    eval_main(args)


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(prog="blast_radius", description="Blast radius reviewer")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def common(p):
        p.add_argument("--config", help="config file (default: .github/bandwidth-reviewer.yml on the default branch)")
        p.add_argument("--default-branch", default="main")
        p.add_argument("--workers", type=int, default=None, help="parser processes (0 = parse in-process)")

    p = sub.add_parser("run", help="review a branch, commit range or PR (prints unless --post)")
    common(p)
    p.add_argument("--base", default="main")
    p.add_argument("--head", default="HEAD")
    p.add_argument("--merge-base", help="use this commit as the merge base instead of computing it "
                   "(for shallow clones that lack the shared history)")
    p.add_argument("--pr", type=int, help="review a GitHub PR (needs GITHUB_TOKEN)")
    p.add_argument("--repo", help="owner/name (default: $GITHUB_REPOSITORY)")
    p.add_argument("--repo-path", help="path to the git repo (default: current repo)")
    p.add_argument("--model", help="Bedrock model ID, or `none`")
    p.add_argument("--no-llm", action="store_true", help="rules and impact summary only (same as --model none)")
    p.add_argument("--no-graph", action="store_true", help="agent gets only read_file/grep/get_diff (eval arm 2)")
    p.add_argument("--fake-bedrock", metavar="TRANSCRIPT", help="replay a recorded transcript instead of Bedrock")
    p.add_argument("--record", metavar="PATH", help="save Bedrock responses to replay later")
    p.add_argument("--post", action="store_true", help="post the review to the PR")
    p.add_argument("--rerun", action="store_true", help="review even if this commit was already reviewed")
    p.add_argument("--comment-body", help="the triggering comment, to parse reviewer names")
    p.add_argument("--run-url")
    p.add_argument("--log", default="run-log.json")
    p.set_defaults(fn=cmd_run)

    p = sub.add_parser("index", help="build the code graph for a commit")
    common(p)
    p.add_argument("--rev", default="HEAD")
    p.add_argument("--out", default="graph.sqlite")
    p.set_defaults(fn=cmd_index)

    p = sub.add_parser("query", help="callers or callees of a symbol")
    common(p)
    p.add_argument("what", choices=["callers", "callees"])
    p.add_argument("name")
    p.add_argument("--depth", type=int, default=3)
    p.add_argument("--rev", default="HEAD")
    p.add_argument("--graph", help="use a graph built by `index` instead of rebuilding")
    p.set_defaults(fn=cmd_query)

    p = sub.add_parser("changes", help="list changed symbols between two refs")
    common(p)
    p.add_argument("--base", default="main")
    p.add_argument("--head", default="HEAD")
    p.set_defaults(fn=cmd_changes)

    p = sub.add_parser("grammars", help="download tree-sitter grammars (run at install time)")
    p.add_argument("languages", nargs="*")
    p.set_defaults(fn=cmd_grammars)

    p = sub.add_parser("doctor", help="check tools, grammars, credentials and model access")
    common(p)
    p.add_argument("--model")
    p.set_defaults(fn=cmd_doctor)

    p = sub.add_parser("feedback", help="collect 👍/👎 and resolved threads on a PR's findings")
    p.add_argument("--pr", type=int, required=True)
    p.add_argument("--repo")
    p.add_argument("--out", default="eval/feedback.json")
    p.set_defaults(fn=cmd_feedback)

    p = sub.add_parser("report-failure", help="post the failure comment (used by the workflow)")
    p.add_argument("--pr", type=int, required=True)
    p.add_argument("--repo")
    p.add_argument("--run-url")
    p.set_defaults(fn=cmd_report_failure)

    p = sub.add_parser("eval", help="run the evaluation harness")
    p.add_argument("--set", default="fixtures", choices=["fixtures", "replay", "all"])
    p.add_argument("--arms", default="3", help="comma list: 1 diff-only, 2 agent without graph, 3 blast radius")
    p.add_argument("--runs", type=int, default=1)
    p.add_argument("--only", nargs="*")
    p.add_argument("--model")
    p.add_argument("--no-llm", action="store_true")
    p.add_argument("--yes", action="store_true", help="confirm a large run")
    p.add_argument("--report", default="eval/eval-report.md")
    p.set_defaults(fn=cmd_eval)

    args = ap.parse_args(argv)
    try:
        args.fn(args)
    except SystemExit:
        raise
    except GitError as e:
        fail("unexpected", error=str(e))
    except Exception as e:  # last resort: still leave failure.json for the workflow's failure comment
        Path(FAILURE_FILE).write_text(json.dumps(
            {"problem": "The blast radius review failed", "cause": f"{type(e).__name__}: {str(e)[:200]}",
             "fix": "open the Actions run log; if it repeats, file an issue with the run link"}))
        raise


if __name__ == "__main__":
    main()
