"""Daily sampler-insert job — selects the 4 buckets for a day and inserts review_item
rows (so the reviewer worklist fills). Idempotent: a submission already sampled into a
bucket is skipped (UNIQUE(submission_id) on review_item). Run after the scoring batch:
  NETRA_DATABASE_URL=... python -m web.sample_day [YYYY-MM-DD]

Sampling itself (web.sampling.select_buckets) is deterministic per day → re-run safe.
"""
from __future__ import annotations

import sys

from web.sampling import select_buckets


def run(day: str | None = None) -> dict:
    from web.db import conn
    with conn() as c:
        if day is None:
            day = str(c.execute("SELECT (now() AT TIME ZONE 'Asia/Kolkata')::date AS d").fetchone()["d"])
        # the day's scored submissions — only those WITH a photo (a photo-less submission
        # can't be reviewed, so don't sample it into the worklist).
        subs = [{"id": r["id"], "emp_id": r["emp_id"], "sub_date": str(r["sub_date"]),
                 "overall_status": r["overall_status"]}
                for r in c.execute(
                    """SELECT id, emp_id, sub_date, overall_status FROM netra.submission
                       WHERE sub_date=%s AND current_evidence_id IS NULL
                       AND (full_image IS NOT NULL OR nails_image IS NOT NULL)""",
                    (day,)).fetchall()]
        # historical human-scored pool (distinct emp/date that have a human score AND a submission row)
        hist = [{"id": r["id"], "emp_id": r["emp_id"], "sub_date": str(r["sub_date"])}
                for r in c.execute(
                    """SELECT DISTINCT s.id, s.emp_id, s.sub_date
                       FROM netra.submission s
                       JOIN netra.human_score h ON h.emp_id=s.emp_id AND h.sub_date=s.sub_date
                       WHERE s.current_evidence_id IS NULL""").fetchall()]
        picked = select_buckets(subs, hist, seed=day)
        inserted = 0
        for p in picked:
            res = c.execute(
                """INSERT INTO netra.review_item (submission_id, bucket, assigned_date)
                   VALUES (%s,%s,%s) ON CONFLICT (submission_id) WHERE rubric_version IS NULL DO NOTHING RETURNING id""",
                (p["id"], p["bucket"], day)).fetchone()
            if res:
                from web.audit_evidence import preserve_evidence
                preserve_evidence(c, p["id"])
                inserted += 1
        by = {}
        for p in picked:
            by[p["bucket"]] = by.get(p["bucket"], 0) + 1
    return {"day": day, "submissions": len(subs), "picked": len(picked),
            "inserted": inserted, "by_bucket": by}


if __name__ == "__main__":
    print(run(sys.argv[1] if len(sys.argv) > 1 else None))
