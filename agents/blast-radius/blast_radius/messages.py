"""Every user-facing error message: what happened, the likely cause, and what to do."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Message:
    problem: str
    cause: str
    fix: str

    def render(self, **kw) -> str:
        return f"**{self.problem.format(**kw)}**\n\nLikely cause: {self.cause.format(**kw)}\n\nWhat to do: {self.fix.format(**kw)}"

    def line(self, **kw) -> str:
        return f"{self.problem.format(**kw)} → {self.cause.format(**kw)} → {self.fix.format(**kw)}"


CATALOG = {
    "ref_not_found": Message(
        "Branch or commit `{ref}` not found",
        "fixture branches aren't fetched locally, or the name is misspelled",
        "run `make fixtures`, or check the name with `git branch -a`",
    ),
    "missing_token": Message(
        "`--pr` needs a GitHub token",
        "`GITHUB_TOKEN` isn't set",
        "run `export GITHUB_TOKEN=$(gh auth token)`",
    ),
    "missing_git": Message("`git` isn't installed", "it's required to read commits", "install git and retry"),
    "config_error": Message("{detail}", "the config file doesn't match the expected keys or types",
                            "fix the key named above; see the Configuration reference in docs/spec.md"),
    "fetch_failed": Message(
        "Couldn't fetch this PR's commits",
        "the source branch may be deleted, or the fork is gone",
        "restore the branch or open a new PR",
    ),
    "no_merge_base": Message(
        "Couldn't find where this PR branched from `{base}`",
        "the clone is too shallow or the branches share no history",
        "fetch more history (`git fetch --unshallow`) and retry",
    ),
    "model_throttled": Message(
        "Model step didn't finish",
        "Bedrock was throttled or unavailable ({error})",
        "comment `@bandwidth-reviewer review --rerun` in a few minutes",
    ),
    "model_access": Message(
        "Model access denied for `{model}`",
        "the model isn't enabled in this AWS account or region, or the credentials lack `bedrock:InvokeModel` ({error})",
        "enable the model in Bedrock, change `model` in the config, or set `model: none`",
    ),
    "model_no_submit": Message(
        "Model step didn't finish",
        "{detail}",
        "comment `@bandwidth-reviewer review --rerun`; if it keeps happening, try another model",
    ),
    "grammar_missing": Message(
        "Grammars for {langs} aren't installed",
        "the grammar prefetch step didn't run or failed",
        "run `make setup` (or `python -m blast_radius grammars`)",
    ),
    "unknown_reviewer": Message(
        "Unknown reviewer `{name}`",
        "this repo only has the `blast-radius` reviewer",
        "comment `@bandwidth-reviewer review` or `@bandwidth-reviewer review blast-radius`",
    ),
    "post_forbidden": Message(
        "Couldn't post the review (HTTP 403)",
        "the workflow token lacks `pull-requests: write`",
        "add `pull-requests: write` and `issues: write` under `permissions:` in the workflow",
    ),
    "unexpected": Message(
        "The blast radius review failed",
        "an unexpected error: {error}",
        "open the Actions run log; if it repeats, file an issue with the run link",
    ),
}

MODEL_ACCESS_CODES = {"AccessDeniedException", "ValidationException", "ResourceNotFoundException",
                      "UnrecognizedClientException", "ExpiredTokenException", "NoCredentialsError"}


def model_note(status: str, error_class: str | None, detail: str, model: str) -> str | None:
    if status == "ok":
        return None
    if status == "error":
        key = "model_access" if error_class in MODEL_ACCESS_CODES else "model_throttled"
        return CATALOG[key].line(model=model, error=error_class or "error", detail=detail)
    if status in ("no_submit", "blocked"):
        return CATALOG["model_no_submit"].line(detail=detail or status)
    return None
