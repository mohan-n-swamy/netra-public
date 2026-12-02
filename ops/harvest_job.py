#!/usr/bin/env python3
"""Scheduler-token harvest as an ops-cluster CronJob (netra-scheduler-token), replacing the daily paste.

Pods have no disk, so the browser profile that carries Google's "don't ask again on this device" trust is
kept in S3 (HARVEST_PROFILE_S3, a .tgz) and restored before each run. The token goes to SCHEDULER_TOKEN_PATH
(s3://example-ops-bucket/netra/scheduler-token.json), which review-v2 and the scorer already read.
Login comes only from the netra-harvest-env secret; nothing here prints it.
Exit code is the harvest's own: 0 stored · 1 login failed · 2 missing configuration.
"""
from __future__ import annotations

import os
import subprocess
import sys
import tarfile
import tempfile

import boto3

PROFILE = os.path.join(tempfile.gettempdir(), "harvest-profile")


def _split(uri: str) -> tuple[str, str]:
    bucket, _, key = uri[len("s3://"):].partition("/")
    return bucket, key


def main() -> int:
    uri = os.getenv("HARVEST_PROFILE_S3", "")
    s3 = boto3.client("s3") if uri.startswith("s3://") else None
    tgz = PROFILE + ".tgz"
    if s3:
        try:
            s3.download_file(*_split(uri), tgz)
            with tarfile.open(tgz) as t:
                if any(m.name.startswith(("/", "..")) or "/../" in m.name or m.issym() or m.islnk() for m in t):
                    raise ValueError("unsafe path in saved profile")
                t.extractall(PROFILE)
            print("[harvest-job] browser profile restored")
        except Exception as e:  # first run, or a lost profile: 2-Step via TOTP answers instead
            print(f"[harvest-job] no saved profile ({type(e).__name__}); starting fresh")
    os.makedirs(PROFILE, exist_ok=True)
    env = {**os.environ, "HARVEST_PROFILE_DIR": PROFILE}
    code = subprocess.call([sys.executable, os.path.join(os.path.dirname(__file__), "harvest_scheduler_token.py")], env=env)
    if s3 and code == 0:
        with tarfile.open(tgz, "w:gz") as t:
            t.add(PROFILE, arcname=".")
        bucket, key = _split(uri)
        s3.upload_file(tgz, bucket, key, ExtraArgs={"ServerSideEncryption": "AES256"})
        print("[harvest-job] browser profile saved")
    return code


if __name__ == "__main__":
    sys.exit(main())
