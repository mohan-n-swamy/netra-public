"""Scheduler JWT paste-and-persist — web-side writer.

The review webapp image only carries `web/`, not the `netra/` scorer package, so it
cannot import netra.token_store. This is a SELF-CONTAINED writer that honors the exact
same on-disk contract the scorer reads:

  {"jwt": "eyJ...", "set_by": "<email>", "set_at": <epoch_seconds>}  (0600, atomic)

The webapp only WRITES + reports age; the scorer (netra.token_store) reads + uses it.
Both point at the same host file (bind-mounted /opt/netra/data) so a paste in the UI
reaches the scorer's next run. Keep the format in lockstep with netra/token_store.py.

SCHEDULER_TOKEN_PATH may instead be an S3 URI (s3://bucket/key) — the ops-cluster
deployment, where the webapp and the scorer CronJob share the object, not a disk.
"""
from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass
from pathlib import Path

_JWT_PREFIX = "eyJ"            # base64 of {"alg"... — cheap shape guard
TOKEN_TTL_SECONDS = 24 * 3600  # scheduler access tokens are ~24h


_S3_SCHEME = "s3://"


def token_path() -> str:
    return os.environ.get("SCHEDULER_TOKEN_PATH", "data/scheduler-token.json")


def _s3_client():
    import boto3

    return boto3.client("s3")


def _s3_target(path: str) -> tuple[str, str] | None:
    if not path.startswith(_S3_SCHEME):
        return None
    bucket, _, key = path[len(_S3_SCHEME):].partition("/")
    if not bucket or not key:
        raise ValueError(f"Invalid S3 URI: {path!r} (want s3://bucket/key)")
    return bucket, key


@dataclass(frozen=True)
class TokenStatus:
    present: bool
    set_by: str | None
    age_hours: float | None
    expired: bool
    preview: str


def set_token(jwt: str, set_by: str = "unknown") -> None:
    """Validate shape + persist atomically at 0600. Raises ValueError on a non-JWT."""
    jwt = (jwt or "").strip()
    if not jwt.startswith(_JWT_PREFIX):
        raise ValueError(f"Invalid token: must be a JWT starting with {_JWT_PREFIX!r}.")
    try:
        jwt.encode("ascii")  # the token is sent as an HTTP header — reject smart quotes early
    except UnicodeEncodeError as e:
        raise ValueError("Invalid token: contains non-ASCII characters.") from e

    payload = {"jwt": jwt, "set_by": set_by, "set_at": int(time.time())}
    s3 = _s3_target(token_path())
    if s3:
        _s3_client().put_object(
            Bucket=s3[0], Key=s3[1], Body=json.dumps(payload).encode("utf-8"),
            ContentType="application/json", ServerSideEncryption="AES256",
        )
        return

    p = Path(token_path())
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(p.suffix + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(json.dumps(payload))
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    os.chmod(tmp, 0o600)
    tmp.replace(p)


def _read_raw() -> str | None:
    s3 = _s3_target(token_path())
    if s3:
        client = _s3_client()
        try:
            return client.get_object(Bucket=s3[0], Key=s3[1])["Body"].read().decode("utf-8")
        except client.exceptions.NoSuchKey:
            return None
    p = Path(token_path())
    if not p.is_file():
        return None
    return p.read_text(encoding="utf-8")


def status() -> TokenStatus:
    try:
        raw = _read_raw()
        if raw is None:
            return TokenStatus(False, None, None, True, "(not set)")
        data = json.loads(raw)
    except (json.JSONDecodeError, OSError, UnicodeDecodeError):
        return TokenStatus(False, None, None, True, "(unreadable)")
    jwt = data.get("jwt", "")
    age = (time.time() - data.get("set_at", 0)) / 3600
    return TokenStatus(
        present=bool(jwt),
        set_by=data.get("set_by"),
        age_hours=round(age, 1),
        expired=age >= TOKEN_TTL_SECONDS / 3600,
        preview=(jwt[:14] + "…(masked)") if jwt else "(not set)",
    )
