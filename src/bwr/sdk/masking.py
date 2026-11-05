"""Secret detection and masking (spec 5.3).

Before any text reaches a model, detected secrets are replaced with `<secret:type:first4…>`. The model judges
from the type, the surrounding code and features like entropy, never the full value. The same patterns feed the
security agent's `hardcoded-secret` candidates and the renderer's redaction.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass

# (type, pattern, verified). "Verified" formats are specific enough to report without a model (spec 7.1).
PATTERNS: list[tuple[str, re.Pattern, bool]] = [
    ("aws-access-key-id", re.compile(r"\b((?:AKIA|ASIA|ABIA|ACCA)[0-9A-Z]{16})\b"), True),
    ("github-token", re.compile(r"\b(gh[pousr]_[0-9A-Za-z]{36,255})\b"), True),
    ("github-fine-grained-token", re.compile(r"\b(github_pat_[0-9A-Za-z_]{22,255})\b"), True),
    ("private-key", re.compile(r"(-----BEGIN (?:RSA |EC |DSA |OPENSSH |PGP |ENCRYPTED )?PRIVATE KEY(?: BLOCK)?-----"
                               r"[\s\S]{0,6000}?-----END (?:RSA |EC |DSA |OPENSSH |PGP |ENCRYPTED )?PRIVATE KEY"
                               r"(?: BLOCK)?-----)"), True),
    ("slack-token", re.compile(r"\b(xox[abposr]-[0-9A-Za-z-]{10,250})\b"), True),
    ("slack-app-token", re.compile(r"\b(xapp-\d-[0-9A-Za-z-]{10,250})\b"), True),
    ("stripe-key", re.compile(r"\b((?:sk|rk)_live_[0-9A-Za-z]{20,250})\b"), True),
    ("google-api-key", re.compile(r"\b(AIza[0-9A-Za-z_\-]{35})\b"), True),
    ("twilio-key", re.compile(r"\b(SK[0-9a-f]{32})\b"), True),
    ("bedrock-api-key", re.compile(r"\b(bedrock-api-key-[0-9A-Za-z+/=_-]{20,})"), True),
    ("jwt", re.compile(r"\b(eyJ[0-9A-Za-z_-]{10,}\.eyJ[0-9A-Za-z_-]{10,}\.[0-9A-Za-z_-]{10,})\b"), False),
    ("aws-secret-access-key", re.compile(
        r"(?i)aws.{0,20}?(?:secret|private).{0,20}?['\"]([0-9A-Za-z/+]{40})['\"]"), False),
    ("generic-secret", re.compile(
        r"(?i)\b(?:api[_-]?key|secret|token|passw(?:or)?d|pwd|auth[_-]?key|client[_-]?secret|access[_-]?key)"
        r"\b[\w.\-]{0,20}\s*[:=]\s*['\"]([^'\"\s]{12,200})['\"]"), False),
]

PLACEHOLDER = re.compile(r"(?i)(example|dummy|placeholder|changeme|change_me|xxxx|your[_-]|<|\$\{|\{\{|fake|"
                         r"test|sample|redacted|\*\*\*\*|0000000|1234567|abcdef)")


@dataclass
class SecretHit:
    type: str
    value: str
    start: int
    end: int
    verified: bool

    @property
    def masked(self) -> str:
        return f"<secret:{self.type}:{self.value[:4]}…>"


def entropy(s: str) -> float:
    if not s:
        return 0.0
    counts = {c: s.count(c) for c in set(s)}
    return -sum(n / len(s) * math.log2(n / len(s)) for n in counts.values())


def looks_like_placeholder(value: str) -> bool:
    return bool(PLACEHOLDER.search(value)) or len(set(value)) <= 4


def find_secrets(text: str) -> list[SecretHit]:
    hits: list[SecretHit] = []
    taken: list[tuple[int, int]] = []
    for kind, pat, verified in PATTERNS:
        for m in pat.finditer(text):
            s, e = m.span(1)
            if any(s < te and ts < e for ts, te in taken):
                continue
            value = m.group(1)
            if kind == "generic-secret" and (entropy(value) < 3.0 or looks_like_placeholder(value)):
                continue
            hits.append(SecretHit(kind, value, s, e, verified))
            taken.append((s, e))
    return sorted(hits, key=lambda h: h.start)


def mask(text: str) -> str:
    """Replace every detected secret with `<secret:type:first4…>`."""
    if not text:
        return text
    hits = find_secrets(text)
    if not hits:
        return text
    out, pos = [], 0
    for h in hits:
        out.append(text[pos:h.start])
        out.append(h.masked)
        pos = h.end
    out.append(text[pos:])
    return "".join(out)
