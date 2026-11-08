"""S3 helpers: bundle tarballs, JSON objects, presigned URLs (15 minutes), and version-aware deletes."""

from __future__ import annotations

import io
import json
import os
import tarfile
from pathlib import Path

PRESIGN_S = 900


def raw_key(repo: str, head: str) -> str:
    return f"raw/{repo}/{head}.tar.gz"


def bundle_key(run_id: str) -> str:
    return f"runs/{run_id}/bundle.tar.gz"


def agent_key(run_id: str, agent: str, shadow: bool = False) -> str:
    return f"runs/{run_id}/agents/{agent}{'.shadow' if shadow else ''}.json"


def review_key(run_id: str) -> str:
    return f"runs/{run_id}/review.json"


def contract_key(run_id: str) -> str:
    return f"runs/{run_id}/contract.json"


def graph_key(repo: str, sha: str) -> str:
    return f"graphs/{repo}/{sha}.sqlite"


def client():
    from .deps import s3_client   # the Region's own endpoint (see deps.s3_client)
    return s3_client()


def tar_dir(src: str | Path, arcname: str = ".") -> bytes:
    """gzip tar of a directory. Symlinks are skipped (a bare git repo has none)."""
    buf = io.BytesIO()
    src = Path(src)

    def keep(ti: tarfile.TarInfo):
        return None if ti.issym() or ti.islnk() or ti.isdev() else ti

    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        tf.add(str(src), arcname=arcname, filter=keep)
    return buf.getvalue()


def untar(data: bytes, dest: str | Path) -> Path:
    """Extract only regular files and directories that stay inside `dest`."""
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    root = dest.resolve()
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tf:
        members = []
        for m in tf.getmembers():
            if not (m.isfile() or m.isdir()):
                continue
            target = (root / m.name).resolve()
            if target != root and root not in target.parents:
                continue
            members.append(m)
        try:
            tf.extractall(str(root), members=members, filter="data")
        except TypeError:   # Python < 3.11.4 has no extraction filters; members were checked above
            tf.extractall(str(root), members=members)   # noqa: S202
    return root


def put_bytes(s3, bucket: str, key: str, data: bytes, content_type: str = "application/octet-stream",
              tagging: str | None = None) -> None:
    extra = {"Tagging": tagging} if tagging else {}
    s3.put_object(Bucket=bucket, Key=key, Body=data, ContentType=content_type, **extra)


def get_bytes(s3, bucket: str, key: str) -> bytes:
    return s3.get_object(Bucket=bucket, Key=key)["Body"].read()


def put_json(s3, bucket: str, key: str, obj) -> None:
    put_bytes(s3, bucket, key, json.dumps(obj, default=str).encode(), "application/json")


def get_json(s3, bucket: str, key: str):
    return json.loads(get_bytes(s3, bucket, key))


def exists(s3, bucket: str, key: str) -> bool:
    from botocore.exceptions import ClientError
    try:
        s3.head_object(Bucket=bucket, Key=key)
        return True
    except ClientError:
        return False


def presign_get(s3, bucket: str, key: str, expires: int = PRESIGN_S) -> str:
    return s3.generate_presigned_url("get_object", Params={"Bucket": bucket, "Key": key}, ExpiresIn=expires)


def presign_put(s3, bucket: str, key: str, expires: int = PRESIGN_S) -> str:
    return s3.generate_presigned_url("put_object", Params={"Bucket": bucket, "Key": key}, ExpiresIn=expires)


def delete_all_versions(s3, bucket: str, prefix: str) -> int:
    """Delete every version and delete marker under `prefix` (versioned buckets keep noncurrent versions)."""
    if not bucket:
        return 0
    n = 0
    paginator = s3.get_paginator("list_object_versions")
    for page in paginator.paginate(Bucket=bucket, Prefix=prefix):
        objs = [{"Key": v["Key"], "VersionId": v["VersionId"]}
                for v in page.get("Versions", []) + page.get("DeleteMarkers", [])]
        for i in range(0, len(objs), 1000):
            chunk = objs[i:i + 1000]
            s3.delete_objects(Bucket=bucket, Delete={"Objects": chunk, "Quiet": True})
            n += len(chunk)
    return n


def http_get(url: str, timeout: float = 60) -> bytes:
    """GET through a presigned URL (works inside the VPC via the S3 gateway endpoint)."""
    import urllib.request
    with urllib.request.urlopen(url, timeout=timeout) as r:   # noqa: S310 - presigned S3 URL from Prepare
        return r.read()


def http_put(url: str, data: bytes, timeout: float = 60) -> None:
    import urllib.request
    req = urllib.request.Request(url, data=data, method="PUT", headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:   # noqa: S310
        r.read()


def wipe(path: str | Path) -> None:
    import shutil
    p = Path(path)
    if p.exists():
        shutil.rmtree(p, ignore_errors=True)
    os.makedirs(p, exist_ok=True)
