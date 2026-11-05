import base64

from bwr.github.webhook import sign, verify_signature

BODY = b'{"action":"created","zen":"Keep it logically awesome."}'


def test_good_signature():
    assert verify_signature(BODY, sign(BODY, "s3cret"), ["s3cret"])


def test_bad_signature_and_tampered_body():
    assert not verify_signature(BODY, sign(BODY, "other"), ["s3cret"])
    assert not verify_signature(BODY + b" ", sign(BODY, "s3cret"), ["s3cret"])
    assert not verify_signature(BODY, "sha256=" + "0" * 64, ["s3cret"])


def test_missing_or_malformed_header():
    assert not verify_signature(BODY, None, ["s3cret"])
    assert not verify_signature(BODY, "", ["s3cret"])
    assert not verify_signature(BODY, "sha1=abc", ["s3cret"])
    assert not verify_signature(BODY, sign(BODY, "s3cret"), [])
    assert not verify_signature(BODY, sign(BODY, ""), [""])


def test_previous_secret_during_rotation():
    assert verify_signature(BODY, sign(BODY, "old"), ["new", "old"])
    assert verify_signature(BODY, sign(BODY, "new"), ["new", "old"])
    assert not verify_signature(BODY, sign(BODY, "older"), ["new", "old"])


def test_base64_body_is_verified_after_decoding():
    encoded = base64.b64encode(BODY)
    header = sign(BODY, "s3cret")
    assert verify_signature(base64.b64decode(encoded), header, ["s3cret"])
    assert not verify_signature(encoded, header, ["s3cret"])
