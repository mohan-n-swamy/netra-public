"""Scheduler attendance API client — alternate source for submissions + pics.

The ORG scheduler exposes a daily attendance dashboard that carries BOTH the
attendance fact (cell-1 "uploaded") AND the two grooming photos as signed media
URLs. This is an alternative to the Google Form sheet + Drive route:

  GET /api/v1/task/dashboard/attendance?city_id=<id>&start_date=<d>&end_date=<d>&att_type=1
  Authorization: Bearer <scheduler JWT>

Response shape (verified live 2026-06-24):
  { "<specialist_id>": { id, name, emp_id, average_nps, days_worked,
                     attendance: [ { calendar_date, type, attendance_given,
                                     attendance_given_at, docs: [...] } ] } }
  docs[] entries: { "text": "Full Grooming" | "Finger Nails & Face Close Up",
                    "url": "https://media.ops.example.org/api/media-url?fileId=..&token=.." }

This client turns that into Netra's existing `Submission` shape so the rest of the
pipeline (self-audit, preflight, vision, scoring) is untouched. Images are exposed
as signed URLs on the Submission; `download_doc` fetches one to a local path with
an SSRF host-allowlist guard.

Token lifecycle is owned by `token_store.TokenStore`; on 401/403 the client raises
`TokenExpired` so the dashboard can prompt for a fresh paste.
"""
from __future__ import annotations

import logging
import os
from urllib.parse import urlparse

import requests

from netra.config import CONFIG, CITY_ID_TO_NAME, MEDIA_URL_ALLOWED_HOSTS
from netra.config import Submission
from netra.token_store import TokenExpired

logger = logging.getLogger("netra.scheduler_client")

# docs[].text labels → which grooming image. Matched by substring (defensive,
# mirrors sheets_client header matching) so minor label drift doesn't break it.
_FULL_BODY_LABELS = ("full grooming", "full body")
_NAILS_LABELS = ("finger nail", "nail", "face close")

_HTTP_TIMEOUT = 30  # seconds; per request
# Grooming selfies are phone JPEGs — a few MB. Cap the download hard so a
# malicious/compromised media host can't OOM a worker with a giant body.
_MAX_IMAGE_BYTES = 25 * 1024 * 1024  # 25 MB ceiling
_ALLOWED_IMAGE_PREFIXES = ("image/",)


class SchedulerClient:
    """Reads the attendance dashboard and downloads its signed grooming images."""

    def __init__(self, token: str, api_base: str | None = None):
        if not token:
            raise ValueError("SchedulerClient requires a non-empty JWT token.")
        self._token = token
        self._base = (api_base or CONFIG.scheduler_api_base).rstrip("/")
        self._session = requests.Session()
        self._session.headers.update(
            {
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
                # The API gates on Origin/Referer like a browser; send both.
                "Origin": "https://scheduler.ops.example.org",
                "Referer": "https://scheduler.ops.example.org/",
            }
        )

    # -- attendance fetch --------------------------------------------------- #
    def fetch_attendance(self, city_id: int, date: str) -> list[Submission]:
        """Fetch one day's attendance for a city → list[Submission].

        Args:
            city_id: scheduler numeric city id (e.g. 7).
            date: YYYY-MM-DD (used for both start_date and end_date, att_type=1).

        Returns:
            list of Submission with full_body_url / nails_url / uploaded_ok set.
            uploaded_ok = attendance_given AND a row matches `date`.

        Raises:
            TokenExpired: on 401/403 (token stale/invalid).
            requests.HTTPError: on other non-2xx.
        """
        try:
            records = self.fetch_attendance_records(city_id, date)
        except ValueError:
            logger.warning("attendance response not a dict — empty")
            return []
        city_name = CITY_ID_TO_NAME.get(city_id, str(city_id))
        return [sub for rec in records
                if (sub := self._record_to_submission(rec, city_name, date)) is not None]

    def fetch_attendance_records(self, city_id: int, date: str) -> list[dict]:
        """Return identities even without photos; malformed responses are not zero attendance."""
        url = f"{self._base}/api/v1/task/dashboard/attendance"
        params = {
            "city_id": city_id,
            "start_date": date,
            "end_date": date,
            "att_type": 1,
        }
        resp = self._session.get(url, params=params, timeout=_HTTP_TIMEOUT)
        if resp.status_code in (401, 403):
            raise TokenExpired(f"Scheduler API returned {resp.status_code} — token expired/invalid.")
        resp.raise_for_status()

        data = resp.json()
        if not isinstance(data, dict):
            raise ValueError("Scheduler attendance response must be an object")
        records = []
        for specialist_id, rec in data.items():
            if not isinstance(rec, dict):
                continue
            records.append({"id": specialist_id, **rec})
        return records

    @staticmethod
    def _record_to_submission(rec: dict, city_name: str, date: str) -> Submission | None:
        """Collapse one specialist record's attendance rows into a Submission.

        Picks the attendance row matching `date` that carries docs (grooming
        pics live on SHIFT_ATTENDANCE). uploaded_ok reflects attendance_given on
        a date-matched row even if no pics are attached.
        """
        emp_id = str(rec.get("emp_id") or rec.get("id") or "").strip()
        name = str(rec.get("name") or "").strip()
        attendance = rec.get("attendance") or []
        if not isinstance(attendance, list):
            return None

        uploaded_ok = False
        full_url: str | None = None
        nails_url: str | None = None

        for row in attendance:
            if not isinstance(row, dict):
                continue
            if row.get("calendar_date") != date:
                continue
            if row.get("attendance_given"):
                uploaded_ok = True
            for doc in row.get("docs") or []:
                if not isinstance(doc, dict):
                    continue
                text = str(doc.get("text") or "").lower()
                url = doc.get("url")
                if not url:
                    continue
                if any(lbl in text for lbl in _FULL_BODY_LABELS):
                    full_url = full_url or url
                elif any(lbl in text for lbl in _NAILS_LABELS):
                    nails_url = nails_url or url

        # Skip records with no attendance on this date at all (not this city/day).
        if not uploaded_ok and full_url is None and nails_url is None:
            return None

        # The scheduler's own id, kept alongside emp_id: the penalty write-back
        # addresses a person by THIS id, and the two are different numbers.
        try:
            sched_id = int(rec["id"]) if rec.get("id") is not None else None
        except (TypeError, ValueError):
            sched_id = None

        return Submission(
            employee_id=emp_id or name or "unknown",
            name=name,
            hub="",  # API attendance dashboard carries no hub; left blank
            city=city_name,
            audit_date=date,
            full_body_url=full_url,
            nails_url=nails_url,
            uploaded_ok=uploaded_ok,
            scheduler_specialist_id=sched_id,
        )

    # -- image download (SSRF-guarded) -------------------------------------- #
    def download_doc(self, url: str, dest_path: str) -> str:
        """Download a signed media URL to dest_path. Returns dest_path.

        Hardened fetch:
          - SSRF guard: host MUST be in MEDIA_URL_ALLOWED_HOSTS.
          - allow_redirects=False: signed media URLs are direct; a redirect could
            bounce past the host allowlist to an arbitrary origin, so we refuse to
            follow one (a 3xx becomes an error).
          - size cap: streamed, aborts past _MAX_IMAGE_BYTES so a giant/malicious
            body can't OOM the worker.
          - content-type: must be image/* — fail fast on anything else.

        The signed `token` query param self-authorizes the media service (no
        bearer needed), but we send the bearer too — harmless and future-proof.

        Raises:
            ValueError: disallowed host, unexpected redirect, oversize body, or
                        non-image content-type.
            requests.HTTPError: on non-2xx.
        """
        host = urlparse(url).hostname or ""
        if host not in MEDIA_URL_ALLOWED_HOSTS:
            raise ValueError(
                f"Refusing to download from disallowed host {host!r}; "
                f"allowed: {MEDIA_URL_ALLOWED_HOSTS}"
            )
        resp = self._session.get(
            url, timeout=_HTTP_TIMEOUT, allow_redirects=False, stream=True
        )
        try:
            if resp.is_redirect or resp.is_permanent_redirect:
                raise ValueError(
                    f"Refusing to follow redirect from {host!r} "
                    f"(→ {resp.headers.get('Location')!r}); allowlist would be bypassed."
                )
            resp.raise_for_status()

            ctype = (resp.headers.get("Content-Type") or "").lower()
            if not ctype.startswith(_ALLOWED_IMAGE_PREFIXES):
                raise ValueError(f"Expected an image, got Content-Type {ctype!r} from {host!r}.")

            # Declared size guard (cheap, before reading the body).
            declared = resp.headers.get("Content-Length")
            if declared is not None and declared.isdigit() and int(declared) > _MAX_IMAGE_BYTES:
                raise ValueError(f"Image exceeds {_MAX_IMAGE_BYTES} bytes (declared {declared}).")

            # Stream with a running cap so a lying Content-Length can't sneak past.
            total = 0
            with open(dest_path, "wb") as f:
                for chunk in resp.iter_content(chunk_size=64 * 1024):
                    if not chunk:
                        continue
                    total += len(chunk)
                    if total > _MAX_IMAGE_BYTES:
                        f.close()
                        try:
                            os.unlink(dest_path)
                        except OSError:
                            pass
                        raise ValueError(
                            f"Image exceeded {_MAX_IMAGE_BYTES} bytes mid-stream from {host!r}."
                        )
                    f.write(chunk)
        finally:
            resp.close()
        return dest_path


if __name__ == "__main__":  # parse-only smoke check (no live call, no token)
    sample = {
        "3039": {
            "id": 3039, "name": "Test Medic", "emp_id": 4984,
            "attendance": [
                {"calendar_date": "2026-06-23", "type": "PRE_ATTENDANCE",
                 "attendance_given": True, "docs": []},
                {"calendar_date": "2026-06-23", "type": "SHIFT_ATTENDANCE",
                 "attendance_given": True, "docs": [
                    {"text": "Full Grooming", "url": "https://media.ops.example.org/api/media-url?fileId=1&token=a"},
                    {"text": "Finger Nails & Face Close Up", "url": "https://media.ops.example.org/api/media-url?fileId=2&token=b"},
                 ]},
            ],
        },
        "9999": {"id": 9999, "name": "Absent", "emp_id": 1, "attendance": []},
    }
    subs = [SchedulerClient._record_to_submission(r, "BLR", "2026-06-23") for r in sample.values()]
    subs = [s for s in subs if s]
    assert len(subs) == 1, f"FAIL: expected 1 sub, got {len(subs)}"
    s = subs[0]
    assert s.employee_id == "4984" and s.uploaded_ok, "FAIL: emp/uploaded parse"
    assert s.full_body_url.endswith("fileId=1&token=a"), "FAIL: full url"
    assert s.nails_url.endswith("fileId=2&token=b"), "FAIL: nails url"
    # SSRF guard rejects bad host (no network — host check is pre-fetch)
    c = SchedulerClient.__new__(SchedulerClient)
    c._session = requests.Session()
    try:
        c.download_doc("https://evil.example.com/x", "/tmp/x")
        raise SystemExit("FAIL: SSRF guard let evil host through")
    except ValueError:
        pass
    print("OK scheduler_client: parse · label-map · SSRF-guard all pass")
