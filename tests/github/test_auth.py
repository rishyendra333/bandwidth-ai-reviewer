import base64
import json

import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from bwr.github.auth import PemSigner, TokenError, app_jwt, mint_installation_token


@pytest.fixture(scope="module")
def key():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def _pem(key) -> bytes:
    return key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                             serialization.NoEncryption())


def _b64d(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def test_jwt_is_rs256_and_verifies(key):
    jwt = app_jwt(42, PemSigner(_pem(key)), now=1_700_000_000)
    h, c, sig = jwt.split(".")
    assert json.loads(_b64d(h)) == {"alg": "RS256", "typ": "JWT"}
    claims = json.loads(_b64d(c))
    assert claims == {"iat": 1_700_000_000 - 60, "exp": 1_700_000_000 + 540, "iss": "42"}
    key.public_key().verify(_b64d(sig), f"{h}.{c}".encode(), padding.PKCS1v15(), hashes.SHA256())


class _Resp:
    def __init__(self, status, data):
        self.status_code, self._data = status, data

    def json(self):
        return self._data


class _Session:
    def __init__(self, resp):
        self.resp, self.calls = resp, []

    def post(self, url, headers=None, json=None, timeout=None):
        self.calls.append({"url": url, "headers": headers, "json": json})
        return self.resp


def test_mint_scopes_token_to_repo_and_permissions(key):
    s = _Session(_Resp(201, {"token": "ghs_secretvalue", "expires_at": "2026-11-05T12:00:00Z"}))
    out = mint_installation_token(42, PemSigner(_pem(key)), 123, [456], {"issues": "write"}, session=s)
    assert out["token"] == "ghs_secretvalue"
    call = s.calls[0]
    assert call["url"] == "https://api.github.com/app/installations/123/access_tokens"
    assert call["json"] == {"repository_ids": [456], "permissions": {"issues": "write"}}
    assert call["headers"]["Authorization"].startswith("Bearer ")
    assert call["headers"]["X-GitHub-Api-Version"] == "2022-11-28"


def test_mint_errors_never_echo_secrets(key):
    s = _Session(_Resp(401, {"message": "Bad credentials"}))
    with pytest.raises(TokenError) as e:
        mint_installation_token(42, PemSigner(_pem(key)), 123, [456], {"issues": "write"}, session=s)
    assert "Bearer" not in str(e.value) and "401" in str(e.value)
    with pytest.raises(TokenError):
        mint_installation_token(42, PemSigner(_pem(key)), 123, [], {"issues": "write"}, session=s)
    with pytest.raises(TokenError):
        mint_installation_token(42, PemSigner(_pem(key)), 123, [1], {}, session=s)
