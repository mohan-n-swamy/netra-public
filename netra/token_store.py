"""Scheduler JWT token store — paste-and-persist, 24h auto-expire.

The scheduler attendance API authenticates with a short-lived (~24h) access JWT
that a human pastes from the scheduler web app's DevTools. This module owns that
token's lifecycle for Netra: validate shape, persist to disk (survives restart),
expose age, and refuse to serve a stale token.

Mirrors the proven SupplyShift pattern (TS) in Python/stdlib. No secret is logged;
only a 20-char prefix is ever returned for display.

Token file shape (data/scheduler-token.json):
  {"jwt": "eyJ...", "set_by": "<email|unknown>", "set_at": <epoch_seconds>}

The path may also be an S3 URI (s3://bucket/key) — the ops-cluster deployment, where
no pod has a persistent disk. Same JSON shape, stored with SSE.
"""
from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass
from pathlib import Path

# A scheduler JWT always starts with "eyJ" (base64 of {"alg"...). Cheap shape guard
# that rejects an accidental paste of the wrong string before any API call.
_JWT_PREFIX = "eyJ"

# Token lifetime. The scheduler issues token_type=access with ~24h exp; we expire
# locally at the same horizon so a stale paste forces a fresh one rather than
# 401-storming the API.
TOKEN_TTL_SECONDS = 24 * 3600

_S3_SCHEME = "s3://"


def _s3_client():
    import boto3  # only the S3-backed deployment needs it

    return boto3.client("s3")


def _split_s3_uri(uri: str) -> tuple[str, str]:
    bucket, _, key = uri[len(_S3_SCHEME):].partition("/")
    if not bucket or not key:
        raise ValueError(f"Invalid S3 URI: {uri!r} (want s3://bucket/key)")
    return bucket, key


class TokenExpired(Exception):
    """Raised when the stored token is missing or older than the TTL."""


@dataclass(frozen=True)
class TokenInfo:
    present: bool
    set_by: str | None
    age_hours: float | None
    expired: bool
    preview: str  # "eyJabc...(masked)" or "(not set)"


class TokenStore:
    """Disk-backed single-token store. One paste serves all dashboard users."""

    def __init__(self, path: str, ttl_seconds: int = TOKEN_TTL_SECONDS):
        self._s3 = _split_s3_uri(path) if path.startswith(_S3_SCHEME) else None
        self._path = Path(path)
        self._ttl = ttl_seconds

    # -- write -------------------------------------------------------------- #
    def set_token(self, jwt: str, set_by: str = "unknown") -> None:
        """Validate shape and persist. Raises ValueError on a non-JWT string."""
        jwt = (jwt or "").strip()
        if not jwt.startswith(_JWT_PREFIX):
            raise ValueError(
                f"Invalid token: must be a JWT starting with {_JWT_PREFIX!r}."
            )
        # Reject non-ASCII early — the API sends it as an HTTP header, and a
        # smart-quote / stray unicode char would raise a ByteString error there
        # instead of here. Fail loud at paste time.
        try:
            jwt.encode("ascii")
        except UnicodeEncodeError as e:
            raise ValueError("Invalid token: contains non-ASCII characters.") from e

        payload = {"jwt": jwt, "set_by": set_by, "set_at": int(time.time())}
        if self._s3:
            bucket, key = self._s3
            _s3_client().put_object(
                Bucket=bucket, Key=key, Body=json.dumps(payload).encode("utf-8"),
                ContentType="application/json", ServerSideEncryption="AES256",
            )
            return

        self._path.parent.mkdir(parents=True, exist_ok=True)
        # The file holds a bearer credential. Write 0600 (owner-only) BEFORE any
        # bytes land, so it's never momentarily world-readable, then atomic-replace
        # (replace preserves the temp file's mode) so a crash can't leave a
        # truncated or wrong-mode token file.
        tmp = self._path.with_suffix(self._path.suffix + ".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(json.dumps(payload))
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
        os.chmod(tmp, 0o600)  # belt-and-suspenders if umask widened the create mode
        tmp.replace(self._path)

    # -- read --------------------------------------------------------------- #
    def _load(self) -> dict | None:
        if self._s3:
            bucket, key = self._s3
            client = _s3_client()
            try:
                body = client.get_object(Bucket=bucket, Key=key)["Body"].read()
            except client.exceptions.NoSuchKey:
                return None
            try:
                return json.loads(body)
            except json.JSONDecodeError:
                return None
        if not self._path.is_file():
            return None
        try:
            return json.loads(self._path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return None

    def get_token(self) -> str:
        """Return the live JWT, or raise TokenExpired if missing/stale."""
        data = self._load()
        if not data or "jwt" not in data:
            raise TokenExpired("No scheduler token set. Paste a token to connect.")
        age = time.time() - float(data.get("set_at", 0))
        if age > self._ttl:
            raise TokenExpired(
                f"Token is {age / 3600:.1f}h old (>{self._ttl / 3600:.0f}h). Paste a new token."
            )
        return data["jwt"]

    def info(self) -> TokenInfo:
        """Non-raising status for the dashboard / paste page."""
        data = self._load()
        if not data or "jwt" not in data:
            return TokenInfo(False, None, None, True, "(not set)")
        age_h = (time.time() - float(data.get("set_at", 0))) / 3600
        return TokenInfo(
            present=True,
            set_by=data.get("set_by"),
            age_hours=round(age_h, 1),
            expired=age_h > self._ttl / 3600,
            preview=f"{data['jwt'][:20]}...",
        )

    def clear(self) -> None:
        """Remove the stored token (e.g. after the API reports it invalid)."""
        if self._s3:
            bucket, key = self._s3
            _s3_client().delete_object(Bucket=bucket, Key=key)
            return
        self._path.unlink(missing_ok=True)


if __name__ == "__main__":  # one runnable check — non-trivial expiry logic
    import tempfile

    d = tempfile.mkdtemp()
    store = TokenStore(f"{d}/tok.json", ttl_seconds=2)
    # rejects junk
    try:
        store.set_token("not-a-jwt")
        raise SystemExit("FAIL: accepted non-JWT")
    except ValueError:
        pass
    # round-trips a valid-shaped token
    store.set_token("eyJabc.def.ghi", set_by="tester")
    assert store.get_token() == "eyJabc.def.ghi", "FAIL: round-trip"
    assert store.info().present and not store.info().expired, "FAIL: fresh info"
    # expires after TTL
    time.sleep(2.1)
    try:
        store.get_token()
        raise SystemExit("FAIL: served stale token")
    except TokenExpired:
        pass
    assert store.info().expired, "FAIL: info should report expired"
    print("OK token_store: reject-junk · round-trip · expiry all pass")
