"""GitHub App authentication (spec 4.2, section 10).

The App JWT is RS256 over `{iat, exp, iss}`. In AWS the private key lives in KMS as a sign-only key and only the
Token broker may call `kms:Sign` (`KmsSigner`); locally a PEM works (`PemSigner`). Installation tokens are always
minted with `repository_ids=[...]` and an explicit `permissions` dict, so each caller gets one repo and the fewest
permissions. Tokens are returned to the caller and never logged or put in exception messages.
"""

from __future__ import annotations

import base64
import json
import time
from typing import Protocol

DEFAULT_API = "https://api.github.com"


class Signer(Protocol):
    def sign(self, message: bytes) -> bytes: ...


class PemSigner:
    """RSASSA-PKCS1-v1_5 SHA-256 with a PEM private key (local development only)."""

    def __init__(self, pem: str | bytes):
        from cryptography.hazmat.primitives import serialization
        self._key = serialization.load_pem_private_key(pem.encode() if isinstance(pem, str) else pem, password=None)

    def sign(self, message: bytes) -> bytes:
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.asymmetric import padding
        return self._key.sign(message, padding.PKCS1v15(), hashes.SHA256())


class KmsSigner:
    """Signs with the App key imported into KMS (RSA_2048, SIGN_VERIFY). The key never leaves KMS."""

    def __init__(self, key_id: str, kms_client=None):
        self.key_id = key_id
        self._kms = kms_client

    @property
    def kms(self):
        if self._kms is None:
            import boto3
            self._kms = boto3.client("kms")
        return self._kms

    def sign(self, message: bytes) -> bytes:
        r = self.kms.sign(KeyId=self.key_id, Message=message, MessageType="RAW",
                          SigningAlgorithm="RSASSA_PKCS1_V1_5_SHA_256")
        return r["Signature"]


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def app_jwt(app_id: str | int, signer: Signer, now: float | None = None, ttl_s: int = 540) -> str:
    """A GitHub App JWT. `iat` is backdated 60 s for clock drift; GitHub allows at most 10 minutes."""
    now = int(now if now is not None else time.time())
    header = _b64(json.dumps({"alg": "RS256", "typ": "JWT"}, separators=(",", ":")).encode())
    claims = _b64(json.dumps({"iat": now - 60, "exp": now + ttl_s, "iss": str(app_id)},
                             separators=(",", ":")).encode())
    signing_input = f"{header}.{claims}".encode()
    return f"{header}.{claims}.{_b64(signer.sign(signing_input))}"


class TokenError(RuntimeError):
    """Minting failed. The message holds the status and GitHub's message, never a JWT or token."""


def mint_installation_token(app_id: str | int, signer: Signer, installation_id: int, repository_ids: list[int],
                            permissions: dict[str, str], session=None, api: str = DEFAULT_API,
                            now: float | None = None) -> dict:
    """POST /app/installations/{id}/access_tokens → {"token", "expires_at", "permissions", "repository_ids"}."""
    if not repository_ids:
        raise TokenError("a token must be scoped to at least one repository")
    if not permissions:
        raise TokenError("a token must name its permissions")
    import requests
    session = session or requests.Session()
    jwt = app_jwt(app_id, signer, now=now)
    resp = session.post(
        f"{api.rstrip('/')}/app/installations/{int(installation_id)}/access_tokens",
        headers={"Authorization": f"Bearer {jwt}", "Accept": "application/vnd.github+json",
                 "X-GitHub-Api-Version": "2022-11-28"},
        json={"repository_ids": [int(r) for r in repository_ids], "permissions": dict(permissions)},
        timeout=10,
    )
    if resp.status_code != 201:
        try:
            msg = str(resp.json().get("message", ""))[:200]
        except Exception:   # noqa: BLE001
            msg = ""
        raise TokenError(f"minting an installation token failed: HTTP {resp.status_code} {msg}".strip())
    data = resp.json()
    return {"token": data["token"], "expires_at": data.get("expires_at"),
            "permissions": data.get("permissions", permissions), "repository_ids": [int(r) for r in repository_ids]}
