"""Webhook signature verification (spec 4.3 step 1, section 10).

`X-Hub-Signature-256: sha256=<hex>` is an HMAC-SHA256 of the raw request body. It is checked first, in constant
time, against the current secret and (during rotation) the previous one.
"""

from __future__ import annotations

import hashlib
import hmac


def sign(raw_body: bytes, secret: str) -> str:
    """The header value GitHub would send for this body (used by tests and the local pipeline)."""
    return "sha256=" + hmac.new(secret.encode(), raw_body, hashlib.sha256).hexdigest()


def verify_signature(raw_body: bytes, header: str | None, secrets: list[str]) -> bool:
    if not header or not isinstance(raw_body, (bytes, bytearray)):
        return False
    header = header.strip()
    if not header.startswith("sha256="):
        return False
    given = header.encode()
    ok = False
    for secret in secrets:
        if not secret:
            continue
        expected = sign(bytes(raw_body), secret).encode()
        # Compare against every secret (no early exit) so timing doesn't reveal which one matched.
        ok = hmac.compare_digest(expected, given) or ok
    return ok
