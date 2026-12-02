"""Netra → Postgres dual-write. Called by the scorer's pipeline after a submission is
scored, to mirror it into the review webapp's DB.

FAIL-SOFT by contract: any DB error is swallowed + logged, never raised — a Postgres
outage must not break scoring (the SQLite system-of-record is unaffected). Enabled only
when NETRA_DUAL_WRITE=1 AND a DSN is configured; otherwise a no-op.
"""
from __future__ import annotations

import logging
import os

log = logging.getLogger("netra.dual_write")

VISION_CELLS = ("nail_trimmed", "hair_groomed", "clean_shave", "neat_uf",
                "uf_ironed", "jewellery", "shoes_type", "shoe_polished")


def enabled() -> bool:
    return os.environ.get("NETRA_DUAL_WRITE") == "1" and bool(
        os.environ.get("NETRA_DATABASE_URL") or os.environ.get("NETRA_PG_PASSWORD"))


def write_submission(*, emp_id: str, sub_date: str, name: str | None, hub: str | None,
                     city: str | None, gender: str | None, source: str,
                     overall_status: str, percentage: float | None,
                     cells: dict, reasons: dict, vision_calls: int, cached_tokens: int,
                     cost_usd: float, full_bytes: bytes | None, nails_bytes: bytes | None,
                     prompt_tokens: int = 0, completion_tokens: int = 0,
                     scheduler_specialist_id: int | None = None) -> bool:
    """Upsert one scored submission + its cell verdicts. Returns True on success,
    False on any failure (logged, never raised)."""
    if not enabled():
        return False
    try:
        from web.db import conn
        with conn() as c:
            existing = c.execute("SELECT id FROM netra.submission WHERE emp_id=%s AND sub_date=%s FOR UPDATE",
                                 (emp_id, sub_date)).fetchone()
            if existing:
                from web.audit_evidence import preserve_evidence
                preserve_evidence(c, existing["id"])
            row = c.execute(
                """INSERT INTO netra.submission
                   (emp_id, sub_date, name, hub, city, gender, source, overall_status,
                    percentage, vision_calls, cached_tokens, cost_usd, full_image, nails_image,
                    prompt_tokens, completion_tokens, scheduler_specialist_id)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                   ON CONFLICT (emp_id, sub_date) DO UPDATE SET
                     overall_status=EXCLUDED.overall_status, percentage=EXCLUDED.percentage,
                     vision_calls=EXCLUDED.vision_calls, cached_tokens=EXCLUDED.cached_tokens,
                     cost_usd=EXCLUDED.cost_usd, full_image=EXCLUDED.full_image,
                     nails_image=EXCLUDED.nails_image, prompt_tokens=EXCLUDED.prompt_tokens,
                     current_evidence_id=CASE
                       WHEN netra.submission.full_image IS NOT DISTINCT FROM EXCLUDED.full_image
                        AND netra.submission.nails_image IS NOT DISTINCT FROM EXCLUDED.nails_image
                       THEN netra.submission.current_evidence_id ELSE NULL END,
                     completion_tokens=EXCLUDED.completion_tokens, scored_at=now(),
                     -- keep a known id if a re-score arrives without one (sheet source)
                     scheduler_specialist_id=COALESCE(EXCLUDED.scheduler_specialist_id,
                                                  netra.submission.scheduler_specialist_id)
                   RETURNING id""",
                (emp_id, sub_date, name, hub, city, gender, source, overall_status,
                 percentage, vision_calls, cached_tokens, cost_usd, full_bytes, nails_bytes,
                 prompt_tokens, completion_tokens, scheduler_specialist_id),
            ).fetchone()
            sid = row["id"]
            for cell in VISION_CELLS:
                if cell not in cells:
                    continue
                c.execute(
                    """INSERT INTO netra.cell_result (submission_id, cell, verdict, reason)
                       VALUES (%s,%s,%s,%s)
                       ON CONFLICT (submission_id, cell) DO UPDATE SET
                         verdict=EXCLUDED.verdict, reason=EXCLUDED.reason""",
                    (sid, cell, cells[cell], reasons.get(cell)),
                )
        return True
    except Exception as e:  # fail-soft — scoring must never break on a PG error
        log.warning("dual_write failed for %s/%s: %s", emp_id, sub_date, e)
        return False
