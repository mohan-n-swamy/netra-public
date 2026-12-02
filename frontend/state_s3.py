"""Mirror review-v2 state (FRONTEND_V2_STATE) to S3 so it survives pod restarts and deploys.

The ops cluster gives the pod no persistent disk: /app/data/review-v2 is an emptyDir.
Local files stay the read path; every save is also uploaded, and a fresh pod pulls
back whatever it is missing on first import. Off unless FRONTEND_V2_STATE_S3 is set
(s3://bucket/prefix), so local dev and tests never touch AWS.
"""
from __future__ import annotations

import logging
import os
import threading

log = logging.getLogger("netra.review_v2.state_s3")

BASE = os.getenv("FRONTEND_V2_STATE", "")
URI = os.getenv("FRONTEND_V2_STATE_S3", "").rstrip("/")

_client = None
_restore_lock = threading.Lock()
_restored = False


def enabled() -> bool:
    return bool(BASE and URI.startswith("s3://"))


def _bucket_prefix() -> tuple[str, str]:
    bucket, _, prefix = URI[len("s3://"):].partition("/")
    return bucket, prefix.strip("/")


def _s3():
    global _client
    if _client is None:
        import boto3

        _client = boto3.client("s3")
    return _client


def _key_for(path: str) -> str | None:
    rel = os.path.relpath(os.path.abspath(path), os.path.abspath(BASE))
    if rel.startswith(".."):
        return None  # outside the state dir (e.g. SCHEDULER_TOKEN_FILE pointed elsewhere)
    _, prefix = _bucket_prefix()
    return f"{prefix}/{rel}" if prefix else rel


def push(path: str) -> None:
    """Upload one state file after a local save. Never raises: the local write already succeeded."""
    if not enabled():
        return
    key = _key_for(path)
    if key is None:
        return
    bucket, _ = _bucket_prefix()
    if not _restored:
        log.error("review-v2 state not restored yet; refusing to upload s3://%s/%s", bucket, key)
        return
    try:
        _s3().upload_file(path, bucket, key, ExtraArgs={"ServerSideEncryption": "AES256"})
    except Exception as e:
        log.error("review-v2 state upload failed for s3://%s/%s: %s", bucket, key, e)


def restore() -> int:
    """Download every S3 state file missing locally. Runs once per process; returns files fetched.

    Raises on failure, so the importing module fails to load and the next request retries.
    """
    global _restored
    if not enabled():
        return 0
    with _restore_lock:
        if _restored:
            return 0
        bucket, prefix = _bucket_prefix()
        fetched = 0
        try:
            pages = _s3().get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=prefix + "/")
            for page in pages:
                for obj in page.get("Contents") or []:
                    rel = obj["Key"][len(prefix) + 1:]
                    if not rel or rel.endswith("/") or rel.endswith(".tmp"):
                        continue
                    dest = os.path.join(BASE, rel)
                    if os.path.exists(dest):
                        continue
                    os.makedirs(os.path.dirname(dest), exist_ok=True)
                    tmp = dest + ".s3tmp"
                    _s3().download_file(bucket, obj["Key"], tmp)
                    if "secrets" in rel.split(os.sep):
                        os.chmod(tmp, 0o600)
                    os.replace(tmp, dest)
                    fetched += 1
        except Exception as e:
            # Fail closed: an empty pod that kept serving would upload near-empty files over the real ones.
            log.error("review-v2 state restore from s3://%s/%s failed: %s", bucket, prefix, e)
            raise
        _restored = True
        log.info("review-v2 state restored %d file(s) from s3://%s/%s", fetched, bucket, prefix)
        return fetched
