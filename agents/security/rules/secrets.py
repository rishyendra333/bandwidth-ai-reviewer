"""security/hardcoded-secret: secrets on added lines, from the shared `bwr.sdk.masking` patterns.

Verified formats (AWS key IDs, GitHub tokens, private key blocks, ...) skip the judge. Lookalikes (generic
`secret = "..."`, JWTs, AWS secret keys) go to the judge, which may demote fixtures and placeholders. Nothing here
ever stores or prints the secret value: only its type and first 4 characters.
"""

from __future__ import annotations

import re

from bwr.models import Candidate
from bwr.sdk.masking import find_secrets, looks_like_placeholder

from .common import Source

RULE = "security/hardcoded-secret"

LABELS = {
    "aws-access-key-id": "AWS access key ID",
    "aws-secret-access-key": "AWS secret access key",
    "github-token": "GitHub token",
    "github-fine-grained-token": "GitHub fine-grained token",
    "private-key": "private key",
    "slack-token": "Slack token",
    "slack-app-token": "Slack app token",
    "stripe-key": "Stripe live key",
    "google-api-key": "Google API key",
    "twilio-key": "Twilio API key",
    "bedrock-api-key": "Bedrock API key",
    "jwt": "JWT",
    "generic-secret": "credential",
}

NAME_BEFORE = re.compile(r"([A-Za-z_$][\w$]*)['\"]?\s*[:=]\s*['\"`]?$")


def _env_name(name: str) -> str:
    snake = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", name)
    return re.sub(r"\W", "_", snake).upper().strip("_") or "SECRET"


def scan(src: Source) -> list[Candidate]:
    text = "\n".join(src.lines)
    out: list[Candidate] = []
    seen: set[tuple[int, str]] = set()
    starts = [0]
    for ln in src.lines:
        starts.append(starts[-1] + len(ln) + 1)
    for hit in find_secrets(text):
        line = text.count("\n", 0, hit.start) + 1
        if line not in src.added or (line, hit.type) in seen:
            continue
        seen.add((line, hit.type))
        label = LABELS.get(hit.type, hit.type)
        first4 = hit.value[:4]
        placeholder = looks_like_placeholder(hit.value)
        prefix = src.line(line)[: hit.start - starts[line - 1]]
        m = NAME_BEFORE.search(prefix.rstrip())
        var = m.group(1) if m else None
        fixture = src.is_test
        skip_judge = hit.verified and not placeholder and not fixture
        if hit.verified:
            confidence = 0.97 if skip_judge else (0.7 if fixture else 0.6)
            severity = "critical"
        else:
            confidence = 0.86 if not (fixture or placeholder) else 0.65
            severity = "high"
        why_unsure = []
        if fixture:
            why_unsure.append("the file looks like a test or fixture")
        if placeholder:
            why_unsure.append("the value looks like a placeholder")
        title = f"Hardcoded {label} committed in {src.path.rsplit('/', 1)[-1]}"
        article = "an" if label[:1].lower() in "aeiou" else "a"
        body = (f"Line {line} adds {article} {label} (starts with `{first4}`) directly in source. Anyone who can read the "
                "repo or its history can use it. Rotate it, don't just delete it: the old value stays in git "
                "history. Load it at runtime from a secret manager or an environment variable instead.")
        fix = None
        if var and src.lang in ("python", "js"):
            env = _env_name(var)
            fix = (f'{var} = os.environ["{env}"]' if src.lang == "python" else f"const {var} = process.env.{env};")
        detail = (f"A {hit.type} ({'verified format' if hit.verified else 'lookalike pattern'}) was added at "
                  f"{src.path}:{line}; the value is masked as <secret:{hit.type}:{first4}…>. "
                  + (f"Assigned to `{var}`. " if var else "")
                  + (f"Possible fixture: {', '.join(why_unsure)}. " if why_unsure else "")
                  + "Confirm if it looks like a real credential; demote if it's a fixture, example or placeholder.")
        out.append(Candidate(
            rule=RULE, file=src.path, line=line, title=title, detail=detail, deterministic=True,
            skip_judge=skip_judge, severity=severity, confidence=confidence, evidence=[f"{src.path}:{line}"],
            data={"body": body, "possible_fix": fix, "kind": hit.type, "quotes": [],
                  "question": bool(why_unsure)}))
    return out
