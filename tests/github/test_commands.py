import pytest

from bwr.github.commands import edit_distance, is_near_miss, parse_command
from bwr.registry import Registry


class _M:
    def __init__(self, name, aliases, priority=50):
        self.name, self.aliases, self.priority, self.version, self.summary = name, aliases, priority, "1.0.0", name


class _A:
    def __init__(self, name, aliases, priority=50):
        self.manifest = _M(name, aliases, priority)


@pytest.fixture
def reg():
    r = Registry()
    for name, aliases, prio in (("security", [], 10), ("tests", ["test-gaps"], 30), ("conventions", ["style"], 40),
                                ("blast-radius", ["impact"], 20), ("infra", ["perf", "cost"], 50)):
        r.agents[name] = _A(name, aliases, prio)
        for a in aliases:
            r.aliases[a] = name
    return r


def test_not_addressed_to_the_bot():
    assert parse_command("LGTM, thanks") is None
    assert parse_command("") is None
    assert parse_command(None) is None
    assert parse_command("Please ask @bandwidth-reviewer later") is None   # handle not at the start


def test_review_default(reg):
    c = parse_command("@bandwidth-reviewer review", registry=reg)
    assert c.kind == "review" and c.agents == [] and not c.run_all and not c.full


def test_review_named_agents_and_aliases(reg):
    c = parse_command("@bandwidth-reviewer review security impact style", registry=reg)
    assert c.agents == ["security", "blast-radius", "conventions"]
    c = parse_command("@bandwidth-reviewer review perf,test-gaps cost", registry=reg)
    assert c.agents == ["infra", "tests"]


def test_review_all_and_full(reg):
    c = parse_command("@bandwidth-reviewer review all", registry=reg)
    assert c.run_all and c.agents == []
    c = parse_command("@bandwidth-reviewer review --full", registry=reg)
    assert c.full and c.kind == "review"
    c = parse_command("@Bandwidth-Reviewer REVIEW security --full", registry=reg)
    assert c.full and c.agents == ["security"]


def test_unknown_agent_gets_a_suggestion_and_valid_ones_still_run(reg):
    c = parse_command("@bandwidth-reviewer review secuirty tests", registry=reg)
    assert c.agents == ["tests"]
    assert c.unknown == {"secuirty": "security"}
    c = parse_command("@bandwidth-reviewer review zzzzzz", registry=reg)
    assert c.unknown == {"zzzzzz": None}


def test_only_the_first_line_counts(reg):
    c = parse_command("\n  @bandwidth-reviewer review security\n@bandwidth-reviewer cancel", registry=reg)
    assert c.kind == "review" and c.agents == ["security"]
    assert parse_command("looks good\n@bandwidth-reviewer review") is None


@pytest.mark.parametrize("word", ["cancel", "status", "learn", "help"])
def test_simple_commands(word):
    assert parse_command(f"@bandwidth-reviewer {word}").kind == word


def test_bare_handle_is_help():
    assert parse_command("@bandwidth-reviewer").kind == "help"


def test_dismiss():
    c = parse_command("@bandwidth-reviewer dismiss wrong the value is validated upstream")
    assert c.kind == "dismiss" and c.dismiss == "wrong" and c.reason == "the value is validated upstream"
    c = parse_command("@bandwidth-reviewer dismiss wontfix")
    assert c.dismiss == "wontfix" and c.reason == ""
    c = parse_command("@bandwidth-reviewer dismiss won't-fix legacy")
    assert c.dismiss == "wontfix"
    c = parse_command("@bandwidth-reviewer dismiss")
    assert c.kind == "invalid" and "dismiss wrong" in c.error


def test_unknown_command_suggests():
    c = parse_command("@bandwidth-reviewer reveiw")
    assert c.kind == "invalid" and "`@bandwidth-reviewer review`" in c.error


@pytest.mark.parametrize("text", ["@bandwidth-review review", "@bandwidthreviewer review",
                                  "hey @bandwidth-reviwer can you look", "@bandwith-reviewer"])
def test_near_miss(text):
    c = parse_command(text)
    assert c is not None and c.kind == "near_miss" and not c.is_command


def test_not_near_miss():
    assert parse_command("@octocat review") is None
    assert parse_command("@bandwidth-reviewer-dev review") is None        # another environment's handle
    assert not is_near_miss("@bandwidth-reviewer", "@bandwidth-reviewer")
    assert edit_distance("@bandwidth-review", "@bandwidth-reviewer") == 2


def test_trigger_from_env(monkeypatch):
    monkeypatch.setenv("BWR_TRIGGER", "@bandwidth-reviewer-dev")
    assert parse_command("@bandwidth-reviewer-dev review").kind == "review"
    assert parse_command("@bandwidth-reviewer review") is None
    assert parse_command("@bandwidth-reviewer-de review").kind == "near_miss"


def test_without_registry_keeps_names():
    c = parse_command("@bandwidth-reviewer review security, impact")
    assert c.agents == ["security", "impact"]
