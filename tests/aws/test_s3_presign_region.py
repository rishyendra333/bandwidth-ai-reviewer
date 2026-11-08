"""Presigned URLs must name the Region's S3 endpoint: the VPC can't reach the legacy global one."""

from bwr.aws.deps import s3_client
from bwr.aws.s3 import presign_get, presign_put


def test_presigned_urls_use_the_regional_endpoint(monkeypatch):
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "AKIAEXAMPLE")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "example")
    s3 = s3_client("us-west-2")
    for url in (presign_get(s3, "bwr-dev-runs-1", "bundles/x.tar.gz"), presign_put(s3, "bwr-dev-runs-1", "out/y.json")):
        assert url.startswith("https://bwr-dev-runs-1.s3.us-west-2.amazonaws.com/"), url
        assert "X-Amz-Algorithm=AWS4-HMAC-SHA256" in url
