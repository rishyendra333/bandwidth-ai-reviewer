"""Stage 11 sanitizing: what a comment may contain (spec 3.4 rule 9, section 10).

Outside code: @mentions, `#123` and `org/repo#123` references are defused with a word joiner (U+2060) so they
don't notify or link; bare URLs become inline code; markdown links survive only when they're permalinks into
this repo; images and HTML other than <details>/<summary>/<sub> and the bot's own markers are removed.
Everywhere, including code: secrets are masked.
"""

from __future__ import annotations

import re

from ..sdk.masking import mask

WJ = "⁠"
FENCE = re.compile(r"(```[\s\S]*?```|`[^`\n]+`)")
MENTION = re.compile(r"(?<![\w`/])@(?=[A-Za-z0-9][A-Za-z0-9-]{0,38})")
ISSUE_REF = re.compile(r"(?<![\w&/])#(?=\d)")
CROSS_REF = re.compile(r"\b([A-Za-z0-9-]+/[A-Za-z0-9._-]+)#(?=\d)")
IMAGE = re.compile(r"!\[[^\]]*\]\([^)]*\)")
MD_LINK = re.compile(r"\[([^\]]+)\]\(([^)\s]+)\)")
BARE_URL = re.compile(r"(?<![(<`\[])\b(?:https?|ftp)://[^\s)<>`]+")
TAG = re.compile(r"</?([A-Za-z][A-Za-z0-9-]*)(?:\s[^<>]*)?/?>")
ALLOWED_TAGS = {"details", "summary", "sub", "br"}
MARKER = re.compile(r"<!-- bwr:[a-z]+=[A-Za-z0-9._:/-]{1,80} -->")
HTML_COMMENT = re.compile(r"<!--[\s\S]*?-->")


def _allowed_link(url: str, permalink_prefix: str | None) -> bool:
    return bool(permalink_prefix) and url.startswith(permalink_prefix)


def _clean_prose(text: str, permalink_prefix: str | None) -> str:
    text = IMAGE.sub("", text)

    def link(m: re.Match) -> str:
        label, url = m.group(1), m.group(2)
        return m.group(0) if _allowed_link(url, permalink_prefix) else label

    text = MD_LINK.sub(link, text)
    placeholders: list[str] = []

    def keep(m: re.Match) -> str:
        placeholders.append(m.group(0))
        return f"\x00{len(placeholders) - 1}\x00"

    text = MD_LINK.sub(keep, text)              # protect allowed links from the bare-URL pass
    text = BARE_URL.sub(lambda m: f"`{m.group(0)}`", text)
    text = CROSS_REF.sub(lambda m: f"{m.group(1)}#{WJ}", text)
    text = ISSUE_REF.sub(f"#{WJ}", text)
    text = MENTION.sub(f"@{WJ}", text)

    def tag(m: re.Match) -> str:
        return m.group(0) if m.group(1).lower() in ALLOWED_TAGS else ""

    text = TAG.sub(tag, text)
    return re.sub(r"\x00(\d+)\x00", lambda m: placeholders[int(m.group(1))], text)


def sanitize(text: str, permalink_prefix: str | None = None) -> str:
    """Make agent-written markdown safe to post. Keeps the bot's own `<!-- bwr:… -->` markers."""
    if not text:
        return text
    markers = MARKER.findall(text)
    text = HTML_COMMENT.sub("", text)
    parts = FENCE.split(text)
    out = []
    for i, part in enumerate(parts):
        out.append(part if i % 2 else _clean_prose(part, permalink_prefix))
    text = mask("".join(out))
    if markers:
        text = text.rstrip() + "\n" + "\n".join(dict.fromkeys(markers))
    return text


def inline_code(s: str) -> str:
    """Wrap text as inline code, safely (backticks inside become a longer fence)."""
    s = mask(s.replace("\n", " "))
    fence = "``" if "`" in s else "`"
    return f"{fence}{s}{fence}" if fence == "`" else f"{fence} {s} {fence}"
