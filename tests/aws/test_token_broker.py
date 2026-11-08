import base64
import json

import boto3
import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding
from moto import mock_aws

from bwr.aws.deps import Deps
from bwr.aws.handlers import token_broker
from bwr.aws.settings import Settings
from bwr.aws.tokens import TokenUnavailable, get_token


class _Resp:
    status_code = 201

    def json(self):
        return {"token": "ghs_minted", "expires_at": "2099-01-01T00:00:00Z"}


class _Session:
    def __init__(self):
        self.calls = []

    def post(self, url, headers=None, json=None, timeout=None):
        self.calls.append({"url": url, "headers": headers, "json": json})
        return _Resp()


class _Ctx:
    def __init__(self, alias):
        self.invoked_function_arn = "arn:aws:lambda:us-east-1:000000000000:function:bwr-token-broker" + (
            f":{alias}" if alias else "")


@pytest.fixture
def broker(monkeypatch):
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    for k in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY"):
        monkeypatch.setenv(k, "testing")
    with mock_aws():
        kms = boto3.client("kms", region_name="us-east-1")
        key_id = kms.create_key(KeyUsage="SIGN_VERIFY", KeySpec="RSA_2048")["KeyMetadata"]["KeyId"]
        session = _Session()
        deps = Deps(Settings(app_id="4242", app_key_id=key_id, allowed_installations={123}), http_session=session)
        deps._clients["kms"] = kms
        yield deps, session, kms, key_id


EXPECTED = {
    "dispatcher": {"pull_requests": "write", "issues": "write", "checks": "write"},
    "fetch": {"contents": "read", "pull_requests": "read", "actions": "read"},
    "progress": {"pull_requests": "write", "issues": "write", "checks": "write"},
    "post": {"pull_requests": "write", "issues": "write", "checks": "write"},
    "events": {"contents": "read", "pull_requests": "read"},
    "learner": {"pull_requests": "read", "issues": "write"},
}


@pytest.mark.parametrize("alias", sorted(EXPECTED))
def test_scope_comes_from_the_alias(broker, alias):
    deps, session, kms, key_id = broker
    out = token_broker.handler({"installation_id": 123, "repository_id": 456}, _Ctx(alias), deps)
    assert out == {"token": "ghs_minted", "expires_at": "2099-01-01T00:00:00Z"}
    call = session.calls[-1]
    assert call["url"].endswith("/app/installations/123/access_tokens")
    assert call["json"] == {"repository_ids": [456], "permissions": EXPECTED[alias]}
    assert "contents" not in call["json"]["permissions"] or call["json"]["permissions"]["contents"] == "read"


def test_jwt_is_signed_by_kms(broker):
    deps, session, kms, key_id = broker
    token_broker.handler({"installation_id": 123, "repository_id": 456}, _Ctx("post"), deps)
    jwt = session.calls[-1]["headers"]["Authorization"].removeprefix("Bearer ")
    h, c, sig = jwt.split(".")
    pad = lambda s: base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))   # noqa: E731
    assert json.loads(pad(c))["iss"] == "4242"
    pub = serialization.load_der_public_key(kms.get_public_key(KeyId=key_id)["PublicKey"])
    pub.verify(pad(sig), f"{h}.{c}".encode(), padding.PKCS1v15(), hashes.SHA256())


def test_rejects_bad_callers_and_requests(broker):
    deps, session, _, _ = broker
    with pytest.raises(PermissionError):
        token_broker.handler({"installation_id": 123, "repository_id": 456}, _Ctx(None), deps)
    with pytest.raises(PermissionError):
        token_broker.handler({"installation_id": 123, "repository_id": 456}, _Ctx("admin"), deps)
    with pytest.raises(PermissionError):   # a request can't widen its own scope
        token_broker.handler({"installation_id": 123, "repository_id": 456, "permissions": {"contents": "write"}},
                             _Ctx("fetch"), deps)
    with pytest.raises(PermissionError):
        token_broker.handler({"installation_id": 999, "repository_id": 456}, _Ctx("fetch"), deps)
    assert session.calls == []


class _Lambda:
    def __init__(self, payload, error=None):
        self.payload, self.error, self.calls = payload, error, []

    def invoke(self, **kw):
        self.calls.append(kw)
        import io
        out = {"Payload": io.BytesIO(json.dumps(self.payload).encode())}
        if self.error:
            out["FunctionError"] = "Unhandled"
        return out


def test_callers_invoke_their_own_alias_and_cache():
    s = Settings(token_broker_function="bwr-token-broker", token_broker_alias="fetch")
    lam = _Lambda({"token": "ghs_x", "expires_at": "2099-01-01T00:00:00Z"})
    assert get_token(s, 123, 456, lam) == "ghs_x"
    assert get_token(s, 123, 456, lam) == "ghs_x"
    assert len(lam.calls) == 1
    call = lam.calls[0]
    assert call["FunctionName"] == "bwr-token-broker:fetch"
    assert json.loads(call["Payload"]) == {"installation_id": 123, "repository_id": 456}


def test_broker_errors_never_include_the_payload():
    s = Settings(token_broker_function="bwr-token-broker", token_broker_alias="post")
    with pytest.raises(TokenUnavailable) as e:
        get_token(s, 1, 2, _Lambda({"errorMessage": "ghs_leak"}, error=True))
    assert "ghs_leak" not in str(e.value)
    with pytest.raises(TokenUnavailable):
        get_token(Settings(), 1, 2, _Lambda({}))
