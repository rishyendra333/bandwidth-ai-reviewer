"""The learner: who counts, extraction (model and fallback), clustering, linter filtering and rendering."""


def c(author, body, pr=1, assoc="MEMBER", n=0, **kw):
    return {"pr": pr, "author": author, "author_association": assoc, "body": body, "path": "src/a.py",
            "line": 3, "url": f"https://github.com/o/r/pull/{pr}#discussion_r{pr}{n}{author}",
            "created_at": f"2026-10-{pr:02d}T00:00:00Z", **kw}


PRINT = "Please don't leave print( calls in, use the logger."
HTTP = "Use `http_client.get` instead of `requests.get` here."


class FakeSDK:
    """sdk_like for the learner: answers submit_labels from a function of the batch prompt."""

    def __init__(self, label_fn, available=True):
        self.label_fn, self.available, self.calls = label_fn, available, []

    def model_available(self):
        return self.available

    def structured(self, system, prompt, tool_name, schema):
        assert tool_name == "submit_labels" and "labels" in schema
        self.calls.append(prompt)
        return self.label_fn(prompt)


def test_keeps_rule_from_two_reviewers_and_drops_single_reviewer_rule(learner, cmd):
    comments = [c("alice", PRINT, 1), c("bob", PRINT, 2), c("alice", PRINT, 3),
                c("carol", HTTP, 4), c("carol", HTTP, 5), c("carol", HTTP, 6)]
    md, stats = learner.learn(comments, None, {})
    rules = cmd.parse_conventions(md).rules
    assert [r.title for r in rules] == ["Use the logger, not print or console.log"]
    r = rules[0]
    assert r.id == "C-01" and r.seen == 3 and r.reviewers == 2
    assert len(r.examples) == 3 and all(u.startswith("https://github.com/o/r/pull/") for _, u in r.examples)
    assert stats["kept"] == 1 and stats["dropped_rare"] == ["Use `http_client.get` instead of `requests.get`"]
    assert stats["model_used"] is False and stats["fallback_batches"] == 1


def test_bots_and_reviewers_without_write_access_are_ignored(learner):
    comments = [c("alice", PRINT, 1), c("bob", PRINT, 2),
                c("dependabot[bot]", PRINT, 3), c("bandwidth-reviewer", PRINT, 4),
                c("ci", PRINT, 5, author_type="Bot"), c("drive-by", PRINT, 6, assoc="CONTRIBUTOR"),
                c("someone", PRINT, 7, assoc="NONE")]
    md, stats = learner.learn(comments, None, {})
    assert stats["kept"] == 0 and stats["comments_counted"] == 2
    assert stats["skipped_bots"] == 3 and stats["skipped_no_write_access"] == 2
    assert "No conventions were asked for often enough yet" in md


def test_linter_enforced_rules_are_dropped(learner, cmd):
    body = "Line is too long, please wrap at 100 chars."
    comments = [c("alice", body, 1), c("bob", body, 2), c("carol", body, 3),
                c("alice", PRINT, 4), c("bob", PRINT, 5), c("carol", PRINT, 6)]
    md, stats = learner.learn(comments, None, {"pyproject.toml": "[project]\nname='x'\n\n[tool.ruff]\nline-length = 100\n"})
    titles = [r.title for r in cmd.parse_conventions(md).rules]
    assert titles == ["Use the logger, not print or console.log"]
    assert stats["linters"] == ["ruff"]
    assert stats["dropped_linter"] == ["Keep lines within the line-length limit"]
    # without a linter configured the same rule is kept
    md2, _ = learner.learn(comments, None, {})
    assert len(cmd.parse_conventions(md2).rules) == 2


def test_detect_linters(learner):
    files = {".eslintrc.json": "{}", ".prettierrc": "{}", "setup.cfg": "[flake8]\nmax-line-length=100\n",
             "pyproject.toml": "[tool.black]\nline-length = 88\n", "README.md": "ruff"}
    assert learner.detect_linters(files) == ["black", "eslint", "flake8", "prettier"]
    assert learner.detect_linters({"pyproject.toml": "[project]\nname='x'\n"}) == []


def test_model_labels_are_batched_and_clustered(learner, cmd):
    bodies = ["We always go through the shared http client", "Don't call requests directly, use our http client",
              "Use the HTTP client wrapper please", "Nice work!"]
    comments = [c(["alice", "bob", "carol", "dave"][i % 4], bodies[i % 4] + f" ({i})", pr=i + 1, n=i)
                for i in range(30)]

    def labels(prompt):
        n = prompt.count("\n### ")
        out = []
        for i in range(n):
            idx_line = prompt.split(f"### {i} (")[1].split("\n", 2)[1]
            if "Nice work" in idx_line:
                out.append({"index": i, "label": "praise"})
            else:
                title = ["Use the shared HTTP client", "Use the shared HTTP client wrapper",
                         "Use shared HTTP client"][i % 3]
                out.append({"index": i, "label": "convention", "key": f"k{i % 3}", "title": title,
                            "description": "Go through http_client for retries.", "category": "api-usage",
                            "applies_to": ["src/**/*.py"], "pattern": "\\brequests\\.get\\("})
        return {"labels": out}

    sdk = FakeSDK(labels)
    md, stats = learner.learn(comments, sdk, {})
    assert len(sdk.calls) == 2                        # 25 + 5
    assert stats["model_used"] and stats["model_batches"] == 2
    rules = cmd.parse_conventions(md).rules
    assert len(rules) == 1                            # three keys, merged by title-token Jaccard
    r = rules[0]
    assert r.title.startswith("Use") and "HTTP client" in r.title
    assert r.applies_to == ["src/**/*.py"] and r.pattern == "\\brequests\\.get\\("
    assert r.reviewers == 3 and r.seen == stats["observations"]


def test_model_cannot_add_unsafe_pattern_or_label_out_of_range(learner):
    comments = [c(a, "use the client", pr=i + 1) for i, a in enumerate(["alice", "bob", "carol"])]

    def labels(prompt):
        return {"labels": [{"index": 0, "label": "convention", "title": "Use the client", "pattern": "(a+)+"},
                           {"index": 1, "label": "convention", "title": "Use the client", "pattern": "(a+)+"},
                           {"index": 7, "label": "convention", "title": "Ghost"},
                           {"index": "x", "label": "convention", "title": "Bad index"}]}
    obs = learner.extract_rules(learner.filter_comments(comments)[0], FakeSDK(labels))
    assert [o.title for o in obs] == ["Use the client", "Use the client"]
    assert all(o.pattern is None for o in obs)


def test_no_model_fallback_and_failed_batch_fallback(learner):
    comments = learner.filter_comments([c("alice", PRINT, 1), c("bob", HTTP, 2), c("carol", "Looks good to me!", 3)])[0]
    obs = learner.extract_rules(comments, None)
    assert [o.source for o in obs] == ["keywords", "phrase"]
    assert obs[1].pattern == "\\brequests\\.get" and obs[1].title == "Use `http_client.get` instead of `requests.get`"
    # a model that doesn't answer falls back batch by batch
    stats = {}
    obs2 = learner.extract_rules(comments, FakeSDK(lambda p: None), stats=stats)
    assert len(obs2) == 2 and stats == {"fallback_batches": 1}
    # an unavailable model isn't called at all
    sdk = FakeSDK(lambda p: {"labels": []}, available=False)
    learner.extract_rules(comments, sdk)
    assert sdk.calls == []


def test_learned_file_round_trips_into_the_reviewer(learner, cmd):
    comments = [c("alice", HTTP, 1), c("bob", HTTP, 2), c("carol", HTTP, 3)]
    md, _ = learner.learn(comments, None, {})
    assert md.startswith("# Conventions")
    assert "Proposed by @bandwidth-reviewer learn. Edit and commit this file to " \
           "`.github/bandwidth-reviewer/conventions.md`." in md
    rules = cmd.parse_conventions(md).rules
    assert [r.id for r in rules] == ["C-01"]
    assert rules[0].pattern == "\\brequests\\.get"      # 3 comments agree on the pattern
    assert cmd.render(rules) == md
