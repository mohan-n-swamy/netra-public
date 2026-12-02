"""Job entrypoint for hosts without a persistent disk (ops EKS CronJobs).

The scorer's SQLite system-of-record (idempotency ledger, pHash history, spend
counter) normally lives on a mounted volume, with quota_recovery's state file
beside it. Here both live in S3 instead:

  1. take the S3 lock <NETRA_DB_S3_URI>.lock (another job holds it -> skip, exit 0)
  2. download s3://<NETRA_DB_S3_URI> -> CONFIG.database_path (absent = first run),
     plus the sibling state files in STATE_FILES
  3. run `python -m <module> <args>` (default module: netra.scheduler)
  4. upload everything back, even when the batch failed part-way — results
     already scored and vision spend already incurred must not be forgotten
  5. release the lock

Every job that touches the database goes through here, so the lock is what stops
two CronJobs (scorer every 15 min, quota recovery hourly) from each uploading their
own copy and silently dropping the other's spend. A lock older than LOCK_TTL_S
belongs to a killed pod and is taken over.

Any download failure other than "object does not exist" aborts BEFORE running, so
a fresh empty database can never overwrite the real history. `--dry-run` never
uploads.

  NETRA_DB_S3_URI unset -> plain passthrough to the module.

Usage: python -m netra.scorer_job [--module netra.audit_run] <module args> [--dry-run]
"""
from __future__ import annotations

import json
import os
import socket
import sqlite3
import subprocess
import sys
import time
import uuid
from pathlib import Path

from netra.config import CONFIG

_S3_SCHEME = "s3://"
DEFAULT_MODULE = "netra.scheduler"
STATE_FILES = ("quota-recovery.json",)
# CronJob activeDeadlineSeconds is 4h; anything older is a dead pod's lock.
LOCK_TTL_S = 5 * 3600


def _s3_client():
    import boto3

    return boto3.client("s3")


def _split(uri: str) -> tuple[str, str]:
    if not uri.startswith(_S3_SCHEME):
        raise ValueError(f"NETRA_DB_S3_URI must be s3://bucket/key, got {uri!r}")
    bucket, _, key = uri[len(_S3_SCHEME):].partition("/")
    if not bucket or not key:
        raise ValueError(f"NETRA_DB_S3_URI must be s3://bucket/key, got {uri!r}")
    return bucket, key


def _sibling_key(key: str, name: str) -> str:
    head, sep, _ = key.rpartition("/")
    return f"{head}{sep}{name}"


def _is_precondition_failed(exc: Exception) -> bool:
    code = getattr(exc, "response", {}).get("Error", {}).get("Code", "")
    return code in ("PreconditionFailed", "412", "ConditionalRequestConflict")


def acquire_lock(client, bucket: str, key: str, now: float | None = None) -> str | None:
    """Create <key>.lock if absent. Returns the owner token, or None when held."""
    lock_key = key + ".lock"
    token = uuid.uuid4().hex
    body = json.dumps({"token": token, "host": socket.gethostname(),
                       "at": now if now is not None else time.time()}).encode()
    for _ in range(2):
        try:
            client.put_object(Bucket=bucket, Key=lock_key, Body=body, IfNoneMatch="*",
                              ContentType="application/json", ServerSideEncryption="AES256")
            return token
        except Exception as e:  # noqa: BLE001
            if not _is_precondition_failed(e):
                raise
        try:
            held = json.loads(client.get_object(Bucket=bucket, Key=lock_key)["Body"].read())
        except client.exceptions.NoSuchKey:
            continue
        age = (now if now is not None else time.time()) - float(held.get("at", 0))
        if age < LOCK_TTL_S:
            print(f"[scorer_job] lock held by {held.get('host')} for {int(age)}s", file=sys.stderr)
            return None
        print(f"[scorer_job] taking over stale lock from {held.get('host')} ({int(age)}s old)")
        client.delete_object(Bucket=bucket, Key=lock_key)
    return None


def release_lock(client, bucket: str, key: str, token: str) -> None:
    lock_key = key + ".lock"
    try:
        held = json.loads(client.get_object(Bucket=bucket, Key=lock_key)["Body"].read())
        if held.get("token") == token:
            client.delete_object(Bucket=bucket, Key=lock_key)
    except client.exceptions.NoSuchKey:
        return
    except Exception as e:  # noqa: BLE001 — a lock left behind expires after LOCK_TTL_S
        print(f"[scorer_job] could not release lock {lock_key}: {e}", file=sys.stderr)


def download_file(client, bucket: str, key: str, path: Path) -> bool:
    """Fetch one object. Returns False when the object does not exist yet."""
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        body = client.get_object(Bucket=bucket, Key=key)["Body"].read()
    except client.exceptions.NoSuchKey:
        return False
    tmp = path.with_suffix(path.suffix + ".download")
    tmp.write_bytes(body)
    tmp.replace(path)
    return True


def download_db(client, bucket: str, key: str, db_path: Path) -> bool:
    return download_file(client, bucket, key, db_path)


def upload_db(client, bucket: str, key: str, db_path: Path) -> None:
    # Fold the WAL into the main file so the single uploaded object is complete.
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
    finally:
        conn.close()
    client.put_object(
        Bucket=bucket, Key=key, Body=db_path.read_bytes(),
        ContentType="application/vnd.sqlite3", ServerSideEncryption="AES256",
    )


def run_scheduler(args: list[str], module: str = DEFAULT_MODULE) -> int:
    return subprocess.run([sys.executable, "-m", module, *args]).returncode


def _split_module(args: list[str]) -> tuple[str, list[str]]:
    if len(args) >= 2 and args[0] == "--module":
        return args[1], args[2:]
    return DEFAULT_MODULE, args


def main(args: list[str], client=None, db_path: Path | None = None) -> int:
    module, args = _split_module(args)
    uri = os.environ.get("NETRA_DB_S3_URI", "").strip()
    if not uri:
        return run_scheduler(args, module)

    bucket, key = _split(uri)
    db_path = db_path or Path(CONFIG.database_path)
    client = client or _s3_client()

    token = acquire_lock(client, bucket, key)
    if token is None:
        print(f"[scorer_job] another netra job holds the database lock; skipping {module}")
        return 0
    try:
        return _run_with_state(client, bucket, key, db_path, module, args, uri)
    finally:
        release_lock(client, bucket, key, token)


def _run_with_state(client, bucket, key, db_path, module, args, uri) -> int:
    try:
        found = download_db(client, bucket, key, db_path)
        for name in STATE_FILES:
            download_file(client, bucket, _sibling_key(key, name), db_path.with_name(name))
    except Exception as e:  # noqa: BLE001 — any non-404 failure must stop the run
        print(f"[scorer_job] ABORT: could not download {uri}: {e}", file=sys.stderr)
        return 2
    print(f"[scorer_job] database {'restored from' if found else 'not found, starting fresh at'} {uri}")

    rc = run_scheduler(args, module)

    if "--dry-run" in args:
        print("[scorer_job] dry run: database not uploaded")
        return rc
    if not db_path.is_file():
        print(f"[scorer_job] {module} produced no database; nothing to upload", file=sys.stderr)
        return rc or 3
    try:
        upload_db(client, bucket, key, db_path)
        for name in STATE_FILES:
            path = db_path.with_name(name)
            if path.is_file():
                client.put_object(Bucket=bucket, Key=_sibling_key(key, name), Body=path.read_bytes(),
                                  ContentType="application/json", ServerSideEncryption="AES256")
    except Exception as e:  # noqa: BLE001
        print(f"[scorer_job] UPLOAD FAILED for {uri}: {e}", file=sys.stderr)
        return rc or 4
    print(f"[scorer_job] database uploaded to {uri} ({module} exit {rc})")
    return rc


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
